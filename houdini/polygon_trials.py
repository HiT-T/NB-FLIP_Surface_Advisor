"""Propose bounded Polygon trials. Historical evidence never decides current-shot acceptance."""
import csv
import json
import math
import random
import runpy
import secrets
from pathlib import Path
from statistics import mean, median


_history = runpy.run_path(str(Path(__file__).with_name("surface_recommendations.py")))
DATA = _history["DATA"]
CASES = ("S01", "S02", "S03", "S04", "S05")


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError(label + " must be a finite number.")
    return float(value)


def _bounds(pair, label, minimum, maximum=None):
    if not isinstance(pair, (tuple, list)) or len(pair) != 2:
        raise ValueError(label + " requires a minimum and a maximum.")
    low, high = [_number(value, label) for value in pair]
    if low > high or low < minimum or (maximum is not None and high > maximum):
        raise ValueError("Invalid " + label + " bounds.")
    return low, high


def _rows(directory, filename):
    with (directory / filename).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _measurements(directory, cases):
    """Keep a case's independent render batches separate when normalizing cost."""
    by_case = {case: {} for case in cases}

    def add_batch(case, batch):
        fastest = min(row["total_seconds"] for _, row in batch)
        smallest = min(row["cache_mb"] for _, row in batch)
        for config, row in batch:
            row["time_ratio"] = row["total_seconds"] / fastest
            row["cache_ratio"] = row["cache_mb"] / smallest
            by_case[case].setdefault(config, []).append(row)

    for case, rows in _history["_costs"](directory).items():
        if case not in cases:
            continue
        batch = []
        for (mode, scale, adt, _), costs in rows.items():
            if mode != "polygon":
                continue
            # The S01 report reserves 1.25 for shots accepting more local change.
            accepted = None if case == "S01" and scale == 1.25 else True
            batch.append(((scale, adt), {
                "accepted": accepted, "tier": None, "render_seconds": costs["history"][0]["render_seconds"],
                "total_seconds": costs["seconds"],
                "cache_mb": costs["mb"], "sources": [r["source_file"] for r in costs["history"]],
                "frame_range": costs["history"][0]["frame_range"],
                "visual_source": "docs/SCENE" + str(int(case[1:])) + "_EXPERIMENT_RECORD.md",
            }))
        add_batch(case, batch)

    if "S04" in cases:
        filename = "scene4_vs075_bias_corrected_20261121_performance.csv"
        rows = [r for r in _rows(directory, filename) if r["representation"] == "Polygon"]
        add_batch("S04", [((0.75, float(r["polygon_adaptivity"])), {
            "accepted": True, "tier": None, "render_seconds": float(r["whole_render_job_seconds_reported"]),
            "total_seconds": float(r["processing_plus_render_seconds_reported"]),
            "cache_mb": 1024 * float(r["cache_total_gb_reported"]), "sources": ["dataset/" + filename],
            "frame_range": [31, 60],
            "visual_source": "docs/SCENE4_EXPERIMENT_RECORD.md",
        }) for r in rows])
    if "S05" in cases:
        review = json.loads((directory / "scene5_blind_review_results.json").read_text(encoding="utf-8"))
        grades = {r["variant_id"]: r for r in review["assessments"]}
        batch = []
        for r in _rows(directory, "scene5_performance.csv"):
            grade = grades.get(r["variant_id"])
            if r["representation"] != "Polygon" or (grade is None and r["variant_id"] != "Q"):
                continue
            # Q used the original input and mask but did not receive a blind grade.
            # R1/R2/S change the mask, conversion route or simulation, respectively.
            batch.append(((float(r["voxel_scale"]), float(r["polygon_adaptivity"])), {
                "accepted": grade["final_acceptable"] if grade else None,
                "tier": grade["final_visual_tier"] if grade else None,
                "render_seconds": float(r["render_seconds_reported"]),
                "total_seconds": float(r["processing_plus_render_seconds"]),
                "cache_mb": float(r["cache_total_value_reported"]) * {"MB": 1, "GB": 1024}[r["cache_total_unit_reported"]],
                "frame_range": [int(r["frame_start"]), int(r["frame_end"])],
                "variant": r["variant_id"], "sources": ["dataset/scene5_performance.csv"],
                "visual_source": ("dataset/scene5_blind_review_results.json (corrected post-reveal judgement)"
                                  if grade else "Known-identity Q follow-up; lower-left sheet clipped by the container mask."),
            }))
        add_batch("S05", batch)
    return by_case


