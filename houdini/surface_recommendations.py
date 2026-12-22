"""Local case-based PFS advice. Only numerical simulation input reaches the ranker."""
import csv
import json
import math
import runpy
from pathlib import Path
from statistics import median


DATA = Path(__file__).resolve().parents[1] / "dataset"
CASES = ("S01", "S02", "S03", "S04")
PREFERENCES = ("balanced", "detail", "cost", "time", "storage")
PROFILE_FILE = "surface_reference_grids.json"


def read_surface_sample(hou, path, include_bounds=False):
    """Read one specified simulation cache; no node cooks, image decoding or directory search."""
    path = Path(path)
    if not (path.name.lower().endswith((".bgeo.sc", ".geo.sc", ".bgeo", ".geo", ".vdb", ".hjson"))
            or not path.suffix or path.suffix[1:].isdigit()):
        raise ValueError("Select a geometry File Cache as the simulation input.")
    if not path.is_file():
        raise ValueError("Simulation cache frame is missing: " + str(path))
    geo = hou.Geometry()
    geo.loadFromFile(str(path))
    surfaces = ([p for p in geo.globPrims("@name=surface") if p.type() == hou.primType.VDB and p.isSDF()]
                if geo.findPrimAttrib("name") is not None else [])
    sample = None
    if len(surfaces) == 1:
        sample = {"dimensions": list(surfaces[0].intrinsicValue("activevoxeldimensions")),
                  "active_voxels": int(surfaces[0].intrinsicValue("activevoxelcount"))}
    if include_bounds:
        bounds = surfaces[0].boundingBox() if sample else geo.boundingBox()
        return sample, list(bounds.center()) if bounds.isValid() else None
    return sample


def _features(dimensions, count):
    if len(dimensions) != 3 or min(dimensions) <= 0 or not 0 < count <= math.prod(dimensions):
        return None
    short, mid, long = sorted(dimensions)
    return [math.log2(v) for v in (long, short / long, mid / long, count / math.prod(dimensions))]


def _match(sample, profiles):
    current = _features(sample["dimensions"], sample["active_voxels"]) if sample else None
    distances = []
    if current:
        for case in CASES:
            vectors = [_features(dims, count) for _, dims, count in profiles[case]["samples"]]
            center = [median(axis) for axis in zip(*vectors)]
            distance = sum(abs(a-b) for a, b in zip(current, center)) / len(center)
            distances.append({"case": case, "distance": distance})
        distances.sort(key=lambda item: item["distance"])
        if distances[0]["distance"] <= 0.75 and distances[1]["distance"] - distances[0]["distance"] >= 0.12:
            return distances[0]["case"], distances
    return None, distances


def _csv(directory, filename):
    with (directory / filename).open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def _key(mode, scale, adaptivity=None, method=None):
    return (mode, float(scale), float(adaptivity) if mode == "polygon" else None,
            int(method) if mode == "vdb" and method is not None else None)


def _costs(directory):
    # Explicit file names. The V2 loader reads the three named S01/S02 timing files only.
    legacy = runpy.run_path(str(Path(__file__).with_name("advisor_rules.py")))["load_evidence"](directory)
    costs = {case: {} for case in CASES}
    for row in legacy:
        key = _key(row["output_mode"], row["voxel_scale"], row["polygon_adaptivity"], row["levelset_method"])
        costs[row["scene_id"]][key] = {"history": [dict(row, cache_mb_reported=None)],
                                      "seconds": row["reconstruction_seconds"] + row["render_seconds"]}
    name = "scene3_performance.csv"
    for row in _csv(directory, name):
        mode = "polygon" if row["representation"] == "Polygon" else "vdb"
        key = _key(mode, row["voxel_scale"], row["polygon_adaptivity"], row["levelset_method"] or None)
        proc, render = (int(row[k]) for k in ("pfs_processing_seconds_reported", "whole_render_job_seconds_reported"))
        costs["S03"][key] = {"seconds": proc + render, "history": [
            {"scene_id": "S03", "frame_range": [51, 80], "processing_seconds": proc, "render_seconds": render,
             "source_file": "dataset/" + name}]}
    for index, case in enumerate(CASES[:3], 1):
        name = f"scene{index}_cache_formats.csv"
        for row in _csv(directory, name):
            if row["file_format"] != ".bgeo.sc":
                continue
            mode = "polygon" if row["representation"] == "Polygon" else "vdb"
            base = _key(mode, row.get("voxel_scale", 0.75), row["polygon_adaptivity"])[:3]
            for key, values in costs[case].items():
                if key[:3] == base:
                    values["mb"] = float(row["cache_total_mb_reported"])
                    values["history"].append({"scene_id": case, "cache_mb_reported": values["mb"],
                        "frame_range": [int(row["frame_start"]), int(row["frame_end"])],
                        "source_file": "dataset/" + name + " (" + row["storage_id"] + ")"})
    name = "scene4_voxel_scale_20261124_performance.csv"
    for row in _csv(directory, name):
        mode = "polygon" if row["representation"] == "Polygon" else "vdb"
        key = _key(mode, row["voxel_scale"], row["polygon_adaptivity"], row["levelset_method"] or None)
        factor = {"GB": 1024, "MB": 1}[row["cache_total_unit_reported"]]
        mb = float(row["cache_total_value_reported"]) * factor
        costs["S04"][key] = {"seconds": int(row["processing_plus_render_seconds"]), "mb": mb, "history": [
            {"scene_id": "S04", "frame_range": [51, 60], "cache_mb_reported": mb,
             "processing_seconds": int(row["pfs_processing_seconds_reported"]),
             "render_seconds": int(row["render_seconds_reported"]), "ray_bias": float(row["ray_bias"]),
             "source_file": "dataset/" + name + " (" + row["variant_id"] + ")"}]}
    for case, rows in costs.items():
        if not rows or any(not all(math.isfinite(r[k]) and r[k] > 0 for k in ("mb", "seconds")) for r in rows.values()):
            raise ValueError("Incomplete historical costs for " + case)
    return costs


