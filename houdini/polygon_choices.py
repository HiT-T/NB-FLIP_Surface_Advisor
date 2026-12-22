"""Select Polygon configurations from comparable, current-shot preview measurements."""

import math


_UNSET = object()


def _nonnegative(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


def validate_policy(target_frame_count=None, max_total_seconds=None, max_cache_mb=None,
                    time_tie_seconds=0.0, balanced_time_extra=_UNSET, balanced_cache_extra=0.15,
                    *, max_render_seconds=None, balanced_render_extra=_UNSET):
    """Time limits, ties and allowances use processing plus rendering over the target frames.

    Older callers may supply the two render-named keywords as aliases. Returned policies
    use total-time names so a saved decision states what the comparison actually used.
    """
    if target_frame_count is not None and (type(target_frame_count) is not int or target_frame_count < 1):
        raise ValueError("Target frame count must be a positive integer.")
    if max_render_seconds is not None:
        if max_total_seconds is not None and max_total_seconds != max_render_seconds:
            raise ValueError("Conflicting values for max_total_seconds and max_render_seconds.")
        max_total_seconds = max_render_seconds
    if balanced_render_extra is not _UNSET:
        if balanced_time_extra is not _UNSET and balanced_time_extra != balanced_render_extra:
            raise ValueError("Conflicting values for balanced_time_extra and balanced_render_extra.")
        balanced_time_extra = balanced_render_extra
    if balanced_time_extra is _UNSET:
        balanced_time_extra = 0.15
    policy = dict(target_frame_count=target_frame_count, max_total_seconds=max_total_seconds,
                  max_cache_mb=max_cache_mb, time_tie_seconds=time_tie_seconds,
                  balanced_time_extra=balanced_time_extra, balanced_cache_extra=balanced_cache_extra)
    for key in ("max_total_seconds", "max_cache_mb", "time_tie_seconds",
                "balanced_time_extra", "balanced_cache_extra"):
        if key.startswith("max_") and policy[key] is None:
            continue
        if not _nonnegative(policy[key]):
            raise ValueError("{} must be a finite, non-negative number.".format(key))
    return policy


def _cost(candidate, job, target):
    frames = job.get("frames") or []
    if not frames or len(set(frames)) != len(frames) or not job.get("id"):
        return None
    results = [row for row in candidate.get("results", [])
               if row.get("job_id") == job["id"] and row.get("frame") in frames]
    if (len(results) != len(frames) or {r["frame"] for r in results} != set(frames)
            or any(row.get("status") != "complete" for row in results)):
        return None
    if any(not _nonnegative(row.get(key)) for row in results
           for key in ("geometry_seconds", "render_seconds", "cache_bytes")):
        return None
    geometry = sum(row["geometry_seconds"] for row in results)
    render = sum(row["render_seconds"] for row in results)
    total = geometry + render
    disk = sum(row["cache_bytes"] for row in results) / 1_000_000
    factor = (target or len(frames)) / len(frames)
    # The worker extracts device warnings separately for each rendering process.
    # A missing warning alone cannot identify which GPU or CPU participated.
    fallbacks = {any("optix" in str(note).lower() and "fail" in str(note).lower()
                     for note in row.get("device_notes") or []) for row in results}
    return dict(sample_frames=len(frames), measured_geometry_seconds=geometry,
                measured_render_seconds=render, measured_total_seconds=total, measured_cache_mb=disk,
                geometry_seconds=geometry * factor, render_seconds=render * factor,
                total_seconds=total * factor, cache_mb=disk * factor,
                target_frames=target or len(frames), projected=factor != 1.0,
                device_warning=("mixed" if len(fallbacks) > 1 else "optix_failed" if True in fallbacks else None))


def _cheapest(ids, checks, tolerance):
    fastest = min(checks[key]["cost"]["total_seconds"] for key in ids)
    tied = [key for key in ids if checks[key]["cost"]["total_seconds"] <= fastest + tolerance]
    return min(tied, key=lambda key: (checks[key]["cost"]["cache_mb"],
                                      checks[key]["cost"]["total_seconds"], key))


def _highest_tier(ids, checks, tolerance):
    if len(ids) == 1:
        return ids[0]
    if any(type(checks[key].get("visual_tier")) is not int for key in ids):
        return None
    highest = max(checks[key]["visual_tier"] for key in ids)
    return _cheapest([key for key in ids if checks[key]["visual_tier"] == highest], checks, tolerance)


def choose_roles(manifest, job, review):
    """Return the image review with shot-level eligibility, role decisions and accounting.

    Image status and tier are supplied by the independent diagnostic stage. Historical
    costs, untested candidates and results from other jobs never enter this comparison.
    """
    policy = validate_policy(**(manifest.get("cost_policy") or {}))
    checks = {key: dict(row) for key, row in review.get("candidates", {}).items()}
    roles = dict(cost=None, detail=None, balanced=None)
    reasons = {role: "No visual pass has complete comparable costs within the limits." for role in roles}
    eligible = []
    requested = set(job.get("candidate_ids") or [])
    for candidate in manifest["candidates"]:
        key = candidate["id"]
        if key not in checks or key not in requested:
            continue
        row = checks[key]
        row["cost"] = _cost(candidate, job, policy["target_frame_count"])
        cost = row["cost"]
        if candidate.get("output_mode") != "polygon":
            reason = "Outside Polygon search."
        elif row.get("status") != "pass":
            reason = "Requires a passing image review."
        elif cost is None:
            reason = "Missing comparable measurements for these preview frames."
        elif policy["max_total_seconds"] is not None and cost["total_seconds"] > policy["max_total_seconds"]:
            reason = "Processing plus rendering exceeds the selected total time limit."
        elif policy["max_cache_mb"] is not None and cost["cache_mb"] > policy["max_cache_mb"]:
            reason = "Cache exceeds the selected storage limit."
        else:
            reason = None
            eligible.append(key)
        row["exclusion_reason"] = reason
    issues = list(review.get("issues") or [])
    measured = [row["cost"] for row in checks.values() if row.get("cost")]
    mixed_devices = any(c["device_warning"] is None for c in measured) and any(
        c["device_warning"] == "optix_failed" for c in measured)
    if any(c["device_warning"] for c in measured):
        issues.append("OptiX initialization failed in at least one measured preview. "
                      "Timings apply to the available devices in that render.")
    if mixed_devices:
        issues.append("The trial set contains different device-warning states. "
                      "Cost comparisons exclude trials that reported OptiX failure.")
    for key in eligible[:]:
        warning = checks[key]["cost"]["device_warning"]
        if warning == "mixed" or (mixed_devices and warning == "optix_failed"):
            checks[key]["exclusion_reason"] = "Different device conditions; repeat this timing with matching devices."
            eligible.remove(key)
    result = dict(review, candidates=checks, roles=roles, role_reasons=reasons, eligible=eligible,
                  cost_policy=policy, issues=list(dict.fromkeys(issues)))
    if not eligible:
        return result
    tolerance = policy["time_tie_seconds"]
    cost_id = _cheapest(eligible, checks, tolerance)
    roles["cost"] = cost_id
    reasons["cost"] = ("Smallest cache among eligible trials within {:g} s of the shortest total time (processing + rendering)."
                       .format(tolerance))
    detail = _highest_tier(eligible, checks, tolerance)
    roles["detail"] = detail
    reasons["detail"] = ("Highest supported visual tier within the hard limits. A tie uses the Cost rule."
                         if detail else "Eligible candidates need more visual evidence to distinguish their tiers.")
    if len(eligible) == 1:
        reasons["detail"] = "Only eligible configuration in this preview."
    base = checks[cost_id]["cost"]
    time_cap = base["total_seconds"] * (1 + policy["balanced_time_extra"])
    cache_cap = base["cache_mb"] * (1 + policy["balanced_cache_extra"])
    # Allow equality at the floating-point boundary of percentage limits.
    within = [key for key in eligible
              if checks[key]["cost"]["total_seconds"] <= math.nextafter(time_cap, math.inf)
              and checks[key]["cost"]["cache_mb"] <= math.nextafter(cache_cap, math.inf)]
    balanced = _highest_tier(within, checks, tolerance)
    if balanced and checks[balanced].get("visual_tier") == checks[cost_id].get("visual_tier"):
        balanced = cost_id
    roles["balanced"] = balanced
    if balanced == cost_id:
        reasons["balanced"] = "Shares Cost. No higher supported visual tier fits both extra allowances."
    elif balanced:
        reasons["balanced"] = "Higher supported visual tier within both extra allowances above Cost."
    else:
        reasons["balanced"] = "Visual tiers within the extra allowances need further review."
    result["balanced_limits"] = dict(total_seconds=time_cap, cache_mb=cache_cap)
    return result
