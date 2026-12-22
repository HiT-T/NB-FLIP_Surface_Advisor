"""Execute explicit Advisor preview jobs in disposable Houdini processes."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import time
import traceback

sys.dont_write_bytecode = True
from advisor_session import (load_session, update_session, _api, _json_write, _node_pair, _surface_node,
                             _validate_render_route, _activate_render_route, _material_spec, _apply_material)


def _job(manifest, job_id):
    return next(item for item in manifest["jobs"] if item["id"] == job_id)


def _report(manifest):
    try:
        _api("advisor_report")["write_report"](manifest)
    except Exception:
        traceback.print_exc()


def _terminate_worker(process):
    if process is None or process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait()


def _publish(manifest_path, job_id, candidate_id, result):
    def change(value):
        candidate = next(c for c in value["candidates"] if c["id"] == candidate_id)
        candidate["results"] = [r for r in candidate["results"] if r["frame"] != result["frame"]] + [result]
        candidate["results"].sort(key=lambda r: r["frame"])
        candidate["status"] = "running"
        _job(value, job_id)["last_completed_frame"] = result["frame"]
    value = update_session(manifest_path, change)
    _report(value)


def _result_template(frame, job_id):
    return {"frame": frame, "job_id": job_id, "status": "failed", "cache_path": None,
            "cache_bytes": None, "geometry_seconds": None, "render_seconds": None,
            "preview_seconds": None, "geometry": {}, "image_path": None,
            "preview_path": None, "error": None, "peak_ram_bytes": None, "peak_vram_bytes": None}


def _polygon_engine(manifest, name):
    # Retried V4 sessions must still use their recorded two-reference and time policies.
    if manifest.get("schema_version") == 4:
        return runpy.run_path(str(Path(__file__).resolve().parent / "legacy" / (name + ".py")))
    return _api(name)


def _polygon_review(manifest, job):
    started = time.perf_counter()
    review = _polygon_engine(manifest, "polygon_image_review")["review_job"](manifest, job)
    result = _polygon_engine(manifest, "polygon_choices")["choose_roles"](manifest, job, review)
    result["image_check_seconds"] = time.perf_counter() - started
    return result


def _next_action(manifest, job, review, spent):
    policy = manifest["advice"]["trial_policy"]
    remaining = policy["trial_budget"] - spent
    if not job["adaptive"] or remaining <= 0:
        return None
    fine = review.get("fine_reference")
    extra_frame = manifest.get("confirmation_frame")
    checks = review["candidates"]
    if (remaining >= 2 and extra_frame is not None and fine in checks
            and Path(manifest["context"]["source_files"][str(extra_frame)]).is_file()):
        for cid in review["review_order"]:
            row = checks[cid]
            if (cid != fine and row["status"] == "uncertain"
                    and any(f["severity"] == "review" for f in row["findings"])
                    and all(f["trusted_pair"] for f in row["frames"])):
                return {"kind": "confirmation", "ids": [fine, cid], "frame": extra_frame}
    pool = [c for c in manifest["candidates"] if c["id"] in job["candidate_ids"]]
    new = _api("polygon_trials")["next_trial"](manifest["advice"], pool, checks)
    if new is not None:
        return {"kind": "adaptive", "candidate": new}
    return None


def _merge_confirmation(manifest, job, primary, info):
    """Supplement visual evidence only; keep the primary timing horizon identical for all trials."""
    paired = dict(job, candidate_ids=info["ids"], frames=[info["frame"]])
    extra = _polygon_engine(manifest, "polygon_image_review")["review_job"](manifest, paired)
    cid = info["ids"][1]
    before, after = primary["candidates"][cid], extra["candidates"][cid]
    # A clean different frame cannot erase an unresolved defect on the primary frame.
    if after["status"] == "fail":
        before.update(status="fail", visual_tier=None)
        if manifest.get("schema_version") == 5:
            before["decision_reason"] = f"Paired confirmation failed at frame {info['frame']}."
    before["issues"].append(f"Additional paired check at frame {info['frame']}: {after['status']}.")
    before["findings"].extend(after["findings"])
    primary["confirmation_review"] = extra
    if all(row["status"] in ("pass", "fail") for row in primary["candidates"].values()):
        primary["status"] = "complete"
    return _polygon_engine(manifest, "polygon_choices")["choose_roles"](manifest, job, primary)


def controller(manifest_path, job_id):
    manifest = load_session(manifest_path)
    job = _job(manifest, job_id)
    folder = Path(job["directory"])
    cancel = folder / "cancel.requested"
    def begin(value):
        value["test_status"] = "running"
        _job(value, job_id).update(status="running", controller_pid=os.getpid())
    _report(update_session(manifest_path, begin))
    active_process = None
    try:
        queue = [(cid, None) for cid in job["candidate_ids"]]
        confirmation = None
        review = None
        for idx, (candidate_id, extra_frame) in enumerate(queue):
            if cancel.exists():
                break
            candidate = next(c for c in manifest["candidates"] if c["id"] == candidate_id)
            target = folder / candidate_id
            target.mkdir(exist_ok=extra_frame is not None)
            log_path = target / ("worker.log" if extra_frame is None else "confirmation.log")
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            method = candidate.get("levelset_method")
            # Set before hython, before hou or Karma can initialize.
            env["KARMA_LEVELSET_METHOD"] = str(method if method is not None else manifest["context"].get("original_levelset_method", "0"))
            color = manifest["context"].get("preview_color", {})
            if color.get("config_path"):
                env["OCIO"] = color["config_path"]
            command = [manifest["context"]["hython_path"], "-B", str(Path(__file__).resolve()),
                       "--candidate", manifest_path, "--job", job_id, "--id", candidate_id]
            task_frames = job["frames"] if extra_frame is None else [extra_frame]
            if extra_frame is not None:
                command.extend(["--confirmation-frame", str(extra_frame)])
            def starting(value):
                record = next(c for c in value["candidates"] if c["id"] == candidate_id)
                record.update(status="running", worker_log_path=str(log_path))
            update_session(manifest_path, starting)
            started = time.perf_counter()
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            try:
                with log_path.open("w", encoding="utf-8") as log:
                    process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=env,
                                               cwd=manifest["context"]["source_working_directory"], creationflags=flags,
                                               start_new_session=(os.name != "nt"))
                    active_process = process
                    def register_worker(value):
                        _job(value, job_id).update(worker_pid=process.pid, active_candidate_id=candidate_id)
                    update_session(manifest_path, register_worker)
                    try:
                        process.wait(timeout=job.get("timeout_seconds"))
                    except subprocess.TimeoutExpired:
                        _terminate_worker(process)
                        raise RuntimeError("Candidate exceeded timeout_seconds; see worker.log")
                if process.returncode:
                    message = f"Candidate worker exited with code {process.returncode}; see {log_path.name}"
                    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    if "Traceback (most recent call last):" in lines:
                        cause = next((line.strip() for line in reversed(lines)
                                      if line and not line[0].isspace() and "Error:" in line), "")
                        if cause:
                            message = f"{cause} ({log_path.name})"
                    raise RuntimeError(message)
            except Exception as exc:
                current = load_session(manifest_path)
                already = {r["frame"] for c in current["candidates"] if c["id"] == candidate_id
                           for r in c["results"] if r.get("job_id") == job_id}
                for frame in task_frames:
                    if frame not in already:
                        result = _result_template(frame, job_id)
                        result["error"] = str(exc)
                        _publish(manifest_path, job_id, candidate_id, result)
            wall = time.perf_counter() - started
            device_notes = [line.strip() for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                            if "Failed to initialize Optix" in line]
            def finished(value):
                record = next(c for c in value["candidates"] if c["id"] == candidate_id)
                results = [r for r in record["results"] if r.get("job_id") == job_id]
                record["status"] = "complete" if len(results) >= len(job["frames"]) and all(r["status"] == "complete" for r in results) else ("partial" if any(r["status"] == "complete" for r in results) else "failed")
                record["worker_wall_seconds"] = wall
                record["device_notes"] = list(dict.fromkeys(device_notes))
                for result in results:
                    if result["frame"] in task_frames:
                        result["device_notes"] = record["device_notes"]
                _job(value, job_id).update(worker_pid=None, active_candidate_id=None)
            manifest = update_session(manifest_path, finished)
            _report(manifest)
            active_process = None
            if manifest["schema_version"] >= 4 and idx + 1 == len(queue) and not cancel.exists():
                job = _job(manifest, job_id)
                review = _polygon_review(manifest, job)
                if confirmation:
                    review = _merge_confirmation(manifest, job, review, confirmation)
                    continue
                action = _next_action(manifest, job, review, len(queue))
                if not action:
                    continue
                def extend(value):
                    running = _job(value, job_id)
                    if action["kind"] == "confirmation":
                        running["confirmation"] = action
                    else:
                        new = action["candidate"]
                        if new["id"] not in {c["id"] for c in value["candidates"]}:
                            value["candidates"].append(dict(new, pfs_node_path=None, status="planned", results=[]))
                        running["candidate_ids"].append(new["id"])
                manifest = update_session(manifest_path, extend)
                job = _job(manifest, job_id)
                if action["kind"] == "confirmation":
                    confirmation = action
                    queue.extend((cid, action["frame"]) for cid in action["ids"])
                else:
                    queue.append((action["candidate"]["id"], None))
        # The latest result for a frame may belong to a material retry. Scope
        # every comparison to this job before publishing its final status.
        if "render_check_settings" in manifest and manifest["schema_version"] < 4 and not cancel.exists():
            latest = load_session(manifest_path)
            started = time.perf_counter()
            review = _api("preview_review")["review_job"](latest, _job(latest, job_id))
            review["image_check_seconds"] = time.perf_counter() - started
        def finish(value):
            selected = [r for c in value["candidates"] if c["id"] in job["candidate_ids"]
                        for r in c["results"] if r.get("job_id") == job_id]
            complete = sum(r["status"] == "complete" for r in selected)
            expected = len(job["candidate_ids"]) * len(job["frames"]) + (2 if confirmation else 0)
            status = "cancelled" if cancel.exists() else "complete" if complete == expected else "partial" if complete else "failed"
            value["test_status"] = status
            _job(value, job_id).update(status=status, complete_results=complete, expected_results=expected)
            if review is not None and status != "cancelled":
                _job(value, job_id)["render_review"] = review
        _report(update_session(manifest_path, finish))
    except Exception as exc:
        _terminate_worker(active_process)
        traceback.print_exc()
        def fail(value):
            value["test_status"] = "failed"
            _job(value, job_id).update(status="failed", error=str(exc))
        _report(update_session(manifest_path, fail))
        return 1
    return 0


def _set(parm, value):
    if parm is None:
        raise ValueError("A required render parameter is missing")
    parm.deleteAllKeyframes()
    parm.set(value, follow_parm_reference=False)


def _geometry_stats(geometry, hou):
    vdbs = geometry.primsOfType(hou.primType.VDB)
    return {"points": geometry.intrinsicValue("pointcount"), "primitives": geometry.intrinsicValue("primitivecount"),
            "polygon_primitives": geometry.countPrimType(hou.primType.Polygon),
            "active_voxels": sum(p.activeVoxelCount() for p in vdbs) if vdbs else None,
            "vdb_grids": [{"name": p.attribValue("name") if geometry.findPrimAttrib("name") else None,
                           "active_voxels": p.activeVoxelCount(), "voxel_size": list(p.voxelSize()),
                           "active_dimensions": list(p.intrinsicValue("activevoxeldimensions"))} for p in vdbs]}


def _preview(exr, png, context):
    color = context["preview_color"]
    if color.get("status") != "ready":
        raise RuntimeError("Preview OCIO settings are unavailable: " + color.get("error", "unknown reason"))
    env = os.environ.copy()
    env["OCIO"] = color["config_path"]
    command = [context["iconvert_path"], "-d", "8", "--iscolorspace", color["input_space"],
               "--ociodisplay", color["display"], color["view"], str(exr), str(png)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, env=env, creationflags=flags)
    if result.returncode or not png.is_file():
        raise RuntimeError("EXR preview conversion failed: " + result.stdout[-2000:])


def _isolated_liquid_alpha(rop, target, source_sop, mode, verify_stage_objects=False):
    """Check the active H21 Karma routing and its USD stage for this frame."""
    from pxr import UsdLux

    if rop.type().name() != "karma" or not rop.matchesCurrentDefinition():
        return False
    empty = ("matte", "phantom", "prerender", "preframe", "postframe", "postrender")
    if not verify_stage_objects:
        empty += ("candobjects",)
    if any(rop.parm(name).evalAsString().strip() for name in empty):
        return False
    # The worker may suppress other explicitly forced copies of the same surface.
    forced = set(rop.parm("objects").evalAsString().split())
    excluded = set(rop.parm("excludeobjects").evalAsString().split())
    if forced - excluded != {target.path()} or rop.parm("enablemblur").eval() or rop.parm("head_addfog").eval():
        return False
    camera = rop.parm("camera").evalAsNode()
    if camera is None or camera.type().name() != "cam":
        return False
    if any(camera.parm(name).evalAsString().strip() for name in ("vm_background", "vm_lensshader")):
        return False
    sop = target.renderNode()
    if verify_stage_objects:
        while sop and sop != source_sop and sop.type().name() in ("null", "material", "normal"):
            sop = sop.input(0)
    if sop != source_sop:
        if (sop is None or sop.type().name() != "object_merge" or sop.parm("numobj").eval() != 1
                or sop.parm("objpath1").evalAsNode() != source_sop or any(sop.inputs())):
            return False

    # Inspect the same stock LOP as the USD ROP. A wildcard light list alone cannot
    # tell us whether a camera-visible panel or dome contributed to beauty alpha.
    render_rop = rop.node("rop_usdrender")
    output_lop = render_rop.parm("loppath").evalAsNode()
    if output_lop != rop.node("lopnet/OUT"):
        return False
    stage = output_lop.stage()
    structural = {"HoudiniLayerInfo", "Xform", "Scope", "Camera", "Material", "NodeGraph",
                  "Shader", "RenderSettings", "RenderProduct", "RenderVar"}
    surface_type = {"polygon": "Mesh", "vdb": "Volume"}[mode]
    forced_root = stage.GetPrimAtPath("/geo_forced")
    if not forced_root:
        return False
    carriers = forced_root.GetChildren()
    if len(carriers) != 1 or carriers[0].GetCustomDataByKey("HoudiniSourceNode") != target.sessionId():
        return False
    surface_count = 0
    for prim in stage.Traverse():
        kind = prim.GetTypeName()
        if prim.IsInstance():
            return False
        if prim.HasAPI(UsdLux.LightAPI):
            if kind not in ("DomeLight", "SphereLight", "RectLight", "DiskLight", "CylinderLight", "DistantLight"):
                return False
            light_geometry = prim.GetAttribute("inputs:karma:light:renderlightgeo")
            if not light_geometry or light_geometry.GetNumTimeSamples() or light_geometry.Get() is not False:
                return False
        elif kind == surface_type and prim.GetPath().HasPrefix(carriers[0].GetPath()):
            surface_count += 1
        elif kind == "OpenVDBAsset" and mode == "vdb" and prim.GetPath().HasPrefix(carriers[0].GetPath()):
            continue
        elif kind not in structural:
            return False
    return surface_count > 0


def _alpha_evidence(hou, rop, target, source_sop, mode, png, verify_stage_objects=False):
    """Record which part of this beauty image can supply liquid coverage."""
    category = hou.licenseCategory().name()
    evidence = {"liquid_only_alpha": False}
    if category == "Apprentice":
        from PIL import Image
        with Image.open(png) as image:
            size = image.size
        # The visible mark occupies [1025,1203,1240,1241) in archived
        # 1280-square H21.0.440 EXR previews. Include its antialiased border.
        if size != (1280, 1280) or hou.applicationVersion()[:3] != (21, 0, 440):
            evidence["alpha_note"] = "The Apprentice watermark bounds are unverified at this output size or build."
            return evidence
        evidence["exclude_region"] = [value / 1280 for value in (1000, 1180, 1264, 1260)]
    elif category not in {"Commercial", "Indie", "Education"}:
        evidence["alpha_note"] = "Watermark coverage is unknown for this license."
        return evidence
    evidence["liquid_only_alpha"] = _isolated_liquid_alpha(rop, target, source_sop, mode, verify_stage_objects)
    return evidence


def candidate_worker(manifest_path, job_id, candidate_id, confirmation_frame=None):
    loaded_at = time.perf_counter()
    import hou
    manifest = load_session(manifest_path)
    job = _job(manifest, job_id)
    context = manifest["context"]
    if context.get("render_binding_version") != 1:
        raise ValueError("Prepare a new Advisor session to capture the original render object's material and source")
    candidate = next(c for c in manifest["candidates"] if c["id"] == candidate_id)
    method = candidate.get("levelset_method")
    if method is not None and os.environ.get("KARMA_LEVELSET_METHOD") != str(method):
        raise RuntimeError("Worker level-set environment differs from the candidate")
    hou.setUpdateMode(hou.updateMode.Manual)
    hou.hipFile.load(manifest["snapshot_path"], suppress_save_prompt=True, ignore_load_warnings=True)
    # Keep original $HIP/$HIPNAME resolution without saving the user's HIP.
    hou.hipFile.setName(context["source_hip_path"])
    template, cache, port = _node_pair(hou, context["pfs_path"], context["cache_path"], manifest["schema_version"] >= 3)
    node = _surface_node(hou, manifest, candidate, template, cache, port, snapshot=True)
    target = _validate_render_route(hou, context)
    rop = hou.node(context["render_node_path"])
    if node is None or target is None or rop is None:
        raise RuntimeError("A candidate, target object or renderer is absent from the snapshot")
    material = _apply_material(hou, context, _material_spec(hou, context,
                               job.get("material_path", context.get("preview_material", {}).get("request"))),
                               manifest["session_id"])
    if node.userData("nb_flip_advisor_session") != manifest["session_id"]:
        raise RuntimeError("Candidate does not belong to this Advisor session")
    if any(not math.isclose(node.parm(k).eval(), v, rel_tol=1e-7, abs_tol=1e-9)
           for k, v in candidate["parameter_overrides"].items()):
        raise RuntimeError("Snapshot candidate settings differ from the prepared values")
    expected_conversion = "poly" if candidate["output_mode"] == "polygon" else "vdb"
    if node.parm("conversion").evalAsString() != expected_conversion:
        raise RuntimeError("Snapshot output representation differs from the candidate")
    exclude = rop.parm("excludeobjects")
    # Geometry is cooked in its original object coordinates; the original
    # Object Merge carrier then applies its existing transforms and material.
    source_parent = node.parent()
    source = source_parent.createNode("file", "advisor_disk_input")
    rendered = source_parent.createNode("file", "advisor_render_cache")
    node.setInput(context["input_port"], source)
    _set(source.parm("file"), context["source_files"][str(job["frames"][0])])
    # In headless Houdini, Manual mode can leave even force=True cooks empty.
    # The candidate now depends only on an explicit disk File SOP, not a solver.
    hou.setUpdateMode(hou.updateMode.AutoUpdate)
    directory = Path(job["directory"]) / candidate_id
    cache_dir, image_dir = directory / "cache", directory / "images"
    cache_dir.mkdir(exist_ok=True)
    image_dir.mkdir(exist_ok=True)
    cancel = Path(job["directory"]) / "cancel.requested"
    initialization_seconds = time.perf_counter() - loaded_at
    frames = job["frames"] if confirmation_frame is None else [confirmation_frame]
    for frame in frames:
        if cancel.exists():
            break
        result = _result_template(frame, job_id)
        result["material"] = material
        try:
            source_path = context["source_files"][str(frame)]
            if not Path(source_path).is_file():
                raise ValueError("Simulation cache is missing for frame {}".format(frame))
            hou.setFrame(frame)
            if exclude is not None and target in exclude.evalAsNodesAtFrame(frame):
                raise ValueError(f"Frame {frame}: {rop.path()} excludes the prepared preview object {target.path()}. "
                                 "Prepare a new comparison using the intended Karma render object.")
            _set(source.parm("file"), source_path)
            output = cache_dir / "frame_{:04d}.bgeo.sc".format(frame)
            exr = image_dir / "frame_{:04d}.exr".format(frame)
            png = image_dir / "frame_{:04d}.png".format(frame)
            if output.exists() or exr.exists() or png.exists():
                raise FileExistsError("Refusing to overwrite a previous preview result")
            start = time.perf_counter()
            node.cook(force=True)
            geometry = node.geometry()
            if not geometry.intrinsicValue("primitivecount"):
                raise ValueError("PFS produced no surface primitives")
            result["geometry"] = _geometry_stats(geometry, hou)
            geometry.saveToFile(str(output))
            result.update(geometry_seconds=time.perf_counter()-start, cache_path=str(output), cache_bytes=output.stat().st_size)
            result["geometry_timing_scope"] = "Disk input read, PFS cook, geometry statistics and .bgeo.sc write"
            _set(rendered.parm("file"), str(output))
            result["render_binding"] = _activate_render_route(hou, context, rendered, rop)
            if not context.get("render_proxy") and target.renderNode() != rendered:
                raise RuntimeError("Target object's render source was not switched to the cached candidate")
            if manifest["schema_version"] >= 4:
                proxy = context.get("render_proxy")
                if proxy:
                    _validate_render_route(hou, context, [rendered.path()])
                    if hou.node(proxy["merge_path"]).parm("objpath1").evalAsNode() != rendered:
                        raise RuntimeError("The Object Merge did not bind the candidate cache.")
                if Path(rendered.parm("file").evalAsString()).resolve() != output.resolve():
                    raise RuntimeError("The rendered SOP did not read the newly generated cache.")
                wires = lambda sop: [(w.inputIndex(), w.inputNode().path(), w.outputIndex())
                                     for w in sop.inputConnections() if w.inputIndex() != port]
                if sorted(wires(node)) != sorted(wires(template)) or node.input(port) != source:
                    raise RuntimeError("The candidate inputs differ from the prepared template.")
                actual_controls = {}
                for parm in template.parms():
                    if parm.name() in ("voxelsize", "adaptivity", "conversion") or parm.isDisabled():
                        continue
                    copied = node.parm(parm.name())
                    if copied is None or parm.parmTemplate().type() == hou.parmTemplateType.Button:
                        continue
                    actual_controls[parm.name()] = str(copied.eval())
                stat = Path(source_path).stat()
                signature = [actual_controls, sorted(wires(node)), str(Path(source_path).resolve()),
                             stat.st_size, stat.st_mtime_ns, rop.parm("camera").evalAsString(),
                             result["render_binding"]["render_object_path"]]
                result.update(comparison_valid=True, comparison_signature=hashlib.sha256(
                    json.dumps(signature, sort_keys=True).encode()).hexdigest(), simulation_input=source_path)
            # Never cook an upstream simulation during rendering.
            # This Karma HDA ignores RopNode.render(output_file=...) for its
            # internal USD ROP, so set the outer picture parameter explicitly.
            _set(rop.parm("picture"), str(exr))
            checkpoint_toggle = rop.parm("outputcheckpoint")
            if manifest["schema_version"] >= 5 and checkpoint_toggle is not None and checkpoint_toggle.eval():
                # Different candidates must never resume another surface's partial render.
                checkpoint = exr.with_suffix(".checkpoint")
                _set(rop.parm("productName"), str(checkpoint))
                result["checkpoint_path"] = str(checkpoint)
            if os.path.normcase(os.path.abspath(rop.parm("picture").evalAsString())) != os.path.normcase(str(exr.resolve())):
                raise RuntimeError("Karma output path did not resolve inside this preview job")
            start = time.perf_counter()
            rop.render(frame_range=(frame, frame, 1), output_file=str(exr), ignore_inputs=True)
            result["render_seconds"] = time.perf_counter()-start
            result["render_timing_scope"] = "Karma ROP wall time including scene export/loading and rendering; excludes geometry cache generation and PNG conversion"
            if not exr.is_file() or exr.stat().st_size == 0:
                raise RuntimeError("Karma did not produce the requested EXR")
            result.update(image_path=str(exr), render_status="complete")
            start = time.perf_counter()
            _preview(exr, png, context)
            result.update(preview_seconds=time.perf_counter()-start, preview_path=str(png), status="complete",
                          preview_transform=context["preview_color"], worker_initialization_seconds=initialization_seconds,
                          actual_levelset_environment=os.environ.get("KARMA_LEVELSET_METHOD"))
            if "render_check_settings" in manifest:
                try:
                    result.update(_alpha_evidence(hou, rop, target, rendered, candidate["output_mode"], png,
                                                  verify_stage_objects=manifest["schema_version"] >= 4))
                except Exception as exc:
                    # An unfamiliar stage only limits mask provenance.
                    result.update(liquid_only_alpha=False, alpha_note="Could not verify isolated liquid alpha: " + str(exc))
        except Exception as exc:
            result["error"] = str(exc)
            traceback.print_exc()
        _json_write(directory / "result_{:04d}.json".format(frame), result)
        _publish(manifest_path, job_id, candidate_id, result)
    return 0


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--controller", metavar="MANIFEST")
    mode.add_argument("--candidate", metavar="MANIFEST")
    parser.add_argument("--job", required=True)
    parser.add_argument("--id")
    parser.add_argument("--confirmation-frame", type=int)
    args = parser.parse_args()
    if args.controller:
        return controller(args.controller, args.job)
    if not args.id:
        parser.error("--id is required for a candidate worker")
    return candidate_worker(args.candidate, args.job, args.id, args.confirmation_frame)


if __name__ == "__main__":
    sys.exit(main())
