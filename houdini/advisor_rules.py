"""Small, evidence-based candidate rules; this module never imports Houdini.

The scene ID selects a declared historical case, not a recognized fluid category.
Historical measurements are kept separate from measurements of the current input.
"""

import copy
import csv
import json
import math
from numbers import Real
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT / "dataset"
PREFERENCES = ("detail", "balanced", "storage")
OUTPUT_REQUIREMENTS = ("any", "polygon", "vdb")


class EvidenceError(ValueError):
    """The stored performance records are incomplete or contradictory."""


def _number(value, name, minimum=0.0, inclusive=False):
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError("{} must be a finite number".format(name))
    try:
        value = float(value)
    except (OverflowError, ValueError):
        raise ValueError("{} must be a finite number".format(name)) from None
    if not math.isfinite(value) or (value < minimum if inclusive else value <= minimum):
        raise ValueError("{} is out of range".format(name))
    return value


def _choice(value, choices, name):
    if not isinstance(value, str) or value not in choices:
        raise ValueError("{} must be {}".format(name, ", ".join(choices)))
    return value


def _measurement(scene_id, mode, scale, separation, adaptivity, method,
                 performance, start, end, source_file):
    try:
        values = {name: _number(float(performance[name]), name)
                  for name in ("reconstruction_seconds", "cache_mb_reported", "render_seconds")}
        scale = _number(float(scale), "voxel_scale")
        separation = _number(float(separation), "particle_separation")
        if mode not in ("polygon", "vdb"):
            raise ValueError("Unsupported output mode")
        if mode == "polygon":
            adaptivity = _number(float(adaptivity), "polygon_adaptivity", inclusive=True)
            if adaptivity > 1:
                raise ValueError("Adaptivity must be at most 1")
            if method is not None:
                raise ValueError("Polygon has no level-set rendering method")
        elif adaptivity is not None or method not in (None, 0, 1):
            raise ValueError("Invalid direct VDB settings")
        start, end = int(start), int(end)
        if end < start:
            raise ValueError("Invalid measurement frame interval")
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise EvidenceError("Invalid {} performance evidence: {}".format(scene_id, exc)) from exc
    row = {
        "scene_id": scene_id, "output_mode": mode, "voxel_scale": scale,
        "particle_separation": separation, "polygon_adaptivity": adaptivity,
        "levelset_method": method, "frame_range": [start, end],
        "frame_count": end - start + 1, "source_file": source_file,
        "measurement_kind": "historical", "renderer_engine": "xpu", **values,
    }
    for name in ("geometry_frame", "primitive_count", "point_count", "active_voxels"):
        value = performance.get(name)
        if value is not None and value != "":
            try:
                row[name] = int(value)
            except (TypeError, ValueError, OverflowError) as exc:
                raise EvidenceError("Invalid geometry count in {}".format(source_file)) from exc
    return row


