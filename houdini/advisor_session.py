"""Houdini session preparation, explicit selection, and isolated preview jobs."""
import contextlib
import datetime
import json
import math
import os
from pathlib import Path
import re
import runpy
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
PFS_TYPE = "particlefluidsurface::3.0"
CACHE_TYPE = "filecache::2.0"


def _api(name):
    return runpy.run_path(str(Path(__file__).with_name(name + ".py")))


def _hou(module=None):
    if module is None:
        import hou
        return hou
    return module


def _json_write(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def load_session(manifest):
    path = Path(manifest["manifest_path"] if isinstance(manifest, dict) else manifest).resolve()
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("schema_version") not in (2, 3, 4, 5) or Path(value["session_directory"]).resolve() != path.parent:
        raise ValueError("Invalid Advisor session manifest")
    value["manifest_path"] = str(path)
    return value


def _pid_running(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


@contextlib.contextmanager
def _manifest_lock(path):
    lock = Path(path).with_suffix(".lock")
    deadline = time.monotonic() + 10
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise RuntimeError("The session manifest is being updated; try again shortly")
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def update_session(path, change):
    path = Path(path).resolve()
    with _manifest_lock(path):
        value = load_session(path)
        change(value)
        _json_write(path, value)
    return value


def _frames(values, current):
    values = [current] if values is None else ([values] if isinstance(values, (int, float)) else list(values))
    result = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or int(value) != value:
            raise ValueError("Preview frame numbers must be integers")
        if int(value) not in result:
            result.append(int(value))
    if not result:
        raise ValueError("Specify at least one preview frame")
    return result


def _value(node, name, default=None):
    parm = node.parm(name)
    return parm.eval() if parm is not None else default


def _node_pair(hou, pfs_path=None, cache_path=None, allow_auxiliary=False):
    if bool(pfs_path) != bool(cache_path):
        raise ValueError("Specify pfs_path and cache_path together")
    if pfs_path:
        template, cache = hou.node(pfs_path), hou.node(cache_path)
    else:
        selected = list(hou.selectedNodes())
        templates = [n for n in selected if n.type().name() == PFS_TYPE]
        caches = [n for n in selected if n.type().name() == CACHE_TYPE]
        if len(selected) != 2 or len(templates) != 1 or len(caches) != 1:
            raise ValueError("Select the original PFS and its directly connected simulation File Cache")
        template, cache = templates[0], caches[0]
    if template is None or cache is None or template.type().name() != PFS_TYPE or cache.type().name() != CACHE_TYPE:
        raise ValueError("The specified PFS or File Cache could not be found")
    connections = template.inputConnections()
    if allow_auxiliary:
        particle_wire = next((c for c in connections if c.inputIndex() == 0), None)
        if (template.parent() != cache.parent() or particle_wire is None or particle_wire.inputNode() != cache
                or particle_wire.outputIndex() != 0):
            raise ValueError("Connect the simulation File Cache directly to PFS input 1 (particles).")
        port = 0
    else:
        if template.parent() != cache.parent() or len(connections) != 1 or connections[0].inputNode() != cache:
            raise ValueError("The File Cache must be the PFS template's only directly connected input")
        port = connections[0].inputIndex()
    parent = template.parent()
    if parent.type().category() != hou.objNodeTypeCategory() or parent.type().name() != "geo":
        raise ValueError("This workflow supports PFS/File Cache nodes directly inside a Geometry object")
    return template, cache, port


def _surface_proxy(hou, obj, source_parent, cache, allow_missing_source=False):
    """Find a single Object Merge importing this simulation's PFS branch.

    Follow SOP input wires only; never cook a solver or chase arbitrary files.
    A matching proxy keeps its material, transform and downstream SOP chain.
    """
    output = obj.renderNode()
    if output is None:
        return None
    pending, visited, merges = [output], set(), []
    while pending:
        node = pending.pop()
        if node in visited:
            continue
        visited.add(node)
        if node.type().name() == "object_merge":
            merges.append(node)
        pending.extend(n for n in node.inputs() if n is not None)
    if len(merges) != 1 or _value(merges[0], "numobj", 1) != 1:
        return None
    merge = merges[0]
    reference = merge.parm("objpath1").evalAsNode()
    if reference is None and allow_missing_source:
        # An explicitly chosen carrier may still point at a removed experiment
        # branch. Only recover an unambiguous absolute SOP path in this source.
        path = merge.parm("objpath1").evalAsString()
        parent_path, _, name = path.rpartition("/")
        if parent_path == source_parent.path() and re.fullmatch(r"[A-Za-z0-9_]+", name):
            return {"object_path": obj.path(), "merge_path": merge.path(), "pfs_paths": [],
                    "source_path": path, "source_missing": True, "render_sop_path": output.path()}
    if reference is None or reference.parent() != source_parent:
        return None
    pending, visited = [reference], set()
    pfs_paths = []
    uses_cache = False
    while pending:
        node = pending.pop()
        if node in visited:
            continue
        visited.add(node)
        if node.type().name() == PFS_TYPE:
            pfs_paths.append(node.path())
            if cache in node.inputs():
                uses_cache = True
                continue
        pending.extend(n for n in node.inputs() if n is not None)
    if uses_cache:
        return {"object_path": obj.path(), "merge_path": merge.path(), "pfs_paths": sorted(pfs_paths),
                "source_path": reference.path(), "render_sop_path": output.path()}
    return None


def _render_setup(hou, template, cache, render_object_path=None, *, rop=None, frames=()):
    parent = template.parent()
    proxies = []
    for obj in parent.parent().children():
        if obj != parent and obj.type().name() == "geo":
            proxy = _surface_proxy(hou, obj, parent, cache, allow_missing_source=obj.path() == render_object_path)
            if proxy:
                proxies.append(proxy)
    by_path = {p["object_path"]: p for p in proxies}
    paths = {parent.path(), *by_path}
    excluded = set()
    forced_by_frame = []
    candidate_paths = set(paths)
    if rop is not None:
        # Karma's node-reference lists expand bundles, relative names, wildcards
        # and subtraction using /obj as the base. They override viewport flags.
        for frame in frames or (hou.frame(),):
            omitted = {n.path() for n in rop.parm("excludeobjects").evalAsNodesAtFrame(frame)}
            excluded.update(omitted & paths)
            forced = {n.path() for n in rop.parm("objects").evalAsNodesAtFrame(frame)}
            forced_by_frame.append((forced & paths) - omitted)
            candidate_paths.intersection_update(n.path() for n in rop.parm("candobjects").evalAsNodesAtFrame(frame))
    allowed = paths - excluded
    if render_object_path is not None:
        target = hou.node(render_object_path)
        if target is None or target.type().name() != "geo":
            raise ValueError("render_object_path must identify an existing Geometry object")
        proxy = by_path.get(target.path())
        if target != parent and proxy is None:
            raise ValueError("The render object must import this PFS branch through one Object Merge")
        if target.path() in excluded:
            raise ValueError(f"Karma Exclude Objects includes {target.path()} on a preview frame. "
                             "Choose a non-excluded liquid object with render_object_path.")
    elif not allowed:
        raise ValueError("Karma Exclude Objects excludes every surface object for the selected simulation: "
                         + ", ".join(sorted(paths)))
    elif forced_by_frame and any(group != forced_by_frame[0] for group in forced_by_frame):
        raise ValueError("Karma Force Objects selects different liquid objects across the preview frames. "
                         "Specify one non-excluded render_object_path for the comparison.")
    elif forced_by_frame and forced_by_frame[0]:
        forced = forced_by_frame[0]
        if len(forced) > 1:
            raise ValueError("Multiple surface objects match Karma Force Objects. Set render_object_path "
                             "to one of: " + ", ".join(sorted(forced)))
        target = hou.node(next(iter(forced)))
        proxy = by_path.get(target.path())
    else:
        available = [p for p in proxies if p["object_path"] in allowed]
        visible = [p for p in available if p["object_path"] in candidate_paths and hou.node(p["object_path"]).isDisplayFlagSet()]
        choices = visible or available
        if len(choices) > 1 and not visible:
            # Hidden experiments often share a simulation cache, but import
            # distinct PFS outputs. Follow the selected template's own branch.
            exact = [p for p in choices if p["pfs_paths"] == [template.path()]]
            if len(exact) == 1:
                choices = exact
        if len(choices) > 1:
            reason = ("Multiple surface render objects are visible." if visible else
                      "Several hidden render objects import this cache; the PFS template does not identify a unique one.")
            options = ", ".join("{} (imports {})".format(p["object_path"], p["source_path"]) for p in choices)
            raise ValueError(f"{reason} Set render_object_path to the desired Geometry object. Available: {options}")
        proxy = choices[0] if choices else None
        target = hou.node(proxy["object_path"]) if proxy else parent
    return {
        "render_binding_version": 1,
        "simulation_object_path": parent.path(),
        "render_object_path": target.path(),
        "render_source_before": target.renderNode().path() if target.renderNode() else None,
        "render_proxy": proxy,
        "surface_object_paths": [parent.path()] + [p["object_path"] for p in proxies],
        "render_material_path": _value(target, "shop_materialpath", ""),
    }


def _validate_render_route(hou, context, allowed_source_paths=()):
    target = hou.node(context["render_object_path"])
    if target is None or target.type().name() != "geo":
        raise ValueError("The prepared render object is missing")
    proxy = context.get("render_proxy")
    if proxy:
        merge = hou.node(proxy["merge_path"])
        allowed = {proxy["source_path"], *allowed_source_paths}
        if (merge is None or merge.parent() != target or _value(merge, "numobj", 1) != 1
                or target.renderNode() is None or target.renderNode().path() != proxy["render_sop_path"]):
            raise ValueError("The render object's Object Merge or output changed; prepare a new session")
        referenced = merge.parm("objpath1").evalAsNode()
        still_missing = (referenced is None and proxy.get("source_missing")
                         and merge.parm("objpath1").evalAsString() == proxy["source_path"])
        if not still_missing and (referenced is None or referenced.path() not in allowed):
            raise ValueError("The render object's source changed; prepare a new session")
    return target


def _activate_render_route(hou, context, source_sop, rop):
    """Use the original carrier and suppress alternate copies of this surface."""
    target = hou.node(context["render_object_path"])
    proxy = context.get("render_proxy")
    if proxy:
        parm = hou.node(proxy["merge_path"]).parm("objpath1")
        parm.deleteAllKeyframes()
        parm.set(source_sop.path(), follow_parm_reference=False)
    else:
        source_sop.setDisplayFlag(True)
        source_sop.setRenderFlag(True)
    hidden = [p for p in context.get("surface_object_paths", []) if p != target.path()]
    for path in hidden:
        obj = hou.node(path)
        if obj is not None:
            obj.setDisplayFlag(False)
    target.setDisplayFlag(True)
    for name, extra in (("objects", [target.path()]), ("excludeobjects", hidden)):
        parm = rop.parm(name)
        if parm is None:
            raise ValueError("The Karma ROP has no {} parameter".format(name))
        current = parm.evalAsString()
        values = [p for p in extra if p not in current.split()]
        if values:
            parm.deleteAllKeyframes()
            parm.set(" ".join([current] + values).strip(), follow_parm_reference=False)
    return {"render_object_path": target.path(),
            "material_path": _value(target, "shop_materialpath", ""),
            "source_sop_path": source_sop.path(), "excluded_surface_objects": hidden,
            "proxy_merge_path": proxy["merge_path"] if proxy else None}


def _material_request(value):
    if value is None or value == "inherit":
        return "inherit"
    if not isinstance(value, str) or (value != "default" and not value.startswith("/")):
        raise ValueError("material_path must be an absolute material node path, 'default', or 'inherit'")
    return value


def _material_spec(hou, context, request=None):
    request = _material_request(request)
    target = hou.node(context["render_object_path"])
    if request == "inherit":
        path = context.get("render_material_path", _value(target, "shop_materialpath", ""))
        return {"request": request, "mode": "inherited", "path": path}
    if request == "default":
        return {"request": request, "mode": "default", "path": None,
                "parameters": {"base": 0.0, "specular": 1.0, "specular_roughness": 0.02,
                               "specular_IOR": 1.333, "transmission": 1.0, "thin_walled": 0}}
    material = hou.node(request)
    if material is None or material.type().category() != hou.vopNodeTypeCategory():
        raise ValueError("The requested material node is unavailable: " + request)
    return {"request": request, "mode": "explicit", "path": material.path()}


def _apply_material(hou, context, spec, session_id):
    spec = dict(spec)
    if spec["mode"] == "default":
        name = "advisor_water_" + session_id.rsplit("_", 1)[-1]
        material = hou.node("/mat/" + name)
        if material is None or material.userData("nb_flip_advisor_session") != session_id:
            material = hou.node("/mat").createNode("mtlxstandard_surface", name)
            material.setUserData("nb_flip_advisor_session", session_id)
        for key, value in spec["parameters"].items():
            parm = material.parm(key)
            parm.deleteAllKeyframes()
            parm.set(value, follow_parm_reference=False)
        spec["path"] = material.path()
    target = hou.node(context["render_object_path"])
    parm = target.parm("shop_materialpath")
    if parm is None:
        raise ValueError("The render object has no material binding parameter")
    if parm.evalAsString() != spec["path"]:
        parm.deleteAllKeyframes()
        parm.set(spec["path"], follow_parm_reference=False)
    return spec


def _color_settings(hou, display=None, view=None, source=None):
    result = {"display": display, "view": view, "input_space": source}
    try:
        import PyOpenColorIO as ocio
        config_path = hou.Color.ocio_configPath()
        cfg = ocio.Config.CreateFromFile(config_path)
        result["config_path"] = config_path
        result["display"] = display or hou.Color.ocio_defaultDisplay() or cfg.getDefaultDisplay()
        result["view"] = view or hou.Color.ocio_defaultView() or cfg.getDefaultView(result["display"])
        linear = cfg.getColorSpace("scene_linear")
        result["input_space"] = source or (linear.getName() if linear else None)
        if not result["display"] or not result["view"] or not result["input_space"]:
            raise ValueError("The OCIO display transform is incomplete")
        # Validate the named display/view/space before a costly render starts.
        if cfg.getColorSpace(result["input_space"]) is None or result["view"] not in list(cfg.getViews(result["display"])):
            raise ValueError("The requested OCIO color space, display or view was not found")
        result["status"] = "ready"
    except Exception as exc:
        result.update(status="unavailable", error=str(exc))
    return result


def inspect_context(render_node="/out/karma1", frames=None, hou_module=None, pfs_path=None,
                    cache_path=None, preview_display=None, preview_view=None, preview_input_space=None,
                    render_object_path=None, material_path=None, allow_auxiliary=False):
    hou = _hou(hou_module)
    template, cache, port = _node_pair(hou, pfs_path, cache_path, allow_auxiliary)
    rop = hou.node(render_node)
    if rop is None or rop.type().name() != "karma":
        raise ValueError("Specify an existing Karma ROP, for example /out/karma1")
    scene_frames = _frames(frames, hou.frame())
    file_parm = cache.parm("file")
    if file_parm is None:
        raise ValueError("The simulation File Cache has no file parameter")
    files = {str(frame): os.path.abspath(file_parm.evalAsStringAtFrame(frame)) for frame in scene_frames}
    render_keys = ("engine", "camera", "pathtracedsamples", "enablemblur", "denoiser",
                   "reflectionlimit", "refractionlimit", "diffuselimit", "volumelimit",
                   "resolutionx", "resolutiony", "override_camerares", "res_fraction", "res_overridex", "res_overridey",
                   "objects", "candobjects", "excludeobjects", "allframesatonce", "ocio")
    settings = {name: _value(rop, name) for name in render_keys if rop.parm(name) is not None}
    camera = hou.node(str(settings.get("camera", "")))
    camera_settings = {name: _value(camera, name) for name in ("resx", "resy", "focal", "aperture", "shutter")} if camera else {}
    if camera is None:
        raise ValueError("The Karma ROP does not reference an available camera")
    if settings.get("ocio") and preview_input_space is None:
        raise ValueError("Karma output color filtering is enabled; specify preview_input_space to avoid a second display transform")
    bin_dir = Path(hou.text.expandString("$HFS")) / "bin"
    render_setup = _render_setup(hou, template, cache, render_object_path, rop=rop, frames=scene_frames)
    render_setup["preview_material"] = _material_spec(hou, render_setup, material_path)
    return {
        "pfs_path": template.path(), "cache_path": cache.path(), "input_port": port,
        "render_node_path": rop.path(), **render_setup,
        "particle_separation": float(_value(template, "particlesep")),
        "template_voxel_scale": float(_value(template, "voxelsize")),
        "template_adaptivity": float(_value(template, "adaptivity")),
        "renderer_engine": str(settings.get("engine", "")), "render_settings": settings,
        "camera_settings": camera_settings, "source_hip_path": hou.hipFile.path(),
        "source_working_directory": os.getcwd(), "source_cache_pattern": file_parm.unexpandedString(),
        "source_cache_loadfromdisk": bool(_value(cache, "loadfromdisk", False)),
        "source_files": files, "frames": scene_frames, "fps": hou.fps(),
        "simulation_frame_range": {k: _value(cache, p) for k, p in (("start", "f1"), ("end", "f2"), ("step", "f3"))},
        "houdini_version": hou.applicationVersionString(),
        "original_levelset_method": hou.getenv("KARMA_LEVELSET_METHOD") or "0",
        "xpu_device_selection": hou.getenv("KARMA_XPU_DEVICES"),
        "hython_path": str(bin_dir / ("hython.exe" if os.name == "nt" else "hython")),
        "iconvert_path": str(bin_dir / ("iconvert.exe" if os.name == "nt" else "iconvert")),
        "preview_color": _color_settings(hou, preview_display, preview_view, preview_input_space),
    }


def _restore_flags(parent, display, render):
    for node in parent.children():
        if hasattr(node, "isDisplayFlagSet") and node.isDisplayFlagSet() and node != display:
            node.setDisplayFlag(False)
        if hasattr(node, "isRenderFlagSet") and node.isRenderFlagSet() and node != render:
            node.setRenderFlag(False)
    if display is not None:
        display.setDisplayFlag(True)
    if render is not None:
        render.setRenderFlag(True)


def _snapshot(hou, path):
    # mwrite -n is Save Copy: preserve live HIP name and unsaved status.
    token = str(path).replace("\\", "/").replace("$", "\\$").replace("`", "\\`")
    output, error = hou.hscript('mwrite -n "{}"'.format(token))
    if not Path(path).is_file():
        raise RuntimeError("Could not save the preview scene snapshot: " + (error or output))


def _source_signature(template, cache, frame):
    # rawValue preserves expressions and unexpanded file paths when the playhead moves.
    return {"pfs_parameters": {p.name(): p.rawValue() for p in template.parms()},
            "inputs": [[c.inputIndex(), c.inputNode().path(), c.outputIndex()] for c in template.inputConnections()],
            "simulation_file": cache.parm("file").evalAsStringAtFrame(frame),
            "particle_separation": template.parm("particlesep").evalAtFrame(frame)}


def _pfs_separation(template, frame):
    """Resolve the spacing without cooking a live container or simulation branch."""
    wire = next((c for c in template.inputConnections() if c.inputIndex() == 1), None)
    if wire is None:
        return float(template.parm("particlesep").evalAtFrame(frame)), "pfs_parameter"
    source = wire.inputNode()
    if (source.type().name() == "flipcontainer" and wire.outputIndex() == 1
            and not source.isBypassed() and source.parm("particlesep") is not None):
        return float(source.parm("particlesep").evalAtFrame(frame)), source.path() + "/particlesep"
    # Other SOP chains may modify the container detail attribute. The disabled
    # PFS field cannot establish their spacing; preview VDBs carry their actual size.
    return None, "unresolved_container_input"


def _projected_spacing(hou, context, center, separation, frame):
    """Horizontal pixel footprint of one Scale-1 voxel, near the cached fluid center."""
    def unavailable(reason):
        return {"pixels_per_voxel": None, "reason": reason}
    if center is None or separation is None:
        return unavailable("The cache bounds or effective particle separation are unknown.")
    if hou.updateModeSetting() == hou.updateMode.Manual:
        return unavailable("Camera transforms can be stale in Manual update mode.")
    proxy = context.get("render_proxy")
    obj = hou.node(context["simulation_object_path"])
    if proxy:
        merge = hou.node(proxy["merge_path"])
        output = hou.node(proxy["render_sop_path"])
        # A downstream transform/deformer could move the liquid relative to the camera.
        while output and output != merge and output.type().name() in ("null", "material", "normal"):
            output = output.input(0)
        transform = merge.parm("xformtype").evalAsStringAtFrame(frame)
        if output != merge or merge.parm("invertxform").evalAtFrame(frame):
            return unavailable("A downstream SOP or inverted object transform affects projection.")
        if transform == "none":
            obj = merge.parent()
        elif transform == "object":
            if merge.parm("xformpath").evalAsStringAtFrame(frame):
                return unavailable("The Object Merge uses a custom transform.")
            if obj.worldTransformAtTime(hou.frameToTime(frame)) != merge.parent().worldTransformAtTime(hou.frameToTime(frame)):
                return unavailable("The Object Merge has no explicit transform target and object spaces differ.")
    camera = hou.node(context["render_settings"]["camera"])
    rop = hou.node(context["render_node_path"])
    time_value = hou.frameToTime(frame)
    transform = obj.worldTransformAtTime(time_value) * camera.worldTransformAtTime(time_value).inverted()
    position = hou.Vector3(center) * transform
    depth = -position[2]
    projection = camera.parm("projection").evalAsStringAtFrame(frame)
    if depth <= 0 or projection not in ("perspective", "ortho"):
        return unavailable("The fluid center is behind the camera or the lens projection is unsupported.")
    # Karma Render Settings authors the base horizontal resolution. The ROP
    # can additionally scale/override it; do not reuse the viewport dimensions.
    width = float(rop.parm("resolutionx").evalAtFrame(frame))
    if rop.parm("override_camerares").evalAtFrame(frame):
        fraction = rop.parm("res_fraction").evalAsStringAtFrame(frame)
        width = (float(rop.parm("res_overridex").evalAtFrame(frame)) if fraction == "specific"
                 else width * float(fraction))
    window = float(camera.parm("winsizex").evalAtFrame(frame))
    if projection == "ortho":
        visible_width = camera.parm("orthowidth").evalAtFrame(frame) * window
    else:
        unit_mm = {"mm": 1, "m": 1000, "nm": 1e-6, "in": 25.4, "ft": 304.8}
        unit = camera.parm("focalunits").evalAsStringAtFrame(frame)
        focal = camera.parm("focal").evalAtFrame(frame) * unit_mm.get(unit, 0)
        if focal <= 0:
            return unavailable("The camera focal length could not be resolved.")
        visible_width = depth * camera.parm("aperture").evalAtFrame(frame) * window / focal
    if min(width, visible_width) <= 0:
        return unavailable("The camera window or render resolution is invalid.")
    # Local derivative also handles rotated and non-uniformly scaled liquid objects.
    x_derivatives = []
    for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
        dx, _, dz = hou.Vector3(axis).multiplyAsDir(transform)
        x_derivatives.append(dx + position[0] * dz / depth if projection == "perspective" else dx)
    return {"pixels_per_voxel": math.hypot(*x_derivatives) * separation * width / visible_width,
            "frame": frame, "camera": camera.path(), "cache_center": center, "depth": depth,
            "image_width": width, "projection": projection, "basis": "Horizontal estimate at the cached fluid center, scale 1."}


def _surface_node(hou, manifest, candidate, template, cache, port, snapshot=False):
    if manifest["schema_version"] == 2:
        return hou.node(candidate["pfs_node_path"])
    if not snapshot:
        if _source_signature(template, cache, manifest["frames"][0]) != manifest["source_signature"]:
            raise ValueError("The PFS settings, inputs or simulation source changed. Prepare the comparison again.")
        context = manifest["context"]
        if "particle_separation_source" in context and _pfs_separation(template, manifest["frames"][0]) != (
                context["particle_separation"], context["particle_separation_source"]):
            raise ValueError("The PFS container spacing changed. Prepare the comparison again.")
        if candidate.get("pfs_node_path"):
            return hou.node(candidate["pfs_node_path"])
        for child in template.parent().children():
            if (child.type().name() == PFS_TYPE and child.userData("nb_flip_advisor_session") == manifest["session_id"]
                    and child.userData("nb_flip_advisor_candidate") == candidate["id"]):
                return child
    variant = ("advisor_" + candidate["id"], "poly" if candidate["output_mode"] == "polygon" else "vdb", candidate["label"])
    parent = template.parent()
    display, render = parent.displayNode(), parent.renderNode()
    node = None
    try:
        node, _, _, _ = _api("create_pfs_variants")["_create_variant"](template, cache, port, variant, candidate["parameter_overrides"])
        for wire in template.inputConnections():
            node.setInput(wire.inputIndex(), wire.inputNode(), wire.outputIndex())
        node.setDisplayFlag(False)
        node.setRenderFlag(False)
        node.setSelected(False)
        node.setUserData("nb_flip_advisor_session", manifest["session_id"])
        node.setUserData("nb_flip_advisor_candidate", candidate["id"])
        return node
    except Exception:
        if node is not None:
            node.destroy()
        raise
    finally:
        _restore_flags(parent, display, render)


def _input_advice(hou, template, cache, frame, preference, required_output):
    rules = _api("surface_recommendations")
    path = cache.parm("file").evalAsStringAtFrame(frame)
    sample = rules["read_surface_sample"](hou, path)
    separation, source = _pfs_separation(template, frame)
    advice = rules["build_advice"](sample, separation, preference, required_output)
    advice["particle_separation"] = separation
    advice["particle_separation_source"] = source
    advice["input_frame"] = frame
    advice["input_cache_file"] = path
    return advice


def _print_suggestions(advice):
    if advice.get("tradeoffs"):
        labels = {c["id"]: c["label"] for c in advice["candidates"]}
        for item in advice["tradeoffs"]:
            print(f"{item['role'].title()}: {labels[item['candidate_id']]}")
        if advice.get("recommendation") is not None:
            print(f"Requested {advice['preference']} priority: {advice['recommendation']['label']}")
    elif advice.get("recommendation"):
        print("Suggested candidate: " + advice["recommendation"]["label"])


def recommend_surface(preference=None, required_output="any", frame=None, pfs_path=None, cache_path=None, hou_module=None):
    """Read-only advice, also usable before a camera or render object exists."""
    hou = _hou(hou_module)
    template, cache, _ = _node_pair(hou, pfs_path, cache_path, allow_auxiliary=True)
    frame = _frames([frame] if frame is not None else None, hou.frame())[0]
    advice = _input_advice(hou, template, cache, frame, preference, required_output)
    print(advice["reasons"][0])
    _print_suggestions(advice)
    return advice


def prepare_surface_comparison(preference=None, required_output="any", render_node="/out/karma1", frames=None,
                       output_root=None, hou_module=None, pfs_path=None, cache_path=None, preview_display=None,
                       preview_view=None, preview_input_space=None, render_object_path=None, material_path=None,
                       focus_region=None, liquid_only_alpha=False):
    """Prepare shot trials; optional normalized coordinates mark a focus in the full-frame review."""
    region = _api("surface_image_checks")["validate_focus_region"](focus_region)
    if not isinstance(liquid_only_alpha, bool):
        raise ValueError("liquid_only_alpha must be True or False")
    return _prepare(preference=preference, required_output=required_output, render_node=render_node,
                    frames=frames, output_root=output_root, hou_module=hou_module, pfs_path=pfs_path,
                    cache_path=cache_path, preview_display=preview_display, preview_view=preview_view,
                    preview_input_space=preview_input_space, render_object_path=render_object_path,
                    material_path=material_path, version=3,
                    render_check_settings={"focus_region": region, "liquid_only_alpha": liquid_only_alpha})


def prepare_polygon_comparison(render_node="/out/karma1", frames=None, *, trial_budget=8,
                       scale_range=(0.25, 2.0), adaptivity_range=(0.0, 0.1), requested_configs=(),
                       seed=None, target_frame_count=None, max_total_seconds=None, max_cache_mb=None,
                       time_tie_seconds=0.0, balanced_time_extra=None, balanced_cache_extra=0.15,
                       focus_region=None, liquid_only_alpha=False, pfs_path=None, cache_path=None,
                       render_object_path=None, material_path=None, output_root=None, hou_module=None,
                       preview_display=None, preview_view=None, preview_input_space=None,
                       confirmation_frame=None, exclude_cases=(), max_render_seconds=None, balanced_render_extra=None):
    """Plan Polygon trials for this shot. Roles are determined after rendering."""
    region = _api("surface_image_checks")["validate_focus_region"](focus_region)
    if not isinstance(liquid_only_alpha, bool):
        raise ValueError("liquid_only_alpha must be True or False")
    allowances = {k: v for k, v in (("balanced_time_extra", balanced_time_extra),
                                     ("balanced_render_extra", balanced_render_extra)) if v is not None}
    costs = _api("polygon_choices")["validate_policy"](
        target_frame_count=target_frame_count, max_total_seconds=max_total_seconds,
        max_render_seconds=max_render_seconds, max_cache_mb=max_cache_mb,
        time_tie_seconds=time_tie_seconds, balanced_cache_extra=balanced_cache_extra, **allowances)
    return _prepare(version=5, render_node=render_node, frames=frames, output_root=output_root,
                    hou_module=hou_module, pfs_path=pfs_path, cache_path=cache_path,
                    preview_display=preview_display, preview_view=preview_view,
                    preview_input_space=preview_input_space, render_object_path=render_object_path,
                    material_path=material_path, cost_policy=costs, confirmation_frame=confirmation_frame,
                    trial_options=dict(trial_budget=trial_budget, scale_range=scale_range,
                                       adaptivity_range=adaptivity_range, requested_configs=requested_configs,
                                       seed=seed, exclude_cases=exclude_cases),
                    render_check_settings={"focus_region": region, "liquid_only_alpha": liquid_only_alpha})


def prepare_advisor(preference=None, scene_id=None, *legacy_args, **kwargs):
    """Use shot-based tradeoffs unless the caller requests the declared-case workflow."""
    if scene_id is not None or legacy_args or "include_method0" in kwargs or "candidate_overrides" in kwargs:
        return _prepare("balanced" if preference is None else preference, scene_id, *legacy_args, **kwargs)
    if preference is not None or "required_output" in kwargs:
        return prepare_surface_comparison(preference=preference, **kwargs)
    return prepare_polygon_comparison(**kwargs)


def _prepare(preference="balanced", scene_id=None, required_output="any", render_node="/out/karma1",
                    frames=None, output_root=None, include_method0=False, candidate_overrides=None,
                    hou_module=None, pfs_path=None, cache_path=None, preview_display=None,
                    preview_view=None, preview_input_space=None, render_object_path=None, material_path=None, version=2,
                    render_check_settings=None, cost_policy=None, trial_options=None, confirmation_frame=None):
    hou = _hou(hou_module)
    context = inspect_context(render_node, frames, hou, pfs_path, cache_path,
                              preview_display, preview_view, preview_input_space, render_object_path, material_path, version >= 3)
    template, cache, port = _node_pair(hou, context["pfs_path"], context["cache_path"], version >= 3)
    if version >= 3:
        frame = context["frames"][0]
        if version >= 4:
            path = context["source_files"][str(frame)]
            sample, center = _api("surface_recommendations")["read_surface_sample"](hou, path, include_bounds=True)
            separation, source = _pfs_separation(template, frame)
            try:
                projection = _projected_spacing(hou, context, center, separation, frame)
            except (hou.Error, AttributeError, ValueError, ZeroDivisionError) as exc:
                projection = {"pixels_per_voxel": None, "reason": f"Unable to resolve the camera footprint: {exc}"}
            context["voxel_projection"] = projection
            advice = _api("polygon_trials")["plan_trials"](sample=sample, particle_separation=separation,
                         pixels_per_voxel=projection["pixels_per_voxel"],
                         reserve_confirmation=confirmation_frame is not None, **trial_options)
            advice.update(particle_separation=separation, particle_separation_source=source, input_frame=frame,
                          input_cache_file=path)
            if confirmation_frame is not None:
                confirmation_frame = _frames([confirmation_frame], frame)[0]
                if confirmation_frame in context["frames"]:
                    raise ValueError("Choose a confirmation_frame outside the primary preview frames.")
                context["source_files"][str(confirmation_frame)] = os.path.abspath(cache.parm("file").evalAsStringAtFrame(confirmation_frame))
        else:
            advice = _input_advice(hou, template, cache, frame, preference, required_output)
        context["particle_separation"] = advice["particle_separation"]
        context["particle_separation_source"] = advice["particle_separation_source"]
        if context["renderer_engine"] != "xpu":
            advice["reasons"].append("The timing evidence was collected with Karma XPU. Verify timing on this renderer.")
    else:
        advice = _api("advisor_rules")["build_advice"](context, preference, required_output, scene_id, include_method0)
    builder = _api("create_pfs_variants")
    overrides = {} if candidate_overrides is None else candidate_overrides
    if not isinstance(overrides, dict) or any(k not in {c["id"] for c in advice["candidates"]} for k in overrides):
        raise ValueError("candidate_overrides must be a dictionary keyed by candidate ID")
    for candidate in advice["candidates"]:
        cid = candidate["id"]
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,60}", cid):
            raise ValueError("Invalid candidate ID")
        requested = overrides.get(cid, {})
        if not isinstance(requested, dict) or "particlesep" in requested or "conversion" in requested:
            raise ValueError("Candidate overrides must be dictionaries and cannot change particlesep or conversion")
        candidate["parameter_overrides"].update(requested)
        if candidate["output_mode"] == "vdb" and "adaptivity" in candidate["parameter_overrides"]:
            raise ValueError("Adaptivity is not an override for direct Surface VDB")
        builder["_validate_parameter_overrides"](template, candidate["parameter_overrides"], hou)
        if candidate["parameter_overrides"].get("voxelsize", 0) <= 0 or candidate["parameter_overrides"].get("adaptivity", 0) < 0:
            raise ValueError("Voxel Scale must be positive and Adaptivity cannot be negative")
        if version == 2:
            candidate["voxel_size"] = context["particle_separation"] * candidate["parameter_overrides"]["voxelsize"]
        if requested:
            candidate["historical_measurements"] = []
            candidate["reason"] += "; using the explicit parameter overrides for this session"
    advice["recommendation"] = next((c for c in advice["candidates"] if c["id"] == advice.get("recommendation_id")), None)
    parent = template.parent()
    mode, display, render = hou.updateModeSetting(), parent.displayNode(), parent.renderNode()
    selected = list(hou.selectedNodes())
    before_path = hou.hipFile.path()
    before_dirty = hou.hipFile.hasUnsavedChanges()
    root = Path(output_root or ROOT / "NB-FLIP_advisor_runs").expanduser().resolve()
    session_id = "advisor_" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ_") + uuid.uuid4().hex[:8]
    directory = root / session_id
    directory.mkdir(parents=True, exist_ok=False)
    manifest_path = directory / "advisor.json"
    snapshot_path = directory / "snapshot.hipnc"
    created = []
    metadata = _api("create_experiment")
    originals = [metadata["_node_configuration"](n) for n in (template, cache)]
    manifest = {
        "schema_version": version, "session_id": session_id, "session_directory": str(directory),
        "manifest_path": str(manifest_path), "snapshot_path": str(snapshot_path),
        "created_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "context": context, "advice": advice, "frames": context["frames"],
        "candidates": [], "selection": None, "test_status": "not_started", "jobs": [],
        "source_configuration": {"pfs": originals[0], "cache": originals[1]},
    }
    if version >= 3:
        manifest["source_signature"] = _source_signature(template, cache, context["frames"][0])
        manifest["render_check_settings"] = render_check_settings or {"focus_region": None, "liquid_only_alpha": False}
    if version >= 4:
        manifest["cost_policy"] = cost_policy
        manifest["confirmation_frame"] = confirmation_frame
        manifest["render_check_settings"]["fine_reference"] = advice["trial_policy"]["fine_reference"]
    try:
        hou.setUpdateMode(hou.updateMode.Manual)
        for candidate in advice["candidates"]:
            if version >= 3:
                manifest["candidates"].append(dict(candidate, pfs_node_path=None, status="planned", results=[]))
                continue
            variant = ("advisor_" + candidate["id"], "poly" if candidate["output_mode"] == "polygon" else "vdb", candidate["label"])
            node, _, _, sensitive = builder["_create_variant"](template, cache, port, variant, candidate["parameter_overrides"])
            created.append(node)
            node.setDisplayFlag(False)
            node.setRenderFlag(False)
            node.setSelected(False)
            node.setUserData("nb_flip_advisor_session", session_id)
            node.setUserData("nb_flip_advisor_candidate", candidate["id"])
            node.setComment(candidate["label"] + "\n" + candidate["reason"])
            record = dict(candidate)
            record.update(pfs_node_path=node.path(), status="prepared", results=[],
                          actual_parameters={key: node.parm(key).eval() for key in ("particlesep", "voxelsize", "adaptivity")},
                          copy_audit={"passed": True, "intentional_parameters": ["conversion"] + list(candidate["parameter_overrides"]), "sensitive_expressions": sensitive})
            manifest["candidates"].append(record)
        _restore_flags(parent, display, render)
        for node in hou.selectedNodes():
            node.setSelected(False)
        for node in selected:
            node.setSelected(True)
        if [metadata["_node_configuration"](n) for n in (template, cache)] != originals:
            raise RuntimeError("Original node settings changed during preparation")
        _snapshot(hou, snapshot_path)
        if hou.hipFile.path() != before_path:
            raise RuntimeError("Saving the snapshot changed the current HIP path")
        # New candidate nodes intentionally make the scene dirty, never mark an old unsaved scene clean.
        if hou.isUIAvailable() and before_dirty and not hou.hipFile.hasUnsavedChanges():
            raise RuntimeError("Saving the snapshot cleared the scene's unsaved state")
        _json_write(manifest_path, manifest)
        report = _api("advisor_report")["write_report"](manifest)
        _print_suggestions(advice)
        print("Prepared {} candidates; preview frames: {}.".format(len(manifest["candidates"]), ", ".join(map(str, manifest["frames"]))))
        if version >= 4:
            print("Polygon trial budget: {}. Render the previews to determine Cost, Detail and Balanced."
                  .format(advice["trial_policy"]["trial_budget"]))
        print("Preview object: {} | Camera: {}".format(context["render_object_path"], context["render_settings"]["camera"]))
        if (context.get("render_proxy") or {}).get("source_missing"):
            print("The chosen Object Merge points to a missing SOP. Previews use each candidate in the scene copy.")
        print("Comparison page: " + report)
        print("Session manifest: " + str(manifest_path))
        return manifest
    except Exception:
        for node in reversed(created):
            try:
                node.destroy()
            except Exception:
                pass
        # Remove only files created by this failed preparation, never recurse over user paths.
        for path in (snapshot_path, manifest_path, directory / "comparison.html"):
            if path.is_file():
                path.unlink()
        try:
            directory.rmdir()
        except OSError:
            pass
        raise
    finally:
        _restore_flags(parent, display, render)
        for node in hou.selectedNodes():
            node.setSelected(False)
        for node in selected:
            node.setSelected(True)
        hou.setUpdateMode(mode)


def run_preview(manifest, candidate_ids=None, frames=None, background=True, timeout_seconds=None,
                material_path=None):
    value = load_session(manifest)
    if value["context"].get("render_binding_version") != 1:
        raise ValueError("Prepare a new Advisor session to capture the original render object and material")
    request = (_material_request(material_path) if material_path is not None else
               value["context"].get("preview_material", {}).get("request", "inherit"))
    initial_pool = value["advice"]["candidates"] if value["schema_version"] >= 4 else value["candidates"]
    chosen = list(candidate_ids) if candidate_ids is not None else [c["id"] for c in initial_pool]
    if not chosen or len(set(chosen)) != len(chosen) or any(cid not in {c["id"] for c in value["candidates"]} for cid in chosen):
        raise ValueError("Select valid candidate IDs without duplicates")
    selected_frames = _frames(frames, value["frames"][0]) if frames is not None else list(value["frames"])
    if any(f not in value["frames"] for f in selected_frames):
        raise ValueError("Preview frames must be a subset of the frames given to prepare_advisor")
    if value["schema_version"] >= 4:
        if len(chosen) > value["advice"]["trial_policy"]["trial_budget"]:
            raise ValueError("The requested candidates exceed the preview budget.")
        fine = value["render_check_settings"]["fine_reference"]
        if fine and fine not in chosen:
            raise ValueError("Include the planned fine reference for a comparable Polygon preview.")
    if not value["context"]["source_cache_loadfromdisk"]:
        raise ValueError("Preview tests require Load from Disk on the simulation File Cache")
    for frame in selected_frames:
        path = value["context"]["source_files"][str(frame)]
        if not Path(path).is_file():
            raise ValueError("Simulation cache missing for frame {}: {}".format(frame, path))
    if timeout_seconds is not None and (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("timeout_seconds must be positive")
    executable = Path(value["context"]["hython_path"])
    if not executable.is_file() or not Path(value["snapshot_path"]).is_file():
        raise ValueError("The hython executable or session snapshot is missing")
    if value["context"]["preview_color"].get("status") != "ready":
        raise ValueError("Preview color settings are unavailable: " + value["context"]["preview_color"].get("error", "unknown reason"))
    if not Path(value["context"]["iconvert_path"]).is_file():
        raise ValueError("The Houdini iconvert executable is missing")
    job_id = "test_" + uuid.uuid4().hex[:10]
    directory = Path(value["session_directory"]) / "tests" / job_id
    directory.mkdir(parents=True, exist_ok=False)
    job = {"id": job_id, "candidate_ids": chosen, "frames": selected_frames, "status": "queued",
           "directory": str(directory), "timeout_seconds": timeout_seconds, "log_path": str(directory / "controller.log"),
           "material_path": request, "adaptive": value["schema_version"] >= 4 and candidate_ids is None}
    def reserve(current):
        if current.get("test_status") in ("queued", "running", "stopping"):
            raise ValueError("This session already has a preview job running")
        current["test_status"] = "queued"
        current["jobs"].append(job)
    try:
        value = update_session(value["manifest_path"], reserve)
    except Exception:
        directory.rmdir()
        raise
    command = [str(executable), "-B", str(Path(__file__).with_name("advisor_worker.py")), "--controller", value["manifest_path"], "--job", job_id]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        with open(job["log_path"], "w", encoding="utf-8") as log:
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT), creationflags=flags, env=env)
        def register_controller(current):
            next(j for j in current["jobs"] if j["id"] == job_id)["controller_pid"] = process.pid
        update_session(value["manifest_path"], register_controller)
    except Exception as exc:
        def fail(current):
            current["test_status"] = "failed"
            current["jobs"][-1].update(status="failed", error=str(exc))
        update_session(value["manifest_path"], fail)
        raise
    if not background:
        process.wait()
        return advisor_status(value["manifest_path"])
    print("Preview job started in the background. Use advisor_status to check progress.")
    return {"status": "queued", "job_id": job_id, "pid": process.pid, "manifest_path": value["manifest_path"], "log_path": job["log_path"]}