def _eligible(rows, required):
    return [key for key in rows if required in ("any", key[0])
            and (key[0] == "polygon" or key[3] is not None)]


def _ranked(rows, profile, priority, required):
    keys = _eligible(rows, required)
    if not keys:
        return []
    target = profile["detail_scale"]
    if priority == "detail":
        distance = min(abs(k[1] - target) for k in keys)
        keys = [k for k in keys if abs(k[1] - target) == distance]
        # The two VDB methods use the same geometry. S02 and S03 documented
        # smoother highlights for m1. Where both were timed, use m1 for detail.
        keys = [k for k in keys if not (k[0] == "vdb" and k[3] == 0 and
                _key("vdb", k[1], method=1) in keys)]
    elif priority == "balanced":
        limited = [k for k in keys if k[1] <= profile["balanced_scale_limit"]]
        keys = limited or keys

    fastest = min(rows[k]["seconds"] for k in keys)
    smallest = min(rows[k]["mb"] for k in keys)

    def score(key):
        time_ratio = rows[key]["seconds"] / fastest
        size_ratio = rows[key]["mb"] / smallest
        if priority == "storage":
            return size_ratio, time_ratio
        if priority in ("cost", "time"):
            return max(1.02, time_ratio), size_ratio, time_ratio
        relative_cost = (time_ratio + size_ratio) / 2
        if priority == "detail":
            # Both direct SDF and unadapted Polygon avoid adaptive face removal.
            # This says nothing about the quality of either rendered highlight.
            return key[2] or 0.0, relative_cost, time_ratio
        coarsening = max(0.0, key[1] / target - 1.0)
        return relative_cost + coarsening, relative_cost, time_ratio

    return sorted(keys, key=score)


def _pick(costs, profiles, match, weights, priority, output):
    rankings = {case: _ranked(costs[case], profiles[case], priority, output) for case in CASES}
    if match and rankings[match]:
        return rankings[match][0], [match]

    # An ambiguous input can still be closer to some cases than to others.
    # Each shot contributes once. No absolute times are pooled across shots.
    ranks = {}
    for case, keys in rankings.items():
        for position, key in enumerate(keys):
            ranks.setdefault(key, {})[case] = position / max(1, len(keys) - 1)
    if not ranks:
        raise ValueError("No measured historical settings satisfy the requested output.")
    coverage = min(2, max(len(values) for values in ranks.values()))
    supported = [key for key, values in ranks.items() if len(values) >= coverage]

    def vote(key):
        cases = ranks[key]
        votes = sum(weights[case] for case, rank in cases.items() if rank == 0)
        average_rank = sum(weights[c] * rank for c, rank in cases.items()) / sum(weights[c] for c in cases)
        return -votes, average_rank, -len(cases)

    winner = min(supported, key=vote)
    return winner, list(ranks[winner])


def _label(key):
    mode, scale, adt, method = key
    if mode == "polygon":
        return f"Polygon at scale {scale:g}, Adaptivity {adt:g}"
    return f"Surface VDB at scale {scale:g}, method {method}"


def _candidate_id(key):
    mode, scale, adt, method = key
    return (f"poly_{scale:g}_{adt:g}" if mode == "polygon" else f"vdb_{scale:g}_m{method}").replace(".", "p")