def _weights(directory, cases, sample, pixels):
    profiles = json.loads((directory / "surface_reference_grids.json").read_text(encoding="utf-8"))
    supplement = json.loads((directory / "polygon_shot_profiles.json").read_text(encoding="utf-8"))
    features = None
    if sample and sample.get("dimensions") and sample.get("active_voxels"):
        features = _history["_features"](sample["dimensions"], sample["active_voxels"])
    weights, distances = {}, []
    for case in cases:
        profile = {**profiles.get(case, {}), **supplement.get(case, {})}
        grid_distance = screen_distance = None
        if features and profile.get("samples"):
            vectors = [_history["_features"](dims, count) for _, dims, count in profile["samples"]]
            grid_distance = mean(abs(value - median(axis)) for value, axis in zip(features, zip(*vectors)))
        if pixels and profile.get("pixels_per_voxel"):
            screen_distance = abs(math.log2(pixels / profile["pixels_per_voxel"]))
        # Distances are measured in octaves. Known projected scale has twice the
        # weight of grid similarity; missing context contributes no invented term.
        terms = ([grid_distance] if grid_distance is not None else [])
        if screen_distance is not None:
            terms.extend([screen_distance] * 2)
        distance = mean(terms) if terms else None
        weights[case] = 2 ** -distance if distance is not None else 1.0
        distances.append(dict(case=case, distance=distance, grid_distance=grid_distance,
                              projected_scale_distance=screen_distance))
    return weights, distances


def _rank(measurements, weights):
    records = {}
    for case, configs in measurements.items():
        for key, rows in configs.items():
            # Two S04 timing batches still count as one shot's visual evidence.
            row = rows[0]
            entry = {"scene_id": case, "accepted": row["accepted"], "tier": row["tier"],
                     "time_ratio": median(r["time_ratio"] for r in rows),
                     "cache_ratio": median(r["cache_ratio"] for r in rows),
                     "batches": rows}
            records.setdefault(key, []).append(entry)

    scores = {}
    for key, entries in records.items():
        yes = sum(weights[e["scene_id"]] for e in entries if e["accepted"] is True)
        no = sum(weights[e["scene_id"]] for e in entries if e["accepted"] is False)
        confidence = (1 + yes) / (2 + yes + no)
        weight = sum(weights[e["scene_id"]] for e in entries)
        cost = sum(weights[e["scene_id"]] * (math.log2(e["time_ratio"]) +
                   math.log2(e["cache_ratio"])) / 2 for e in entries) / weight
        scores[key] = {"support": confidence, "cost": cost, "entries": entries,
                       "start": confidence - 0.08 * cost}
    return scores


def _tradeoff_score(key, scores, weights):
    """Reward within-case evidence of a higher grade or storage saved within grade."""
    best = 0.0
    for item in scores[key]["entries"]:
        if item["accepted"] is not True:
            continue
        other = [e for k, s in scores.items() if k != key for e in s["entries"]
                 if e["scene_id"] == item["scene_id"] and e["accepted"] is True]
        if not other:
            continue
        # A tier counts only if the same reviewer actually ranked both settings.
        def equal_or_better(row):
            return item["tier"] is None or (row["tier"] is not None and row["tier"] <= item["tier"])

        if any(equal_or_better(e) and e["time_ratio"] <= item["time_ratio"]
               and e["cache_ratio"] <= item["cache_ratio"]
               and (e["time_ratio"] < item["time_ratio"] or e["cache_ratio"] < item["cache_ratio"])
               for e in other):
            continue
        gain = 0.0
        for peer in other:
            if item["tier"] is not None and peer["tier"] is not None and item["tier"] < peer["tier"]:
                overhead = max(1., item["time_ratio"]/peer["time_ratio"], item["cache_ratio"]/peer["cache_ratio"])
                gain = max(gain, 1.5 / overhead)
            elif equal_or_better(peer) and item["time_ratio"] <= 1.05 * peer["time_ratio"]:
                gain = max(gain, 1 - item["cache_ratio"]/peer["cache_ratio"])
        best = max(best, gain * weights[item["scene_id"]])
    return best