def advisor_status(manifest):
    value = load_session(manifest)
    if value.get("test_status") in ("queued", "running", "stopping") and value["jobs"]:
        job = value["jobs"][-1]
        if job.get("controller_pid") and not _pid_running(job["controller_pid"]):
            worker_alive = _pid_running(job.get("worker_pid"))
            if worker_alive:
                (Path(job["directory"]) / "cancel.requested").touch(exist_ok=True)
            def recover(current):
                active = next(j for j in current["jobs"] if j["id"] == job["id"])
                if active != current["jobs"][-1] or active["status"] not in ("queued", "running", "stopping"):
                    return
                status = "stopping" if worker_alive else "failed"
                current["test_status"] = status
                active.update(status=status, error="The background controller exited before completing the job. See controller.log.")
            value = update_session(value["manifest_path"], recover)
    report = _api("advisor_report")["write_report"](value)
    latest = value["jobs"][-1] if value["jobs"] and value["schema_version"] >= 4 else None
    def current_results(candidate):
        return [r for r in candidate["results"] if latest is None or r.get("job_id") == latest["id"]]
    result = {"status": value["test_status"], "manifest_path": value["manifest_path"], "report_path": report,
              "candidates": [{
                  "id": c["id"], "status": c["status"],
                  "completed_frames": [r["frame"] for r in current_results(c) if r["status"] == "complete"],
                  "failed_frames": [r["frame"] for r in current_results(c) if r["status"] == "failed"],
              } for c in value["candidates"] if latest is None or c["id"] in latest["candidate_ids"]]}
    print("Preview status: " + result["status"] + "; comparison page: " + report)
    if value["jobs"] and result["status"] in ("failed", "partial", "stopping"):
        last = value["jobs"][-1]
        errors = [last["error"]] if last.get("error") else []
        errors.extend(r["error"] for c in value["candidates"] for r in c["results"]
                      if r.get("job_id") == last["id"] and r.get("error"))
        result["errors"] = list(dict.fromkeys(errors))
        if result["errors"]:
            print("Preview error: " + result["errors"][0])
    if value["jobs"] and "render_review" in value["jobs"][-1]:
        result["render_review"] = value["jobs"][-1]["render_review"]
        print("Render checks: " + result["render_review"]["status"])
        if value["schema_version"] >= 4:
            roles = result["render_review"]["roles"]
            for role, cid in roles.items():
                print(f"{role.title()}: {cid or 'No supported choice'}")
    return result


