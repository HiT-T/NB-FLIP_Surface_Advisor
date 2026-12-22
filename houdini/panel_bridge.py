"""Qt-independent adapter for the native Polygon Advisor panel."""
from functools import lru_cache
from pathlib import Path
import runpy


@lru_cache(maxsize=2)
def _module(name):
    return runpy.run_path(str(Path(__file__).with_name(name + ".py")))


def _load(path):
    manifest = _module("advisor_session")["load_session"](path)
    if manifest["schema_version"] != 5:
        raise ValueError("This panel requires a Polygon Advisor V5 session.")
    return manifest


def prepare(**options):
    manifest = _module("advisor_session")["prepare_polygon_comparison"](**options)
    return manifest["manifest_path"]


def start(path):
    return _module("advisor_session")["run_preview"](_load(path)["manifest_path"], background=True)


def cancel(path):
    return _module("advisor_session")["cancel_preview"](_load(path)["manifest_path"])


_ACTIVE = ("queued", "running", "stopping")


def snapshot(path):
    """Read the same visible trials and decisions as the production comparison page."""
    manifest = _load(path)
    job = (manifest["jobs"] or [{}])[-1]
    engine = _module("advisor_session")
    # Workers already publish their report. Invoke recovery only after a controller exits.
    if (manifest["test_status"] in _ACTIVE and job.get("controller_pid")
            and not engine["_pid_running"](job["controller_pid"])):
        engine["advisor_status"](manifest["manifest_path"])
        manifest = _load(path)
        job = manifest["jobs"][-1]

    directory = Path(manifest["session_directory"])
    report_path = directory / "comparison.html"
    page = _module("advisor_report")["_payload"](manifest, report_path)
    review = page["render_review"] or {}
    job_id = job.get("id")
    check_by_id = review.get("candidates", {})
    roles = {role: review.get("roles", {}).get(role) for role in ("cost", "detail", "balanced")}
    frames = job.get("frames") or manifest["frames"]
    active = manifest["test_status"] in _ACTIVE
    cancel_pending = active and job.get("directory") and (Path(job["directory"]) / "cancel.requested").is_file()
    status = "stopping" if cancel_pending else manifest["test_status"]
    raw = {item["id"]: item for item in manifest["candidates"]}
    rows = []
    for candidate in page["candidates"]:
        cid = candidate["id"]
        params = raw[cid]["parameter_overrides"]
        check = check_by_id.get(cid, {})
        costs = check.get("cost") or {}
        complete = {r["frame"]: r for r in raw[cid]["results"]
                    if job_id and r.get("job_id") == job_id and r.get("status") == "complete"}
        primary = [complete[frame] for frame in frames if frame in complete]
        preview = next((r["preview_path"] for r in primary if r.get("preview_path")), None)
        state = check.get("status") or candidate["status"]
        cache_mb = costs.get("cache_mb")
        rows.append({
            "id": cid, "scale": params["voxelsize"], "adaptivity": params["adaptivity"],
            "source": candidate.get("trial_source"), "state": state, "tier": check.get("visual_tier"),
            "reason": check.get("exclusion_reason") or check.get("decision_reason") or "",
            "roles": [role for role, chosen in roles.items() if chosen == cid],
            "total_seconds": costs.get("total_seconds"),
            "cache_bytes": round(cache_mb * 1_000_000) if cache_mb is not None else None,
            "projected": bool(costs.get("projected")),
            "preview_path": str(directory / preview) if preview else None,
            "completed": len(primary), "expected": len(frames),
            "can_apply": (not active and state in ("pass", "uncertain") and len(primary) == len(frames)),
        })

    errors = [job["error"]] if job.get("error") else []
    for cid in job.get("candidate_ids", []):
        for result in raw[cid]["results"]:
            if result.get("job_id") == job_id and result.get("error"):
                errors.append(result["error"])
    shot = manifest["context"]
    return {
        "status": status, "active": active, "manifest_path": manifest["manifest_path"],
        "report_path": str(report_path), "log_path": job.get("log_path"),
        "frames": list(frames), "target_frame_count": manifest.get("cost_policy", {}).get("target_frame_count"),
        "render_object_path": shot.get("render_object_path"), "render_node": shot.get("render_node_path"),
        "camera_path": shot.get("render_settings", {}).get("camera"),
        "cache_path": shot.get("cache_path"), "pfs_path": shot.get("pfs_path"),
        "roles": roles, "candidates": rows, "errors": list(dict.fromkeys(errors)),
        "selected_id": page["selected_id"],
    }


def apply(path, candidate_id, activate=True):
    """Check the latest job, then let the engine audit and apply the candidate to the live HIP."""
    view = snapshot(path)
    if not any(row["id"] == candidate_id and row["can_apply"] for row in view["candidates"]):
        raise ValueError("Select a reviewed candidate with completed previews from this session.")
    return _module("advisor_session")["choose_candidate"](view["manifest_path"], candidate_id, activate=activate)
