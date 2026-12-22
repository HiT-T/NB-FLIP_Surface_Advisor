"""Create Polygon and Surface VDB PFS variants in Houdini 21.

Select exactly two SOP nodes before running:
  * one known-good particlefluidsurface::3.0 node as the settings template
  * one existing NB-FLIP File Cache SOP

Both new nodes are copied independently from the original PFS template and
connected to the same selected cache. Optional parameter_overrides replace
numeric/toggle constants on the copies only. The script does not modify either input,
create caches, save the HIP file, or overwrite existing nodes/files.
"""

from __future__ import print_function

import math

PFS_TYPE_NAME = "particlefluidsurface::3.0"
CONVERSION_PARM = "conversion"
VARIANTS = (
    ("pfs_polygon_auto", "poly", "Polygon"),
    ("pfs_vdb_auto", "vdb", "Surface VDB"),
)
# Choose "polygon", "vdb", or "both" before running. Default preserves the
# current experiment workflow; Advisor code can pass a recommendation later.
OUTPUT_MODE = "both"
OUTPUT_MODES = {
    "polygon": (VARIANTS[0],),
    "vdb": (VARIANTS[1],),
    "both": VARIANTS,
}


def _node_type_name(node):
    try:
        return node.type().name()
    except Exception:
        return ""



def _unique_node_name(parent, base_name):
    candidate = base_name
    suffix = 2
    while parent.node(candidate) is not None:
        candidate = "{}_{}".format(base_name, suffix)
        suffix += 1
    return candidate


def _value_snapshot(parm):
    try:
        return ("string", parm.evalAsString())
    except Exception:
        try:
            return ("value", repr(parm.eval()))
        except Exception as exc:
            return ("unavailable", str(exc))


def _keyframe_snapshot(parm):
    try:
        keyframes = parm.keyframes()
    except Exception:
        return None

    snapshot = []
    for keyframe in keyframes:
        try:
            frame = keyframe.frame()
        except Exception as exc:
            frame = "<unavailable: {}>".format(exc)
        try:
            value = repr(keyframe.value())
        except Exception as exc:
            value = "<unavailable: {}>".format(exc)
        try:
            expression = keyframe.expression()
        except Exception:
            expression = None
        snapshot.append((frame, value, expression))
    return snapshot


def _expression_details(parm):
    details = []
    try:
        expression = parm.expression()
    except Exception:
        expression = None
    if expression:
        details.append(expression)

    try:
        keyframes = parm.keyframes()
    except Exception:
        keyframes = ()
    for keyframe in keyframes:
        try:
            expression = keyframe.expression()
        except Exception:
            expression = None
        if expression:
            details.append(expression)
    return details


def _copy_audit(source, copied, intentional_parameters=(), allow_expression_value_changes=False):
    """Audit inherited values, keyframes and expressions apart from named changes."""
    mismatches = []
    expressions = []
    sensitive_expressions = []
    source_path = source.path()

    for source_parm in source.parms():
        name = source_parm.name()
        copied_parm = copied.parm(name)
        if copied_parm is None:
            mismatches.append("{}: missing from copy".format(name))
            continue
        if name in intentional_parameters:
            continue

        source_keys = _keyframe_snapshot(source_parm)
        copied_keys = _keyframe_snapshot(copied_parm)
        source_expressions = _expression_details(source_parm)
        copied_expressions = _expression_details(copied_parm)
        source_value = _value_snapshot(source_parm)
        copied_value = _value_snapshot(copied_parm)
        # The initial audit checks all values. After overrides, an inherited
        # expression may legitimately reevaluate (e.g. erodeoffset references
        # dilateoffset). Its expression and keyframes must still match exactly.
        inherited_expression = (
            allow_expression_value_changes and source_expressions
            and source_expressions == copied_expressions and source_keys == copied_keys
        )
        if source_value != copied_value and not inherited_expression:
            mismatches.append(
                "{}: value differs: source={!r}, copy={!r}".format(
                    name, source_value, copied_value
                )
            )

        if source_keys != copied_keys:
            mismatches.append(
                "{}: keyframes differ: source={!r}, copy={!r}".format(
                    name, source_keys, copied_keys
                )
            )

        if source_expressions != copied_expressions:
            mismatches.append(
                "{}: expressions differ: source={!r}, copy={!r}".format(
                    name, source_expressions, copied_expressions
                )
            )

        for expression in source_expressions:
            detail = "{}: {!r}".format(name, expression)
            expressions.append(detail)
            if source_path in expression or "$OS" in expression or "$NODE" in expression:
                sensitive_expressions.append(detail)

    return mismatches, expressions, sensitive_expressions


