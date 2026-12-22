"""Read-only inspection of a selected Particle Fluid Surface SOP in Houdini.

Run inside Houdini 21's Python Shell with exactly one existing PFS SOP selected.
This script only reads node metadata, connections, and parameter values.
"""

from __future__ import print_function


_KEYWORDS = (
    "output", "polygon", "vdb", "surface", "particle", "separation",
    "voxel", "adaptivity", "adapt", "union", "compressed", "closed",
    "boundary", "boundaries",
)


def _safe_call(obj, method_name, default=None):
    try:
        return getattr(obj, method_name)()
    except Exception:
        return default


def _as_text(value):
    try:
        return str(value)
    except Exception:
        return "<unprintable value>"


def _parameter_info(parm):
    """Get display and current-value metadata without changing the parameter."""
    template = _safe_call(parm, "parmTemplate")
    name = _safe_call(parm, "name", "<unknown>")
    label = _safe_call(template, "label", "<no label>") if template else "<no template>"
    template_type = _safe_call(template, "type", "<unknown>") if template else "<unknown>"

    try:
        value = parm.eval()
        value_text = repr(value)
    except Exception as exc:
        value_text = "<evaluation failed: {}>".format(exc)

    try:
        string_value = parm.evalAsString()
    except Exception:
        string_value = None

    menu_items = _safe_call(template, "menuItems", ()) if template else ()
    menu_labels = _safe_call(template, "menuLabels", ()) if template else ()
    menu_text = []
    for index, item in enumerate(menu_items or ()):
        item_label = menu_labels[index] if index < len(menu_labels or ()) else ""
        menu_text.append("{}={!r}".format(item_label or "label?", item))

    return {
        "name": name,
        "label": label,
        "type": _as_text(template_type),
        "value": value_text,
        "string_value": string_value,
        "menu_items": menu_text,
    }


def _is_key_parameter(info):
    searchable = "{} {} {}".format(
        info["name"], info["label"], " ".join(info["menu_items"])
    ).lower()
    return any(keyword in searchable for keyword in _KEYWORDS)


def _report_connections(node):
    print("Input connections:")
    try:
        connections = node.inputConnections()
    except Exception as exc:
        print("  <could not read connections: {}>".format(exc))
        return

    if not connections:
        print("  <no connected inputs>")
        return

    for connection in connections:
        source = _safe_call(connection, "inputNode")
        destination = _safe_call(connection, "outputNode")
        input_index = _safe_call(connection, "inputIndex", "?")
        output_index = _safe_call(connection, "outputIndex", "?")
        print(
            "  source {} output[{}] -> destination {} input[{}]".format(
                _safe_call(source, "path", "<unknown source node>"),
                output_index,
                _safe_call(destination, "path", "<unknown destination node>"),
                input_index,
            )
        )


def inspect_selected_pfs(hou_module=None):
    """Print metadata for exactly one selected SOP without modifying the scene."""
    if hou_module is None:
        try:
            hou_module = __import__("hou")
        except ImportError:
            print("ERROR: hou is unavailable. Run this script inside Houdini 21.")
            return False

    print("=== Particle Fluid Surface node inspection (read-only) ===")
    try:
        print("Houdini project: {}".format(
            hou_module.hipFile.path() or "<unsaved Houdini project>"))
    except Exception as exc:
        print("Houdini project: <unavailable: {}>".format(exc))

    try:
        selected_nodes = hou_module.selectedNodes()
    except Exception as exc:
        print("ERROR: Could not read selected nodes: {}".format(exc))
        return False

    if len(selected_nodes) != 1:
        print("ERROR: Select exactly one existing PFS SOP; found {}.".format(
            len(selected_nodes)))
        return False

    node = selected_nodes[0]
    try:
        node_type = node.type()
        category = node_type.category().name()
        type_name = node_type.name()
        node_path = node.path()
    except Exception as exc:
        print("ERROR: Selected item is not a readable Houdini node: {}".format(exc))
        return False

    print("Selected node: {}".format(node_path))
    print("Node type: {}".format(type_name))
    print("Node category: {}".format(category))
    if category.lower() != "sop":
        print("ERROR: The selected node is not in the SOP context.")
        return False

    _report_connections(node)

    try:
        parms = [_parameter_info(parm) for parm in node.parms()]
    except Exception as exc:
        print("ERROR: Could not inspect node parameters: {}".format(exc))
        return False

    print("Parameter inventory (name | label):")
    for info in parms:
        print("  {} | {}".format(info["name"], info["label"]))

    key_parms = [info for info in parms if _is_key_parameter(info)]
    print("Key parameter details:")
    if not key_parms:
        print("  <no parameters matched inspection keywords; use inventory above>")
    for info in key_parms:
        print("  {} | {} | type={} | value={}".format(
            info["name"], info["label"], info["type"], info["value"]))
        if info["string_value"] is not None:
            print("    string value: {!r}".format(info["string_value"]))
        if info["menu_items"]:
            print("    menu items: {}".format(", ".join(info["menu_items"])))

    print("No nodes, parameters, or cache files were modified.")
    return True


if __name__ == "__main__":
    inspect_selected_pfs()