def load_evidence(dataset_dir=None):
    """Read the two stored cases without estimating any current-frame cost.

    S01's original VDB method was not separately logged. Its method is therefore
    None and its render time is not attached to a method-0 or method-1 candidate.
    """
    directory = Path(dataset_dir) if dataset_dir is not None else DATASET_DIR
    records = []
    try:
        with (directory / "scene1_performance.csv").open(encoding="utf-8-sig", newline="") as handle:
            source = list(csv.DictReader(handle))
        expected = {(mode, scale) for mode in ("polygon", "vdb") for scale in (0.75, 1.0, 1.25)}
        found = set()
        for item in source:
            mode = item["output_mode"]
            scale = float(item["voxel_scale"])
            key = (mode, scale)
            if (item["scene_id"] != "S01" or item["experiment"] != "experiment_3"
                    or key not in expected or key in found
                    or float(item["particle_separation"]) != 0.04
                    or item["frame_start"] != "30" or item["frame_end"] != "40"):
                raise EvidenceError("S01 evidence must contain its six experiment-3 records")
            found.add(key)
            adaptivity = item["polygon_adaptivity"]
            if mode == "polygon" and float(adaptivity) != 0.005:
                raise EvidenceError("S01 Polygon settings differ from the tested profile")
            if mode == "vdb" and adaptivity:
                raise EvidenceError("Adaptivity is not a direct VDB optimization")
            records.append(_measurement("S01", mode, scale, 0.04,
                                        adaptivity if mode == "polygon" else None, None,
                                        item, 30, 40, "dataset/scene1_performance.csv"))
        if found != expected:
            raise EvidenceError("S01 performance records are incomplete")

        file075 = "scene2_vs075_render_methods.json"
        with (directory / file075).open(encoding="utf-8") as handle:
            case075 = json.load(handle)
        if (case075["scene_id"] != "S02" or case075["voxel_scale"] != 0.75
                or case075["particle_separation"] != 0.015
                or case075["frame_start"] != 91 or case075["frame_end"] != 120):
            raise EvidenceError("S02 Scale 0.75 evidence has inconsistent conditions")
        expected_inputs = {"polygon_adt0005": ("polygon", 0.005, None),
                           "polygon_adt0": ("polygon", 0.0, None),
                           "vdb_m0": ("vdb", None, 0), "vdb_m1": ("vdb", None, 1)}
        found = set()
        for item in case075["results"]:
            key = item["input"]
            if key not in expected_inputs or key in found:
                raise EvidenceError("S02 Scale 0.75 evidence has duplicate or unexpected outputs")
            found.add(key)
            mode, adaptivity, method = expected_inputs[key]
            if item["polygon_adaptivity"] != adaptivity or item["levelset_method"] != method:
                raise EvidenceError("S02 output settings conflict with the recorded variant")
            records.append(_measurement("S02", mode, 0.75, 0.015, adaptivity, method,
                                        item, 91, 120, "dataset/" + file075))
        if found != set(expected_inputs):
            raise EvidenceError("S02 Scale 0.75 evidence is incomplete")

        file100 = "scene2_vs100_results.json"
        with (directory / file100).open(encoding="utf-8") as handle:
            case100 = json.load(handle)
        config = case100["configuration"]
        if (case100["scene_id"] != "S02" or config["voxel_scale"] != 1.0
                or config["particle_separation"] != 0.015 or config["polygon_adaptivity"] != 0.005
                or config["vdb_levelset_method"] != 0
                or config["frame_start"] != 91 or config["frame_end"] != 120):
            raise EvidenceError("S02 Scale 1.00 evidence has inconsistent conditions")
        for mode in ("polygon", "vdb"):
            records.append(_measurement("S02", mode, 1.0, 0.015,
                                        0.005 if mode == "polygon" else None,
                                        0 if mode == "vdb" else None,
                                        case100["performance"][mode], 91, 120,
                                        "dataset/" + file100))
    except EvidenceError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise EvidenceError("Could not read Advisor performance evidence: {}".format(exc)) from exc
    return records


