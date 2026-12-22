"""Apply local image checks to the outputs of one comparable preview job."""
import math
from pathlib import Path
import runpy


def _measured_cost(results):
    keys = ("geometry_seconds", "render_seconds", "cache_bytes")
    if any(not isinstance(r.get(k), (int, float)) or isinstance(r[k], bool)
           or not math.isfinite(r[k]) or r[k] < 0 for r in results for k in keys):
        return None
    return {"total_seconds": sum(r["geometry_seconds"] + r["render_seconds"] for r in results),
            "cache_bytes": sum(r["cache_bytes"] for r in results)}


def review_job(manifest, job, inspect=None):
    """Use only this job's camera/material/frame cohort. Preserve the historical advice."""
    settings = manifest["render_check_settings"]
    frames = list(job["frames"])
    review = {"status": "unavailable", "frames": frames, "focus_region": settings.get("focus_region"),
              "issues": [], "candidates": {}, "roles": dict.fromkeys(("detail", "cost", "balanced"))}
    images, costs, mask_notes = {}, {}, {}
    for candidate in manifest["candidates"]:
        cid = candidate["id"]
        if cid not in job["candidate_ids"]:
            continue
        paired = {r["frame"]: r for r in candidate["results"]
                  if r.get("job_id") == job["id"] and r.get("status") == "complete" and r.get("preview_path")}
        if not frames or not all(f in paired for f in frames):
            review["candidates"][cid] = {"status": "unavailable", "findings": [],
                                         "issues": ["One or more requested frames have no completed preview in this job."]}
            continue
        images[cid] = {}
        mask_notes[cid] = []
        for frame in frames:
            result = paired[frame]
            image = {"preview_path": result["preview_path"],
                     "use_alpha": result.get("liquid_only_alpha", False) or
                                  (settings.get("liquid_only_alpha", False) and not result.get("alpha_note"))}
            if result.get("exclude_region") is not None:
                image["exclude_region"] = result["exclude_region"]
            if result.get("alpha_note") and result["alpha_note"] not in mask_notes[cid]:
                mask_notes[cid].append(result["alpha_note"])
            images[cid][frame] = image
        costs[cid] = _measured_cost([paired[f] for f in frames])
    if not images:
        review["issues"].append("No candidate has the full requested frame set.")
        return review
    try:
        if inspect is None:
            inspect = runpy.run_path(str(Path(__file__).with_name("surface_image_checks.py")))["inspect_previews"]
        measured = inspect(images, focus_region=review["focus_region"])
    except Exception as exc:
        # Preview renders and their timing remain valid if image inspection is unavailable.
        review["issues"].append("Render checks could not complete: " + str(exc))
        for cid in images:
            review["candidates"][cid] = {"status": "unavailable", "findings": [], "issues": []}
        return review
    review["issues"].extend(measured.get("issues", []))
    review["candidates"].update(measured["candidates"])
    eligible = []
    for cid, record in review["candidates"].items():
        record["measured_cost"] = costs.get(cid)
        record.setdefault("issues", []).extend(mask_notes.get(cid, []))
        if record["status"] == "clear":
            eligible.append(cid)
    coverage = {r.get("measurement_status", "unavailable") for r in review["candidates"].values()}
    if coverage != {"unavailable"}:
        review["status"] = "complete" if coverage == {"complete"} else "partial"
    if len(images) < 2:
        review["issues"].append("Comparative recommendations require two candidates in the same job.")
        return review
    # These two artifact checks do not grade fine-detail retention. Keep the historical
    # detail/balanced preference only when there is usable, clear preview evidence for it.
    for role in manifest.get("advice", {}).get("tradeoffs", []):
        if role["role"] in ("detail", "balanced") and role["candidate_id"] in eligible:
            review["roles"][role["role"]] = role["candidate_id"]
    costed = [cid for cid in eligible if costs.get(cid) is not None]
    if costed:
        if manifest["advice"].get("preference") != "storage":
            fastest = min(costs[cid]["total_seconds"] for cid in costed)
            costed = [cid for cid in costed if costs[cid]["total_seconds"] <= fastest * 1.02]
        review["roles"]["cost"] = min(costed, key=lambda c: (costs[c]["cache_bytes"], costs[c]["total_seconds"], c))
    return review