def _validate_parameter_overrides(template, parameter_overrides, hou_module):
    if parameter_overrides is None:
        return {}
    if not isinstance(parameter_overrides, dict):
        raise ValueError("parameter_overrides must be a dictionary of numeric constants")
    overrides = dict(parameter_overrides)
    numeric_types = (
        hou_module.parmTemplateType.Float,
        hou_module.parmTemplateType.Int,
        hou_module.parmTemplateType.Toggle,
    )
    for name, value in overrides.items():
        if not isinstance(name, str) or name == CONVERSION_PARM:
            raise ValueError("override names must be strings; conversion is controlled by output_mode")
        parm = template.parm(name)
        if parm is None:
            raise ValueError("unknown PFS parameter: {!r}".format(name))
        parm_type = parm.parmTemplate().type()
        if parm_type not in numeric_types:
            raise ValueError("{} is not a numeric or toggle parameter".format(name))
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError("{} requires a finite numeric constant".format(name))
        if parm_type != hou_module.parmTemplateType.Float and not isinstance(value, int):
            raise ValueError("{} requires an integer or boolean".format(name))
    return overrides


def _apply_parameter_overrides(node, overrides):
    for name, value in overrides.items():
        parm = node.parm(name)
        # Break animation/references on the copy, never on the referenced source.
        parm.deleteAllKeyframes()
        parm.set(value, follow_parm_reference=False)
    for name, expected in overrides.items():
        parm = node.parm(name)
        actual = parm.eval()
        matches = (
            math.isclose(actual, expected, rel_tol=1e-7, abs_tol=1e-9)
            if isinstance(expected, float) else actual == expected
        )
        if not matches or parm.keyframes():
            raise RuntimeError("{} override failed: expected {!r}, got {!r}".format(
                name, expected, actual
            ))


def _audit_variant(template, node, label, overrides=None):
    mismatches, expressions, sensitive = _copy_audit(
        template, node,
        intentional_parameters=(CONVERSION_PARM,) + tuple(overrides or ()),
        allow_expression_value_changes=bool(overrides),
    )
    if mismatches:
        details = ""
        if expressions:
            details += "\nCopied expressions/channel references:\n  {}".format("\n  ".join(expressions))
        if sensitive:
            details += "\nContext-sensitive references:\n  {}".format("\n  ".join(sensitive))
        raise RuntimeError("{} parameter-copy audit failed:\n  {}{}".format(
            label, "\n  ".join(mismatches), details
        ))
    return expressions, sensitive


def _destroy_new_node(node):
    try:
        node.destroy()
    except Exception as exc:
        print("ROLLBACK WARNING: could not remove newly created node: {}".format(exc))


def _create_variant(template, cache, input_index, variant, parameter_overrides=None):
    base_name, output_token, label = variant
    node = template.copyTo(template.parent())
    try:
        node.setName(_unique_node_name(template.parent(), base_name))
        node.setInput(input_index, cache)

        conversion = node.parm(CONVERSION_PARM)
        if conversion is None:
            raise RuntimeError("copy has no {!r} parameter".format(CONVERSION_PARM))
        conversion.deleteAllKeyframes()
        conversion.set(output_token, follow_parm_reference=False)
        try:
            actual_token = conversion.evalAsString()
        except Exception:
            actual_token = None
        if actual_token != output_token:
            raise RuntimeError(
                "{} output token mismatch: expected {!r}, got {!r}".format(
                    label, output_token, actual_token
                )
            )

        expressions, sensitive = _audit_variant(template, node, label)
        if parameter_overrides:
            _apply_parameter_overrides(node, parameter_overrides)
            expressions, sensitive = _audit_variant(template, node, label, parameter_overrides)

        if node.input(input_index) != cache:
            raise RuntimeError(
                "{} input[{}] is not connected to {}".format(
                    label, input_index, cache.path()
                )
            )
        return node, actual_token, expressions, sensitive
    except Exception:
        _destroy_new_node(node)
        raise


