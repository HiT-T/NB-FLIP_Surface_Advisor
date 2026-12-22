"""Houdini entry points for shot-based advice, previews and adoption.

The original declared Scene 1 experiment remains accessible through recommend()
and apply_recommendation() for reproducing earlier work.
"""

import contextlib
import csv
import io
import math
from pathlib import Path
import runpy


ROOT = Path(__file__).resolve().parents[1]
PERFORMANCE_DATA = ROOT / "dataset/scene1_performance.csv"
PREFERENCES = {"detail": 0.75, "balanced": 1.0, "storage": 1.25}


def _load_evidence():
    with PERFORMANCE_DATA.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    expected = {(mode, scale) for mode in ("polygon", "vdb") for scale in PREFERENCES.values()}
    found = set()
    for row in rows:
        row["voxel_scale"] = float(row["voxel_scale"])
        row["particle_separation"] = float(row["particle_separation"])
        for name in ("reconstruction_seconds", "cache_mb_reported", "render_seconds"):
            row[name] = float(row[name])
            if not math.isfinite(row[name]) or row[name] <= 0:
                raise ValueError("Invalid performance value: " + name)
        key = (row["output_mode"], row["voxel_scale"])
        if key in found or key not in expected:
            raise ValueError("Unexpected or duplicate performance configuration")
        found.add(key)
        if (row["scene_id"] != "S01" or row["experiment"] != "experiment_3"
                or row["frame_start"] != "30" or row["frame_end"] != "40"
                or row["particle_separation"] != 0.04):
            raise ValueError("Performance evidence is outside the implemented rule scope")
        if row["output_mode"] == "polygon":
            row["polygon_adaptivity"] = float(row["polygon_adaptivity"])
            if row["polygon_adaptivity"] != 0.005:
                raise ValueError("Polygon Adaptivity differs from the tested setting")
        else:
            if row["polygon_adaptivity"]:
                raise ValueError("Direct VDB must not use Adaptivity as an optimization")
            row["polygon_adaptivity"] = None
    if found != expected:
        raise ValueError("The six Scene 1 performance records are required")
    return rows


def recommend(scene_id=None, conditions_match=False, preference="balanced"):
    """Return a candidate only for explicitly declared Scene 1 conditions.

    conditions_match is the caller's statement about the simulation and render
    setup, NOT a result inferred from a node name or automatically checked.
    Preferences select tested candidates; they are not quality thresholds.
    """
    if preference not in PREFERENCES:
        raise ValueError("preference must be detail, balanced, or storage")
    if not isinstance(conditions_match, bool):
        raise ValueError("conditions_match must be True or False")
    advice = {
        "status": "unverified", "scene_id": scene_id, "preference": preference,
        "conditions_match_declared": conditions_match, "recommendation": None,
        "scope": {
            "scene_id": "S01", "scene_description": "Character-induced splashing",
            "render_setup": "The Karma, material, lighting and camera setup used in Scene 1 experiment 3",
            "measured_frame_range": [30, 40], "particle_separation": 0.04,
            "scene_recognition": "not_implemented; caller-declared scope",
        },
        "evidence_file": str(PERFORMANCE_DATA), "evidence": [],
        "limitations": [
            "This V1 rule uses Scene 1 evidence; it does not recognize scenes or generalize automatically.",
            "Candidates are not guaranteed to be visually lossless or optimal; no quality acceptance threshold is defined.",
            "SSIM/MAE compare Polygon and VDB at the same resolution, not quality across resolutions.",
            "Geometry Mean/P95 are not used as a common-reference fidelity threshold; reference choice and one-way sampling limit the measurements.",
            "Adaptivity 0.005 is a tested setting, independent of Voxel Scale; it is not a direct-VDB optimization parameter.",
        ],
    }
    if scene_id != "S01" or not conditions_match:
        advice["reason"] = "The V1 rule requires scene_id='S01' and matching experiment conditions."
        return advice
    try:
        rows = _load_evidence()
    except (OSError, ValueError, KeyError) as exc:
        advice["reason"] = "Experiment evidence is unavailable: {}".format(exc)
        return advice
    indexed = {(row["output_mode"], row["voxel_scale"]): row for row in rows}
    for scale in PREFERENCES.values():
        polygon, vdb = indexed[("polygon", scale)], indexed[("vdb", scale)]
        if (polygon["render_seconds"] >= vdb["render_seconds"]
                or polygon["cache_mb_reported"] >= vdb["cache_mb_reported"]):
            advice["reason"] = "The data no longer support the current Polygon cost rule; review the conclusion."
            return advice
    scale = PREFERENCES[preference]
    polygon, vdb = indexed[("polygon", scale)], indexed[("vdb", scale)]
    advice.update({
        "status": "candidate", "evidence": rows,
        "recommendation": {
            "output_mode": "polygon",
            "parameter_overrides": {"voxelsize": scale, "adaptivity": 0.005},
        },
        "measured_candidate": dict(polygon),
        "comparison_at_same_scale": {
            "render_time_reduction_fraction": 1 - polygon["render_seconds"] / vdb["render_seconds"],
            "cache_reduction_fraction": 1 - polygon["cache_mb_reported"] / vdb["cache_mb_reported"],
        },
        "reason": "Polygon used less render time and cache storage than direct VDB at all three tested Scene 1 resolutions.",
        "candidate_note": {
            "detail": "Use the finest tested resolution as the detail-oriented candidate; complete detail retention or physical accuracy is not guaranteed.",
            "balanced": "1.00 is a manually chosen compromise, not an algorithmically proven optimum.",
            "storage": "1.25 uses less cache storage; local appearance changes were visible against the VDB 0.75 reference video.",
        }[preference],
        "visual_evidence_report": str(ROOT / "docs/SCENE1_EXPERIMENT_RECORD.md"),
    })
    return advice