def _normalized_context(context):
    if not isinstance(context, dict):
        raise ValueError("context must be a dictionary")
    result = copy.deepcopy(context)
    for key in ("particle_separation", "template_voxel_scale"):
        result[key] = _number(context.get(key), key)
    result["template_adaptivity"] = _number(context.get("template_adaptivity"),
                                            "template_adaptivity", inclusive=True)
    if result["template_adaptivity"] > 1:
        raise ValueError("template_adaptivity must be at most 1")
    result["renderer_engine"] = _choice(context.get("renderer_engine"), ("xpu", "cpu"), "renderer_engine")
    if not math.isfinite(result["particle_separation"] * result["template_voxel_scale"]):
        raise ValueError("The resulting voxel size is not finite")
    try:
        json.dumps(result, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("context must contain finite JSON-serializable values") from exc
    return result


def build_advice(context, preference="balanced", required_output="any", scene_id=None,
                 include_method0=False):
    """Suggest a few explicit candidates before any optional rendering test.

    Current template parameters anchor new scenes. A declared stored case uses
    its tested parameter profile only when its particle separation and renderer
    match. This is not semantic scene recognition or a runtime predictor.
    """
    preference = _choice(preference, PREFERENCES, "preference")
    required_output = _choice(required_output, OUTPUT_REQUIREMENTS, "required_output")
    if scene_id is not None and (not isinstance(scene_id, str) or not scene_id.strip()):
        raise ValueError("scene_id must be a nonempty string or None")
    if not isinstance(include_method0, bool):
        raise ValueError("include_method0 must be True or False")
    context = _normalized_context(context)
    try:
        evidence = load_evidence()
        evidence_error = None
    except EvidenceError as exc:
        evidence = []
        evidence_error = str(exc)

    separation = context["particle_separation"]
    scene_rows = [r for r in evidence if r["scene_id"] == scene_id]
    matching = (bool(scene_rows) and context["renderer_engine"] == "xpu"
                and all(math.isclose(r["particle_separation"], separation, rel_tol=0, abs_tol=1e-9)
                        for r in scene_rows))
    if matching:
        profile_scales = sorted({r["voxel_scale"] for r in scene_rows if r["output_mode"] == "polygon"})
        choices = {"detail": profile_scales[0],
                   "balanced": 1.0 if scene_id == "S01" else profile_scales[0],
                   "storage": profile_scales[-1]}
        adaptivity = 0.005  # Independently tested parameter, not a function of scale.
    else:
        base = context["template_voxel_scale"]
        coarser = base * (4.0 / 3.0)
        if not math.isfinite(coarser) or not math.isfinite(separation * coarser):
            raise ValueError("The coarser candidate voxel size is not finite")
        choices = {"detail": base, "balanced": base, "storage": coarser}
        profile_scales = [base, coarser]
        adaptivity = context["template_adaptivity"]

    candidates, role_ids = [], {}
    for role in PREFERENCES:
        scale = choices[role]
        existing = next((c for c in candidates if c["parameter_overrides"]["voxelsize"] == scale), None)
        if existing is not None:
            role_ids[role] = existing["id"]
            existing["roles"].append(role)
            continue
        cid = "polygon_" + role
        labels = {"detail": "Polygon: finer resolution" if matching else "Polygon: template resolution",
                  "balanced": "Polygon: intermediate resolution", "storage": "Polygon: coarser resolution"}
        reason = ("Use Polygon parameters measured for this case." if matching else
                  "Start from the current PFS template and inherit its other settings.")
        if role == "storage":
            reason = "Use a larger voxel size as a lower geometry and cache cost candidate; keep Adaptivity independent."
        candidates.append({"id": cid, "label": labels[role], "output_mode": "polygon",
                           "parameter_overrides": {"voxelsize": scale, "adaptivity": adaptivity},
                           "levelset_method": None, "reason": reason, "roles": [role]})
        role_ids[role] = cid

    preferred_id = role_ids[preference]
    if required_output == "vdb":
        candidates = []
        for scale in profile_scales:
            cid = "vdb_surface" if scale == choices[preference] else "vdb_scale_" + format(scale, ".8g").replace(".", "_")
            candidates.append({"id": cid, "label": "Surface VDB: method 1", "output_mode": "vdb",
                               "parameter_overrides": {"voxelsize": scale}, "levelset_method": 1,
                               "reason": "Keep the implicit surface to meet the required VDB output.", "roles": []})
        preferred_id = "vdb_surface"
    elif required_output == "any":
        candidates.append({"id": "vdb_surface", "label": "Surface VDB: method 1", "output_mode": "vdb",
                           "parameter_overrides": {"voxelsize": profile_scales[0]}, "levelset_method": 1,
                           "reason": "Render the SDF directly at the baseline resolution as an alternative representation.", "roles": []})

    if include_method0 and required_output != "polygon":
        reference = next(c for c in candidates if c["id"] == "vdb_surface")
        variant = copy.deepcopy(reference)
        variant.update(id="vdb_surface_m0", label="Surface VDB: method 0", levelset_method=0,
                       reason="Use default SDF gradient interpolation to compare appearance and timing with method 1.")
        candidates.append(variant)
    while len(candidates) > 4:
        removable = [c for c in candidates if c["id"] not in (preferred_id, "vdb_surface", "vdb_surface_m0")]
        # Retain a wide range: remove a middle scale first when possible.
        victim = removable[len(removable) // 2]
        candidates.remove(victim)

    for candidate in candidates:
        scale = candidate["parameter_overrides"]["voxelsize"]
        candidate["voxel_size"] = separation * scale
        candidate["historical_measurements"] = []
        if matching:
            for row in scene_rows:
                if row["output_mode"] != candidate["output_mode"] or row["voxel_scale"] != scale:
                    continue
                if candidate["output_mode"] == "polygon":
                    match = row["polygon_adaptivity"] == candidate["parameter_overrides"]["adaptivity"]
                else:
                    match = row["levelset_method"] == candidate["levelset_method"]
                if match:
                    candidate["historical_measurements"].append(copy.deepcopy(row))

    preferred = next(c for c in candidates if c["id"] == preferred_id)
    reasons = ["The {} preference selects the highlighted candidate.".format(preference)]
    if required_output == "vdb":
        reasons.append("The required output is VDB, so the preferred candidate retains the SDF.")
    elif matching:
        reasons.append("Historical Polygon and VDB costs for this case favor Polygon as the starting candidate.")
    elif evidence and context["renderer_engine"] == "xpu":
        reasons.append("Polygon had lower costs in both stored Karma XPU cases; start with the current template parameters.")
    else:
        reasons.append("Use the current template parameters as the starting point and offer a direct VDB alternative.")
    result = {
        "schema_version": 2, "status": "ready", "context": context,
        "scene_id": scene_id, "preference": preference, "required_output": required_output,
        "recommendation_id": preferred_id, "recommendation": copy.deepcopy(preferred),
        "candidates": candidates, "reasons": reasons, "evidence": evidence,
        "evidence_basis": "declared_case_profile" if matching else "template_start",
        "declared_scene_matches_context": bool(matching),
        "measurement_note": "Historical measurements describe the original cases; current-input costs are recorded separately during preview tests.",
    }
    if evidence_error is not None:
        result["evidence_error"] = evidence_error
    json.dumps(result, allow_nan=False)
    return result
