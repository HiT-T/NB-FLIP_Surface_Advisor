"""Create PFS variants, independent File Cache nodes, and an experiment manifest.

Run in Houdini 21 with exactly one working PFS template and its upstream NB-FLIP
File Cache SOP selected. This creates nodes and a unique experiment directory but
NEVER presses File Cache's execute button or writes cache data.
"""

from __future__ import print_function

import datetime
import hashlib
import json
import os
import re
import sys


PFS_TYPE_NAME = "particlefluidsurface::3.0"
FILECACHE_TYPE_NAME = "filecache::2.0"
OUTPUT_MODE = "both"  # "polygon", "vdb", or "both"
FRAME_START = 35
FRAME_END = 35
FRAME_STEP = 1
# Set an absolute custom path here, or use the NB_FLIP_EXPERIMENT_ROOT
# environment variable. If neither is set, use <HIP directory>/NB-FLIP_experiments.
OUTPUT_ROOT = None


_VARIANTS = {
    "polygon": (("polygon", "poly", "Polygon"),),
    "vdb": (("vdb", "vdb", "Surface VDB"),),
    "both": (("polygon", "poly", "Polygon"), ("vdb", "vdb", "Surface VDB")),
}


def _safe_call(obj, method_name, default=None):
    try:
        return getattr(obj, method_name)()
    except Exception:
        return default


def _node_type_name(node):
    return _safe_call(node.type(), "name", "")


def _unique_node_name(parent, base_name):
    candidate = base_name
    suffix = 2
    while parent.node(candidate) is not None:
        candidate = "{}_{}".format(base_name, suffix)
        suffix += 1
    return candidate