POLICIES = {
    "detail": "Use the detail scale supported by the historical shot and prefer less adaptive face removal. "
              "Timing and cache size break ties. Check visible detail in the preview.",
    "cost": "Prioritize historical processing plus render time. Within 2% of the fastest run, prefer the smaller cache.",
    "balanced": "Apply the case's visual scale limit. Average the ratios to its lowest eligible time and cache size, "
                "then add the fractional increase in voxel size above its detail scale. Lower scores rank first.",
    "storage": "Prioritize historical .bgeo.sc cache size, then processing plus render time.",
}


def build_advice(sample, particle_separation, preference=None, required_output="any", directory=DATA):
    """Return detail, cost and balanced choices from S01-S04. No preference is needed."""
    if (preference is not None and preference not in PREFERENCES) or required_output not in ("polygon", "vdb", "any"):
        raise ValueError("Choose detail, cost, balanced, time or storage, or omit preference. "
                         "Required output must be any, polygon or vdb.")
    if particle_separation is not None and (not math.isfinite(particle_separation) or particle_separation <= 0):
        raise ValueError("Particle Separation must be positive and finite.")
    directory = Path(directory)
    profiles = json.loads((directory / PROFILE_FILE).read_text(encoding="utf-8"))
    costs = _costs(directory)
    match, distances = _match(sample, profiles)
    # Features are expressed in log2 units. One unit of mean distance halves
    # the vote. Subtracting the nearest distance preserves relative weights.
    weights = {case: 1.0 for case in CASES}
    if distances:
        nearest = distances[0]["distance"]
        weights = {d["case"]: 2 ** (nearest - d["distance"]) for d in distances}
    candidates = {}
    tradeoffs = []
    for role in ("detail", "cost", "balanced"):
        priority = "storage" if role == "cost" and preference == "storage" else role
        key, cases = _pick(costs, profiles, match, weights, priority, required_output)
        mode, scale, adt, method = key
        cid = _candidate_id(key)
        reason = POLICIES[priority] + " Evidence: " + ", ".join(cases) + "."
        if match and match not in cases:
            reason += f" {match} lacks eligible timing data."
        tradeoff = {"role": role, "candidate_id": cid, "reason": reason}
        if role == "cost":
            leaders = {}
            for case in cases:
                eligible = _eligible(costs[case], required_output)
                fastest = min(eligible, key=lambda k: costs[case][k]["seconds"])
                smallest = min(eligible, key=lambda k: (costs[case][k]["mb"], costs[case][k]["seconds"]))
                if fastest != smallest:
                    leaders[case] = {"fastest": _label(fastest), "fastest_seconds": costs[case][fastest]["seconds"],
                                     "smallest": _label(smallest), "smallest_mb": costs[case][smallest]["mb"]}
            tradeoff["historical_split_cost_leaders"] = leaders
        tradeoffs.append(tradeoff)

        if cid not in candidates:
            parameters = {"voxelsize": scale}
            if mode == "polygon":
                parameters["adaptivity"] = adt
            candidates[cid] = {
                "id": cid, "label": _label(key), "output_mode": mode, "levelset_method": method,
                "parameter_overrides": parameters,
                "voxel_size": particle_separation * scale if particle_separation is not None else None,
                "roles": [], "supporting_cases": [], "historical_measurements": [], "reason": "",
            }
        candidate = candidates[cid]
        candidate["roles"].append(role)
        for case in cases:
            if case not in candidate["supporting_cases"]:
                candidate["supporting_cases"].append(case)
                candidate["historical_measurements"].extend(costs[case][key]["history"])
        candidate["reason"] = " ".join(f"{c}: " + profiles[c]["visual_note"] for c in candidate["supporting_cases"])

    if match:
        basis = f"The input grid is closest to {match} ({profiles[match]['label']}) in grid extent, aspect ratios and active fraction."
    elif distances:
        basis = "Several historical cases inform each role. Closer grids receive more weight, with preference for settings tested in multiple cases."
    else:
        basis = "No usable input grid. Each historical case receives equal weight, with preference for settings tested in multiple cases."
    focused_role = "cost" if preference in ("time", "storage") else preference
    preferred = next((c for c in candidates.values() if focused_role in c["roles"]), None)
    return {"schema_version": 3, "status": "ready", "preference": preference, "required_output": required_output,
            "recommendation_id": preferred["id"] if preferred else None, "recommendation": preferred,
            "tradeoffs": tradeoffs, "candidates": list(candidates.values()),
            "matched_case": match, "distances": distances, "simulation_grid": sample, "reference_cases": list(CASES),
            "evidence_basis": "similar_simulation_grid" if match else "cross_case_vote",
            "reference_profile_file": "dataset/" + PROFILE_FILE,
            "reference_sample_frames": {case: [s[0] for s in profiles[case]["samples"]] for case in CASES},
            "reasons": [basis,
                        "Historical costs apply to their original shots. S01-S03 timing and .bgeo.sc storage were measured separately.",
                        "Compare silhouettes, small droplets and highlights at the same preview frame."]}