def print_advice(advice):
    """Print a short summary instead of the full result dictionary."""
    if advice["status"] != "candidate":
        print("No recommendation: " + advice["reason"])
        return
    settings = advice["recommendation"]["parameter_overrides"]
    cost = advice["measured_candidate"]
    print("Candidate: Polygon, Voxel Scale={}, Adaptivity={}".format(
        settings["voxelsize"], settings["adaptivity"]))
    print("Scene 1 frames 30-40, historical measurements: geometry {:g}s, cache {:g} MB, rendering {:g}s.".format(
        cost["reconstruction_seconds"], cost["cache_mb_reported"], cost["render_seconds"]))
    print(advice["candidate_note"])
    print("Scope: caller-declared matching Scene 1 conditions; no automatic scene recognition or guarantee of lossless appearance.")


def apply_recommendation(scene_id=None, conditions_match=False, preference="balanced", hou_module=None):
    """Recompute the advice and create one new PFS from the selected originals.

    No file-cache nodes, manifests, cache data or HIP files are written. Unknown
    scope returns no nodes. Invalid Houdini selection raises ValueError before
    any mutation; the existing builder handles copy audits and rollback.
    """
    advice = recommend(scene_id, conditions_match, preference)
    result = {"status": "not_applied", "advice": advice, "nodes": [], "creation_log": ""}
    if advice["status"] != "candidate":
        print_advice(advice)
        return result
    if hou_module is None:
        try:
            import hou as hou_module
        except ImportError:
            raise RuntimeError("Run node configuration in the Houdini 21 Python Shell.") from None
    selected = hou_module.selectedNodes()
    templates = [n for n in selected if n.type().name() == "particlefluidsurface::3.0"]
    caches = [n for n in selected if n.type().name() == "filecache::2.0"]
    if len(selected) != 2 or len(templates) != 1 or len(caches) != 1:
        raise ValueError("Select exactly the original PFS template and its directly connected File Cache.")
    template, cache = templates[0], caches[0]
    connections = template.inputConnections()
    if (template.parent() != cache.parent() or len(connections) != 1
            or connections[0].inputNode() != cache):
        raise ValueError("The selected File Cache must be the PFS template's only connected input.")
    separation = template.parm("particlesep")
    if separation is None or not math.isclose(separation.eval(), 0.04, rel_tol=0, abs_tol=1e-9):
        raise ValueError("The template's Particle Separation must be 0.04 for this V1 evidence scope.")
    builder = runpy.run_path(str(Path(__file__).with_name("create_pfs_variants.py")))
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        nodes = builder["create_pfs_variants"](
            "polygon", hou_module,
            parameter_overrides=advice["recommendation"]["parameter_overrides"],
        )
    result["creation_log"] = log.getvalue()
    if not nodes:
        print(result["creation_log"].rstrip())
        return result
    result.update(status="created", nodes=nodes, applied_parameters={
        name: nodes[0].parm(name).eval() for name in ("voxelsize", "adaptivity", "particlesep")
    })
    print_advice(advice)
    print("Created: {}; copy audit passed; no cache data was written.".format(nodes[0].path()))
    # Preserve the builder's context-sensitive expression warnings. The ordinary
    # copied-expression inventory stays in creation_log to keep the shell brief.
    in_warning = False
    for line in result["creation_log"].splitlines():
        if "WARNING:" in line:
            in_warning = True
        if in_warning:
            print(line)
            if "Expressions were copied as-is" in line:
                in_warning = False
    return result


def _session_api():
    return runpy.run_path(str(Path(__file__).with_name("advisor_session.py")))


def recommend_surface(*args, **kwargs):
    """Return detail, cost and balanced choices for the current input shot."""
    return _session_api()["recommend_surface"](*args, **kwargs)


def prepare_surface_comparison(*args, **kwargs):
    """Save a recommendation and prepare an optional preview in a disposable scene."""
    return _session_api()["prepare_surface_comparison"](*args, **kwargs)


def prepare_polygon_comparison(*args, **kwargs):
    """Plan Polygon trials. Run previews to measure the three shot-specific choices."""
    return _session_api()["prepare_polygon_comparison"](*args, **kwargs)


def prepare_advisor(*args, **kwargs):
    """Prepare shot-based choices, or explicitly replay a declared-case session."""
    return _session_api()["prepare_advisor"](*args, **kwargs)


def run_preview(*args, **kwargs):
    """Explicitly test prepared candidates in independent Houdini processes."""
    return _session_api()["run_preview"](*args, **kwargs)


def advisor_status(*args, **kwargs):
    return _session_api()["advisor_status"](*args, **kwargs)


def choose_candidate(*args, **kwargs):
    """Select a prepared candidate and configure its independent final cache."""
    return _session_api()["choose_candidate"](*args, **kwargs)


def cancel_preview(*args, **kwargs):
    return _session_api()["cancel_preview"](*args, **kwargs)


if __name__ == "__main__":
    print("In the Houdini Python Shell, call prepare_polygon_comparison(), then run_preview(session).")