def create_pfs_variants(output_mode=None, hou_module=None, parameter_overrides=None):
    """Clone PFS outputs, optionally overriding numeric/toggle constants.

    The same overrides apply to every requested output. Adaptivity can be
    stored on a VDB node, but is not an optimization for direct Surface VDB.
    Existing positional calls remain valid; prefer the new argument by name.
    """
    if output_mode is None:
        output_mode = OUTPUT_MODE
    output_mode = str(output_mode).strip().lower()
    variants = OUTPUT_MODES.get(output_mode)
    if variants is None:
        print(
            "ERROR: Unsupported output mode {!r}; choose one of: {}.".format(
                output_mode, ", ".join(sorted(OUTPUT_MODES))
            )
        )
        return []

    if hou_module is None:
        try:
            hou_module = __import__("hou")
        except ImportError:
            print("ERROR: hou is unavailable. Run inside Houdini 21.")
            return []

    try:
        selected = hou_module.selectedNodes()
    except Exception as exc:
        print("ERROR: Could not read selected nodes: {}".format(exc))
        return []

    if len(selected) != 2:
        print("ERROR: Select exactly one working PFS template and one File Cache SOP.")
        return []

    templates = [node for node in selected if _node_type_name(node) == PFS_TYPE_NAME]
    caches = [
        node for node in selected
        if "filecache" in _node_type_name(node).lower()
        and node.type().category().name().lower() == "sop"
    ]
    if len(templates) != 1 or len(caches) != 1:
        print(
            "ERROR: Selection must contain one {} template and one File Cache SOP; "
            "found {} template(s), {} cache(s).".format(
                PFS_TYPE_NAME, len(templates), len(caches)
            )
        )
        return []

    template = templates[0]
    cache = caches[0]
    if template.parent() != cache.parent():
        print("ERROR: PFS template and File Cache must be in the same SOP network.")
        return []

    try:
        overrides = _validate_parameter_overrides(template, parameter_overrides, hou_module)
        conversion = template.parm(CONVERSION_PARM)
        if conversion is None:
            raise RuntimeError("template has no {!r} parameter".format(CONVERSION_PARM))
        menu_items = conversion.parmTemplate().menuItems()
        missing = [token for _, token, _ in variants if token not in menu_items]
        if missing:
            raise RuntimeError(
                "required output token(s) {} not found; available tokens: {}".format(
                    missing, menu_items
                )
            )

        input_names = template.inputNames()
        connections = template.inputConnections()
        if len(connections) != 1:
            raise RuntimeError(
                "expected one connected template input, found {}".format(len(connections))
            )
        input_index = connections[0].inputIndex()
        if input_index < 0 or input_index >= len(input_names):
            raise RuntimeError("template input index {} is invalid".format(input_index))
    except Exception as exc:
        print("ERROR: Could not validate PFS template: {}".format(exc))
        return []

    created = []
    reports = []
    try:
        # Each requested variant copies from the unchanged working template.
        for variant in variants:
            node, token, expressions, sensitive = _create_variant(
                template, cache, input_index, variant, overrides
            )
            created.append(node)
            reports.append((variant, node, token, expressions, sensitive))

        print("SUCCESS: Created {!r} PFS output mode.".format(output_mode))
        print("Template: {}".format(template.path()))
        print("Shared File Cache input: {}".format(cache.path()))
        print("Connected input port: {} ({})".format(input_index, input_names[input_index]))
        for variant, node, token, expressions, sensitive in reports:
            _, _, label = variant
            print("{}: {} ({}={!r}); copied/audited {} parameters".format(
                label, node.path(), CONVERSION_PARM, token, len(template.parms())
            ))
            for name in sorted(overrides):
                print("  Intentional override {}: template={!r}, new={!r}".format(
                    name, template.parm(name).eval(), node.parm(name).eval()
                ))
            if token == "vdb" and "adaptivity" in overrides:
                print("  NOTE: adaptivity is stored only; it is not an optimization for direct Surface VDB.")
            if sensitive:
                print("  WARNING: review context-sensitive expressions:")
                for item in expressions:
                    print("    {}".format(item))
                print("  Expressions were copied as-is and not rewritten.")
            elif expressions:
                print("  Preserved expressions/channel references:")
                for item in expressions:
                    print("    {}".format(item))
            else:
                print("  No parameter expressions/channel references found.")
        print("No source nodes or cache files were modified or written.")
        return created
    except Exception as exc:
        print("ERROR: Could not create {!r} PFS output mode: {}".format(
            output_mode, exc
        ))
        for node in reversed(created):
            _destroy_new_node(node)
        print("Only nodes created during this run were rolled back.")
        return []


if __name__ == "__main__":
    create_pfs_variants()