def _trial(key, source, reason, separation, pixels, history=()):
    scale, adt = key
    tokens = [repr(v).removesuffix(".0").replace(".", "p").replace("-", "n").replace("+", "") for v in key]
    measurement_rows = [
        {"scene_id": e["scene_id"], "source_file": ", ".join(b["sources"]),
         "render_seconds": b["render_seconds"], "cache_mb_reported": b["cache_mb"],
         "geometry_seconds": b["total_seconds"] - b["render_seconds"], "total_seconds": b["total_seconds"],
         "voxel_scale": scale, "polygon_adaptivity": adt, "frame_range": b["frame_range"],
         "visual_source": b["visual_source"], "accepted": b["accepted"],
         "visual_tier_rank": b["tier"], "time_ratio": b["time_ratio"], "cache_ratio": b["cache_ratio"]}
        for e in history for b in e["batches"]
    ]
    return {"id": "poly_" + "_".join(tokens),
            "label": f"Polygon at scale {scale:g}, Adaptivity {adt:g}",
            "output_mode": "polygon", "levelset_method": None, "roles": [],
            "parameter_overrides": {"voxelsize": scale, "adaptivity": adt},
            "voxel_size": separation * scale if separation is not None else None,
            "projected_voxel_pixels": pixels * scale if pixels is not None else None,
            "supporting_cases": [e["scene_id"] for e in history],
            "historical_measurements": measurement_rows, "reason": reason, "trial_source": source}


def _config(trial):
    p = trial["parameter_overrides"]
    return p["voxelsize"], p["adaptivity"]


def _within(key, bounds):
    return all(lo <= value <= hi for value, (lo, hi) in zip(key, bounds))


def _mixed(lo, hi, fraction):
    return min(hi, max(lo, float(f"{lo * (1-fraction) + hi * fraction:.8g}")))


def _explore(bounds, used, known, rng):
    # Stratify each axis, shuffle their pairing, then choose an untested point
    # far from the current shortlist in normalized parameter space.
    samples = 24
    strata = list(range(samples))
    rng.shuffle(strata)
    proposals = [(_mixed(*bounds[0], (i + rng.random()) / samples),
                  _mixed(*bounds[1], (j + rng.random()) / samples))
                 for i, j in enumerate(strata)]
    def separation(key):
        return min((sum(((a-b)/(hi-lo))**2 for a,b,(lo,hi) in zip(key, p, bounds) if hi>lo)
                    for p in used), default=1)
    eligible = [k for k in proposals if k not in used and k not in known]
    return max(eligible, key=separation) if eligible else None