def cancel_preview(manifest):
    value = load_session(manifest)
    if not value["jobs"] or value["test_status"] not in ("queued", "running", "stopping"):
        return {"status": value["test_status"]}
    path = Path(value["jobs"][-1]["directory"]) / "cancel.requested"
    path.touch(exist_ok=True)
    return {"status": "cancel_requested", "note": "Stop after the current frame; completed results are retained"}


def choose_candidate(manifest, candidate_id, hou_module=None, activate=True):
    hou = _hou(hou_module)
    value = load_session(manifest)
    if value["context"].get("render_binding_version") != 1:
        raise ValueError("Prepare a new Advisor session to capture the original render object and material")
    candidate = next((c for c in value["candidates"] if c["id"] == candidate_id), None)
    if candidate is None:
        raise ValueError("The candidate ID does not exist")
    if os.path.normcase(hou.hipFile.path()) != os.path.normcase(value["context"]["source_hip_path"]):
        raise ValueError("Open the HIP scene used to prepare this Advisor session before selecting")
    template, cache, port = _node_pair(hou, value["context"]["pfs_path"], value["context"]["cache_path"],
                                       value["schema_version"] >= 3)
    context = value["context"]
    material_request = context.get("preview_material", {}).get("request", "inherit")
    completed = [r for r in candidate.get("results", []) if r.get("status") == "complete"]
    latest = next((r for job in reversed(value.get("jobs", [])) for r in completed
                   if r.get("job_id") == job["id"] and r.get("material")), None)
    if latest:
        material_request = latest["material"]["request"]
    material = _material_spec(hou, context, material_request)
    if activate:
        _validate_render_route(hou, context, [c["output_cache_node_path"] for c in value["candidates"]
                                             if c.get("output_cache_node_path")])
        rop = hou.node(context["render_node_path"])
        if rop is None:
            raise ValueError("The prepared Karma ROP is missing")
    node = _surface_node(hou, value, candidate, template, cache, port)
    if node is None or node.userData("nb_flip_advisor_session") != value["session_id"]:
        raise ValueError("The prepared candidate node is missing; prepare a new Advisor session")
    builder = _api("create_pfs_variants")
    builder["_audit_variant"](template, node, candidate["label"], candidate["parameter_overrides"])
    expected_conversion = "poly" if candidate["output_mode"] == "polygon" else "vdb"
    if (node.inputs() != template.inputs() or node.parm("conversion").evalAsString() != expected_conversion
            or any(not math.isclose(node.parm(k).eval(), v, rel_tol=1e-7, abs_tol=1e-9)
                   for k, v in candidate["parameter_overrides"].items())):
        raise ValueError("Candidate settings or inputs changed; prepare a new Advisor session")
    cache_path = candidate.get("output_cache_node_path")
    previous = value.get("selection") or {}
    if not cache_path and previous.get("candidate_id") == candidate_id:
        cache_path = previous.get("cache_node_path")
    filecache = hou.node(cache_path) if cache_path else None
    if filecache is None and not cache_path:
        filecache = next((n for n in node.outputs() if n.type().name() == CACHE_TYPE and
                          n.userData("nb_flip_advisor_session") == value["session_id"] and
                          n.userData("nb_flip_advisor_candidate") == candidate_id), None)
    folder = Path(value["session_directory"]) / "final_cache" / candidate_id
    if filecache is None or filecache.userData("nb_flip_advisor_session") != value["session_id"]:
        folder.mkdir(parents=True, exist_ok=True)
        span = value["context"]["simulation_frame_range"]
        span = {k: span[k] if span.get(k) is not None else (1 if k == "step" else value["frames"][0]) for k in ("start", "end", "step")}
        filecache, _, _ = _api("create_experiment")["_create_filecache"](hou, node.parent(), node, candidate_id, str(folder), span)
        filecache.setUserData("nb_flip_advisor_session", value["session_id"])
        filecache.setUserData("nb_flip_advisor_candidate", candidate_id)
    else:
        expected_pattern = str(folder / (candidate_id + ".$F4.bgeo.sc")).replace("\\", "/")
        actual_pattern = filecache.parm("file").unexpandedString().replace("\\", "/")
        if (filecache.input(0) != node or actual_pattern != expected_pattern
                or filecache.userData("nb_flip_advisor_candidate") != candidate_id):
            raise ValueError("The candidate's output File Cache was edited; prepare a new session")
    if candidate["levelset_method"] is not None:
        hou.putenv("KARMA_LEVELSET_METHOD", str(candidate["levelset_method"]))
    if activate:
        filecache.setDisplayFlag(True)
        filecache.setRenderFlag(True)
        if context.get("render_proxy"):
            _activate_render_route(hou, context, filecache, rop)
        material = _apply_material(hou, context, material, value["session_id"])
    result = {"status": "selected", "candidate_id": candidate_id, "node_path": node.path(),
              "cache_node_path": filecache.path(), "levelset_method": candidate["levelset_method"],
              "cache_pattern": filecache.parm("file").unexpandedString(), "cache_written": False,
              "activated": bool(activate), "render_object_path": context["render_object_path"],
              "material": material}
    def save_selection(current):
        current["selection"] = result
        next(c for c in current["candidates"] if c["id"] == candidate_id).update(
            pfs_node_path=node.path(), output_cache_node_path=filecache.path())
    latest = update_session(value["manifest_path"], save_selection)
    _api("advisor_report")["write_report"](latest)
    print("Selected: " + candidate["label"] + "; output cache: " + filecache.path())
    if candidate["levelset_method"] is not None:
        print("VDB method {} set. Restart any existing Karma/IPR renderer before rendering.".format(candidate["levelset_method"]))
    return result