def _json_value(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    try:
        return [_json_value(item) for item in value]
    except Exception:
        return repr(value)


def _parm_record(parm):
    template = _safe_call(parm, "parmTemplate")
    record = {
        "name": _safe_call(parm, "name", "<unknown>"),
        "label": _safe_call(template, "label", "") if template else "",
        "parameter_type": repr(_safe_call(template, "type", "<unknown>")) if template else "<unknown>",
        "value": None,
        "evaluated_string": None,
        "unexpanded_string": None,
        "expression": None,
        "referenced_parameter": None,
        "keyframes": [],
    }
    try:
        record["value"] = _json_value(parm.eval())
    except Exception as exc:
        record["value_error"] = str(exc)
    try:
        record["evaluated_string"] = parm.evalAsString()
    except Exception:
        pass
    try:
        record["unexpanded_string"] = parm.unexpandedString()
    except Exception:
        pass
    try:
        record["expression"] = parm.expression()
    except Exception:
        pass
    if _safe_call(parm, "isReferenced", False):
        referenced_parm = _safe_call(parm, "getReferencedParm")
        record["referenced_parameter"] = _safe_call(referenced_parm, "path", None)
    try:
        keyframes = parm.keyframes()
    except Exception:
        keyframes = ()
    for keyframe in keyframes:
        key = {}
        for method, key_name in (("frame", "frame"), ("value", "value"), ("expression", "expression")):
            try:
                key[key_name] = _json_value(getattr(keyframe, method)())
            except Exception:
                key[key_name] = None
        record["keyframes"].append(key)
    return record


def _node_configuration(node):
    parameters = [_parm_record(parm) for parm in node.parms()]
    expressions = [
        {"parameter": parm["name"], "expression": parm["expression"],
         "unexpanded_string": parm["unexpanded_string"],
         "referenced_parameter": parm["referenced_parameter"]}
        for parm in parameters
        if parm["expression"] or parm["unexpanded_string"] or parm["referenced_parameter"]
    ]
    dependencies = []
    for connection in node.inputConnections():
        source = _safe_call(connection, "inputNode")
        destination = _safe_call(connection, "outputNode")
        dependencies.append({
            "source_node": _safe_call(source, "path", None),
            "source_output_index": _safe_call(connection, "outputIndex", None),
            "destination_node": _safe_call(destination, "path", None),
            "destination_input_index": _safe_call(connection, "inputIndex", None),
        })

    # Capture absolute Houdini node paths embedded in expressions as explicit
    # external dependencies; keep full expression text regardless of parsing.
    path_pattern = re.compile(r"/(?:obj|stage|mat|shop|ch|out|img)(?:/[A-Za-z0-9_:.~%-]+)+")
    channel_pattern = re.compile(
        r"\b(?:ch|chs|chi|chf|chv|chramp|chp)\s*\(\s*['\"]([^'\"]+)['\"]"
    )
    expression_dependencies = []
    for item in expressions:
        if item.get("referenced_parameter"):
            reference_path = item["referenced_parameter"]
            expression_dependencies.append({
                "parameter": item["parameter"],
                "reference": reference_path,
                "node_path": reference_path.rsplit("/", 1)[0],
                "resolution": "direct_parameter_reference",
            })
        expression_text = "{} {}".format(
            item.get("expression") or "", item.get("unexpanded_string") or ""
        )
        references = set(channel_pattern.findall(expression_text))
        references.update(path_pattern.findall(expression_text))
        for reference in sorted(references):
            dependency = {"parameter": item["parameter"], "reference": reference}
            if reference.startswith("/"):
                node_path = reference.rsplit("/", 1)[0]
                dependency["node_path"] = node_path
                dependency["resolution"] = "absolute_path_candidate"
            else:
                # Channel references generally end in a parameter component.
                relative_node_path = reference.rsplit("/", 1)[0] if "/" in reference else "."
                try:
                    dependency_node = node.node(relative_node_path)
                except Exception:
                    dependency_node = None
                dependency["node_path"] = _safe_call(dependency_node, "path", None)
                dependency["resolution"] = (
                    "resolved" if dependency_node is not None else "relative_reference_unresolved"
                )
            expression_dependencies.append(dependency)
    return {
        "node_path": node.path(),
        "node_type": _node_type_name(node),
        "parameters": parameters,
        "expressions": expressions,
        "connections": dependencies,
        "expression_dependencies": expression_dependencies,
    }


def _safe_id(text):
    value = re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_.-")
    return value or "scene"


def _simulation_frame_range(cache_node):
    frame_values = {}
    for parm_name in ("trange", "f1", "f2", "f3"):
        parm = cache_node.parm(parm_name)
        if parm is not None:
            try:
                frame_values[parm_name] = _json_value(parm.eval())
            except Exception as exc:
                frame_values[parm_name] = {"error": str(exc)}
    return frame_values or None


def _experiment_root(hou_module, requested_root):
    root = requested_root or OUTPUT_ROOT or os.environ.get("NB_FLIP_EXPERIMENT_ROOT")
    if not root:
        hip_path = hou_module.hipFile.path()
        if not hip_path:
            raise RuntimeError(
                "The Houdini project has not been saved. Set OUTPUT_ROOT explicitly "
                "or save the project before creating an experiment."
            )
        root = os.path.join(os.path.dirname(os.path.abspath(hip_path)), "NB-FLIP_experiments")
    root = os.path.abspath(os.path.expandvars(os.path.expanduser(root)))
    if os.path.exists(root) and not os.path.isdir(root):
        raise RuntimeError("Experiment output root exists but is not a directory: {}".format(root))
    if not os.path.exists(root):
        os.makedirs(root)
    return root


def _new_experiment_directory(root, scene_id):
    scene_dir = os.path.join(root, scene_id)
    scene_created = False
    if not os.path.exists(scene_dir):
        os.mkdir(scene_dir)
        scene_created = True
    if not os.path.isdir(scene_dir):
        raise RuntimeError("Scene path exists but is not a directory: {}".format(scene_dir))

    experiment_id = datetime.datetime.utcnow().strftime("exp_%Y%m%dT%H%M%S_%fZ")
    experiment_dir = os.path.join(scene_dir, experiment_id)
    # Exclusive mkdir means a collision fails safely; never reuses an experiment.
    try:
        os.mkdir(experiment_dir)
    except Exception:
        if scene_created and os.path.isdir(scene_dir) and not os.listdir(scene_dir):
            os.rmdir(scene_dir)
        raise
    return scene_dir, experiment_dir, experiment_id, scene_created


def _set_required_parm(node, parm_name, value):
    """Set a constant on a new File Cache without following references."""
    parm = node.parm(parm_name)
    if parm is None:
        raise RuntimeError("{} has no required parameter {!r}".format(node.path(), parm_name))
    # File Cache frame parameters default to animated $FSTART/$FEND channels.
    # Setting a value alone can leave those expressions active.
    parm.deleteAllKeyframes()
    parm.set(value, follow_parm_reference=False)
    return parm


def _create_filecache(hou_module, parent, pfs_node, variant_id, cache_dir, frame_range):
    node_name = _unique_node_name(parent, "filecache_{}_auto".format(variant_id))
    node = parent.createNode(FILECACHE_TYPE_NAME, node_name)
    try:
        node.setInput(0, pfs_node)

        # Explicitly set all behavior that must not be inherited from the source
        # simulation cache. `execute` is intentionally never pressed or set.
        _set_required_parm(node, "filemethod", "explicit")
        pattern = os.path.join(cache_dir, "{}.$F4.bgeo.sc".format(variant_id)).replace("\\", "/")
        _set_required_parm(node, "file", pattern)
        _set_required_parm(node, "trange", "normal")
        _set_required_parm(node, "f1", frame_range["start"])
        _set_required_parm(node, "f2", frame_range["end"])
        _set_required_parm(node, "f3", frame_range["step"])
        _set_required_parm(node, "loadfromdisk", 0)

        for parm_name, range_key in (("f1", "start"), ("f2", "end"), ("f3", "step")):
            parm = node.parm(parm_name)
            actual_value = parm.eval()
            if actual_value != frame_range[range_key] or parm.keyframes():
                raise RuntimeError(
                    "{} {} must be constant {}; got {}".format(
                        node.path(), parm_name, frame_range[range_key], actual_value
                    )
                )

        if node.input(0) != pfs_node:
            raise RuntimeError("new File Cache input[0] is not connected to {}".format(pfs_node.path()))

        output_parm = node.parm("sopoutput")
        if output_parm is None:
            raise RuntimeError("new File Cache has no confirmed 'sopoutput' parameter")
        output_path = output_parm.evalAsString()
        normalized_output = os.path.normcase(os.path.normpath(output_path.replace("/", os.sep)))
        normalized_cache_dir = os.path.normcase(os.path.normpath(cache_dir))
        try:
            inside_cache_dir = os.path.commonpath((normalized_cache_dir, normalized_output)) == normalized_cache_dir
        except Exception:
            inside_cache_dir = normalized_output.startswith(normalized_cache_dir + os.sep)
        if not inside_cache_dir:
            raise RuntimeError(
                "evaluated sopoutput is outside this variant directory: {} (expected under {})".format(
                    output_path, cache_dir
                )
            )
        if "$F" not in pattern:
            raise RuntimeError("cache pattern must contain a frame token to prevent frame overwrites")

        # Do not invoke the confirmed File Cache execute button. This phase
        # only creates nodes and configures their output paths.
        return node, output_path, pattern
    except Exception:
        node.destroy()
        raise


def _atomic_json_create(file_path, payload):
    # Exclusive mode refuses replacement if this run ever collides on a manifest.
    created = False
    try:
        with open(file_path, "x", encoding="utf-8") as handle:
            created = True
            json.dump(payload, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")
    except Exception:
        if created and os.path.exists(file_path):
            os.remove(file_path)
        raise


def _cleanup_created_nodes(nodes):
    for node in reversed(nodes):
        try:
            node.destroy()
        except Exception as exc:
            print("ROLLBACK WARNING: could not remove {}: {}".format(
                _safe_call(node, "path", "<unknown node>"), exc
            ))


def _cleanup_empty_directories(paths):
    for path in reversed(paths):
        try:
            if os.path.isdir(path) and not os.listdir(path):
                os.rmdir(path)
        except Exception as exc:
            print("ROLLBACK WARNING: could not remove empty directory {}: {}".format(
                path, exc
            ))


def _pfs_builder_directory():
    configured = os.environ.get("NB_FLIP_ADVISOR_SCRIPT_DIR")
    if configured:
        candidate = os.path.abspath(os.path.expanduser(configured))
        if os.path.isfile(os.path.join(candidate, "create_pfs_variants.py")):
            return candidate

    script_file = globals().get("__file__")
    if script_file:
        candidate = os.path.dirname(os.path.abspath(script_file))
        if os.path.isfile(os.path.join(candidate, "create_pfs_variants.py")):
            return candidate

    # Python Shell `exec(compile(open(...)))` may not define __file__. Support
    # launching from either the repository root or its houdini/ subdirectory.
    candidates = [os.getcwd(), os.path.join(os.getcwd(), "houdini")]
    candidates.extend(path for path in sys.path if path)
    for candidate in candidates:
        candidate = os.path.abspath(candidate)
        if os.path.isfile(os.path.join(candidate, "create_pfs_variants.py")):
            return candidate
    raise RuntimeError(
        "Cannot locate create_pfs_variants.py. Set the environment variable "
        "NB_FLIP_ADVISOR_SCRIPT_DIR to the project's houdini directory."
    )


def create_experiment(output_mode=None, output_root=None, hou_module=None, parameter_overrides=None):
    """Configure an experiment; optional numeric PFS overrides affect copies only."""
    mode = (output_mode or OUTPUT_MODE).strip().lower()
    variants = _VARIANTS.get(mode)
    if variants is None:
        print("ERROR: output_mode must be one of: polygon, vdb, both")
        return None

    if hou_module is None:
        try:
            hou_module = __import__("hou")
        except ImportError:
            print("ERROR: hou is unavailable; run inside Houdini 21.")
            return None

    try:
        selected = hou_module.selectedNodes()
    except Exception as exc:
        print("ERROR: Could not read selection: {}".format(exc))
        return None
    templates = [node for node in selected if _node_type_name(node) == PFS_TYPE_NAME]
    cache_nodes = [node for node in selected if _node_type_name(node) == "filecache::2.0"]
    if len(selected) != 2 or len(templates) != 1 or len(cache_nodes) != 1:
        print("ERROR: Select exactly one working PFS template and its File Cache SOP.")
        return None
    template, input_cache = templates[0], cache_nodes[0]
    hip_path = hou_module.hipFile.path()
    if not hip_path:
        print("ERROR: Save the Houdini project before creating an experiment manifest.")
        return None
    if template.parent() != input_cache.parent():
        print("ERROR: Template and input File Cache must be in the same SOP network.")
        return None
    incoming = template.inputConnections()
    if len(incoming) != 1 or incoming[0].inputNode() != input_cache:
        print("ERROR: Selected File Cache must be the connected input of the selected PFS template.")
        return None

    try:
        root = _experiment_root(hou_module, output_root)
        hip_identity = os.path.normcase(os.path.abspath(hip_path))
        scene_hash = hashlib.sha1(hip_identity.encode("utf-8")).hexdigest()[:8]
        scene_id = "{}_{}".format(
            _safe_id(os.path.splitext(os.path.basename(hip_path))[0]), scene_hash
        )
        scene_dir, experiment_dir, experiment_id, scene_created = _new_experiment_directory(
            root, scene_id
        )
    except Exception as exc:
        print("ERROR: Could not allocate a new experiment directory: {}".format(exc))
        return None

    frame_range = {"start": int(FRAME_START), "end": int(FRAME_END), "step": int(FRAME_STEP)}
    if frame_range["step"] <= 0 or frame_range["end"] < frame_range["start"]:
        os.rmdir(experiment_dir)
        if scene_created and os.path.isdir(scene_dir) and not os.listdir(scene_dir):
            os.rmdir(scene_dir)
        print("ERROR: Invalid frame range; expected step > 0 and end >= start.")
        return None

    created_nodes = []
    created_directories = [experiment_dir]
    manifest_path = os.path.join(experiment_dir, "experiment.json")
    manifest_written = False
    try:
        # Reuse the validated PFS cloning implementation; it obtains input
        # selection from Houdini's current selection, so leave selection intact.
        script_dir = _pfs_builder_directory()
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        import create_pfs_variants as pfs_builder
        pfs_nodes = pfs_builder.create_pfs_variants(
            mode, hou_module, parameter_overrides=parameter_overrides
        )
        if len(pfs_nodes) != len(variants):
            raise RuntimeError("PFS variant creation did not return every requested node")
        created_nodes.extend(pfs_nodes)

        variant_records = []
        cache_root = os.path.join(experiment_dir, "cache")
        os.mkdir(cache_root)
        created_directories.append(cache_root)
        for (variant_id, token, label), pfs_node in zip(variants, pfs_nodes):
            cache_dir = os.path.join(experiment_dir, "cache", variant_id)
            os.mkdir(cache_dir)
            created_directories.append(cache_dir)
            cache_node, output_path, output_pattern = _create_filecache(
                hou_module, pfs_node.parent(), pfs_node, variant_id, cache_dir, frame_range
            )
            created_nodes.append(cache_node)
            variant_records.append({
                "variant_id": variant_id,
                "representation": label,
                "conversion_token": token,
                "pfs": _node_configuration(pfs_node),
                "file_cache": {
                    "configuration": _node_configuration(cache_node),
                    "node_path": cache_node.path(),
                    "node_type": _node_type_name(cache_node),
                    "input_pfs_node_path": pfs_node.path(),
                    "cache_directory": cache_dir,
                    "file_pattern": output_pattern,
                    "evaluated_output_path_at_current_frame": output_path,
                    "frame_range": frame_range,
                    "write_status": "not_written",
                },
            })

        manifest = {
            "schema_version": "1.0",
            "scene": {
                "scene_id": scene_id,
                "hip_file": hip_path,
                "simulation_source_node_path": input_cache.path(),
                "simulation_source_node_type": _node_type_name(input_cache),
                "simulation_frame_range": _simulation_frame_range(input_cache),
            },
            "experiment": {
                "experiment_id": experiment_id,
                "created_at_utc": datetime.datetime.utcnow().isoformat() + "Z",
                "houdini_version": _safe_call(hou_module, "applicationVersionString", "unknown"),
                "output_mode": mode,
                "output_root": root,
                "experiment_directory": experiment_dir,
                "template_pfs_node_path": template.path(),
                "frame_range": frame_range,
                "cache_write_policy": "configured_only; Save to Disk not executed",
            },
            "configuration": {
                "shared": {
                    "input_sop_path": input_cache.path(),
                    "template_pfs_node_path": template.path(),
                    "frame_range": frame_range,
                },
                "variant_configurations_are_snapshots_of_final_pfs_nodes": True,
            },
            "variants": variant_records,
            "features": {
                "status": "not_collected",
                "observations": [],
                "observation_schema": {
                    "scene_id": scene_id,
                    "frame": None,
                    "frame_range": None,
                    "items": {},
                },
            },
            "results": {
                "status": "not_collected",
                "by_variant": {
                    record["variant_id"]: {
                        "experiment_id": experiment_id,
                        "variant_id": record["variant_id"],
                        "status": "not_collected",
                        "metrics": {},
                    }
                    for record in variant_records
                },
            },
        }
        _atomic_json_create(manifest_path, manifest)
        manifest_written = True
        print("SUCCESS: Experiment configured; no cache data was written.")
        print("Scene directory: {}".format(scene_dir))
        print("Experiment directory: {}".format(experiment_dir))
        print("Manifest: {}".format(manifest_path))
        for record in variant_records:
            print("{} File Cache: {}".format(
                record["variant_id"], record["file_cache"]["node_path"]
            ))
            print("  evaluated output: {}".format(
                record["file_cache"]["evaluated_output_path_at_current_frame"]
            ))
        print("Save to Disk was not triggered; File Cache nodes remain load-from-disk OFF.")
        print("Verified File Cache frame range: {}-{} (step {}).".format(
            frame_range["start"], frame_range["end"], frame_range["step"]
        ))
        return manifest
    except Exception as exc:
        print("ERROR: Experiment setup failed: {}".format(exc))
        _cleanup_created_nodes(created_nodes)
        if manifest_written and os.path.exists(manifest_path):
            os.remove(manifest_path)
        _cleanup_empty_directories(created_directories)
        if scene_created and os.path.isdir(scene_dir) and not os.listdir(scene_dir):
            os.rmdir(scene_dir)
        print("This run's created nodes and experiment files were rolled back where possible.")
        return None


if __name__ == "__main__":
    create_experiment()