def plan_trials(sample=None, particle_separation=None, pixels_per_voxel=None, trial_budget=8,
                scale_range=(0.25, 2.0), adaptivity_range=(0.0, 0.1), requested_configs=(), seed=None,
                directory=DATA, exclude_cases=(), reserve_confirmation=False):
    """Plan one fine anchor and two slots each for starts, trade-offs and exploration."""
    if isinstance(trial_budget, bool) or not isinstance(trial_budget, int) or trial_budget < 1:
        raise ValueError("Trial budget must be a positive integer.")
    if seed is None:
        seed = secrets.randbits(52)
    elif isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("Seed must be an integer.")
    for value, label in ((particle_separation, "Particle Separation"), (pixels_per_voxel, "Projected voxel size")):
        if value is not None and _number(value, label) <= 0:
            raise ValueError(label + " must be positive.")
    bounds = (_bounds(scale_range, "Voxel Scale", 0), _bounds(adaptivity_range, "Adaptivity", 0, 1))
    if bounds[0][0] <= 0:
        raise ValueError("Voxel Scale must be positive.")
    if set(exclude_cases) - set(CASES):
        raise ValueError("Unknown historical scene in exclude_cases.")
    cases = [case for case in CASES if case not in exclude_cases]
    weights, distances = _weights(Path(directory), cases, sample, pixels_per_voxel)
    scores = _rank(_measurements(Path(directory), cases), weights) if cases else {}
    candidates = {}

    def add(key, source, reason):
        if key not in candidates:
            history = scores.get(key, {}).get("entries", [])
            candidates[key] = _trial(key, source, reason, particle_separation, pixels_per_voxel, history)

    fine = bounds[0][0], bounds[1][0]
    add(fine, "fine_reference", "Fixed fine reference at the lower bounds of the permitted range.")
    for config in requested_configs or ():
        if isinstance(config, dict):
            config = [config.get("voxel_scale", config.get("voxelsize")), config.get("adaptivity")]
        if not isinstance(config, (tuple, list)) or len(config) != 2:
            raise ValueError("Each requested configuration needs Voxel Scale and Adaptivity.")
        key = tuple(_number(v, "Requested parameter") for v in config)
        if not _within(key, bounds):
            raise ValueError("Requested configuration lies outside the permitted bounds.")
        add(key, "requested", "Requested explicitly for this shot.")
    if len(candidates) > trial_budget:
        raise ValueError("The requested configurations and the mandatory fine reference exceed the trial budget.")
    reserve = (2 if reserve_confirmation else 1) if trial_budget >= 4 else 0
    slots = max(len(candidates), min(7, trial_budget - reserve))
    eligible = [k for k in scores if _within(k, bounds)]
    ranked = sorted(eligible, key=lambda k: (-scores[k]["start"], k))
    tradeoffs = {key: _tradeoff_score(key, scores, weights) for key in eligible}
    rare = sorted((k for k in eligible if tradeoffs[k] > 0),
                  key=lambda k: (-tradeoffs[k], -scores[k]["start"], k))
    exploration_bounds = ((max(.25, bounds[0][0]), min(1., bounds[0][1])),
                          (max(0., bounds[1][0]), min(.1, bounds[1][1])))
    can_explore = all(lo <= hi for lo, hi in exploration_bounds)
    rng = random.Random(seed)

    # Take one of each source per round. Custom requests and smaller budgets
    # can shorten a round; a missing trade-off never earns another random slot.
    for _ in range(2):
        if len(candidates) >= slots:
            break
        start = next((k for k in ranked if k not in candidates), None)
        if start is not None:
            add(start, "historical_start", "Recorded visual acceptance and relative total time and storage in comparable shots.")
        tradeoff = next((k for k in rare if k not in candidates), None)
        if tradeoff is not None and len(candidates) < slots:
            add(tradeoff, "historical_tradeoff", "A measured within-shot visual or storage tradeoff worth checking here.")
        if can_explore and len(candidates) < slots:
            novel = _explore(exploration_bounds, candidates, scores, rng)
            if novel is not None:
                add(novel, "exploration", "Seeded exploration within the permitted fine-scale range.")

    policy = {"trial_budget": trial_budget, "initial_count": len(candidates), "seed": seed,
              "scale_range": list(bounds[0]), "adaptivity_range": list(bounds[1]),
              "exploration_bounds": [list(pair) for pair in exploration_bounds] if can_explore else None,
              "particle_separation": particle_separation, "pixels_per_voxel": pixels_per_voxel,
              "fine_reference": candidates[fine]["id"], "coarse_reference": None,
              "reference_kind": "fixed_fine",
              "reference_note": "The fine reference passes the visual check after a valid render."}
    return {"schema_version": 5, "status": "ready", "required_output": "polygon", "preference": None,
            "recommendation": None, "recommendation_id": None, "tradeoffs": [],
            "candidates": list(candidates.values()), "trial_policy": policy, "matched_case": None,
            "reference_cases": cases, "case_weights": weights, "distances": distances, "simulation_grid": sample,
            "evidence_basis": "within_case_polygon_evidence",
            "reasons": ["Polygon preview trials drawn from comparable shot evidence and the permitted parameter range.",
                        "The cost prior uses within-batch total time and disk ratios. S05 uses corrected post-reveal grades."]}


def next_trial(plan, candidates, assessments):
    """Spend one remaining slot on a single-axis question raised by completed previews."""
    policy = plan["trial_policy"]
    if len(candidates) >= policy["trial_budget"]:
        return None
    if plan.get("schema_version", 4) >= 5 and any(c.get("trial_source") == "adaptive" for c in candidates):
        return None
    bounds = policy["scale_range"], policy["adaptivity_range"]
    used = {_config(c) for c in candidates}
    passed, failed = [], []
    grades, unresolved = set(), False
    for c in candidates:
        result = assessments.get(c["id"], {})
        status = result.get("status") if isinstance(result, dict) else result
        if status == "pass":
            passed.append(_config(c))
            if isinstance(result, dict):
                grades.add(result.get("visual_tier"))
                unresolved |= bool(result.get("issues"))
        elif status == "fail":
            failed.append(_config(c))
    if (len(passed) == len(candidates) and len(passed) >= 3 and len(grades) <= 1 and not unresolved
            and (bounds[0][1], bounds[1][1]) in passed):
        # Even the coarsest permitted corner is acceptable. A scale/decimation
        # boundary search has no evidence of a failure to investigate.
        return None
    proposals = []
    for good in passed:
        for bad in failed:
            different = [i for i in range(2) if good[i] != bad[i]]
            if len(different) == 1:
                i = different[0]
                lo, hi = sorted((good[i], bad[i]))
                if any(p[1-i] == good[1-i] and lo < p[i] < hi for p in passed + failed):
                    continue
                key = list(good)
                key[i] = _mixed(lo, hi, .5)
                width = abs(good[i] - bad[i]) / (bounds[i][1] - bounds[i][0])
                proposals.append((width, tuple(key), "Bisect a pass/fail interval with the other parameter fixed."))
    proposals.sort(reverse=True)
    if passed and failed:
        # In a first, space-filling batch the two parameters often differ at
        # once. Isolate the scale of the nearest failed configuration at a
        # passing Adaptivity; if already tested, try the reciprocal control.
        for good in passed:
            paired = sorted(failed, key=lambda bad: sum(abs(x-y)/(hi-lo) for x,y,(lo,hi)
                            in zip(good, bad, bounds) if hi>lo))
            for bad in paired:
                if good[0] != bad[0] and good[1] != bad[1]:
                    for key in ((bad[0], good[1]), (good[0], bad[1])):
                        proposals.append((0, key, "Isolate one changed parameter between a passing and failing preview."))
    # If the other settings varied together, move a single parameter from a
    # measured starting point. Use the preview results rather than another random draw.
    if passed:
        for key in sorted(passed, reverse=True):
            for i in (0, 1):
                limit = bounds[i][1]
                if key[i] < limit:
                    shifted = list(key)
                    shifted[i] = _mixed(key[i], limit, .5)
                    proposals.append((0, tuple(shifted), "Test a coarser or more adaptive neighbor of a passing configuration."))
    elif failed:
        for key in sorted(failed):
            for i in (0, 1):
                if key[i] > bounds[i][0]:
                    shifted = list(key)
                    shifted[i] = _mixed(bounds[i][0], key[i], .5)
                    proposals.append((0, tuple(shifted), "Test a finer neighbor of a failed configuration, changing one parameter."))
    for _, key, reason in proposals:
        if key not in used and _within(key, bounds):
            return _trial(key, "adaptive", reason, policy["particle_separation"], policy["pixels_per_voxel"])
    return None
