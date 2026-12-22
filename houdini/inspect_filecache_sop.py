"""Read-only inspection of a selected File Cache SOP in Houdini 21.

Select exactly one existing File Cache SOP and run this script in Houdini's
Python Shell. It does not change node parameters, create nodes, or write caches.
"""

from __future__ import print_function

_PARAMETER_KEYWORDS = (
    "file", "path", "cache", "name", "frame", "range", "output",
    "load", "save", "execute", "geometry", "compress", "version",
)


def _safe_call(obj, method_name, default=None):
    try:
        return getattr(obj, method_name)()
    except Exception:
        return default


def _parameter_record(parm):
    template = _safe_call(parm, "parmTemplate")
    name = _safe_call(parm, "name", "<unknown>")
    label = _safe_call(template, "label", "<no label>") if template else "<no template>"
    parm_type = _safe_call(template, "type", "<unknown>") if template else "<unknown>"

    try:
        value = repr(parm.eval())
    except Exception as exc:
        value = "<evaluation failed: {}>".format(exc)

    try:
        string_value = parm.evalAsString()
    except Exception:
        string_value = None

    try:
        expression = parm.expression()
    except Exception:
        expression = None

    try:
        keyframes = parm.keyframes()
    except Exception:
        keyframes = ()
    keyframe_records = []
    for keyframe in keyframes:
        try:
            frame = keyframe.frame()
        except Exception as exc:
            frame = "<unavailable: {}>".format(exc)
        try:
            key_value = repr(keyframe.value())
        except Exception as exc:
            key_value = "<unavailable: {}>".format(exc)
        try:
            key_expression = keyframe.expression()
        except Exception:
            key_expression = None
        keyframe_records.append((frame, key_value, key_expression))

    menu_items = _safe_call(template, "menuItems", ()) if template else ()
    menu_labels = _safe_call(template, "menuLabels", ()) if template else ()
    menus = []
    for index, token in enumerate(menu_items or ()):
        label_text = menu_labels[index] if index < len(menu_labels or ()) else ""
        menus.append("{}={!r}".format(label_text or "label?", token))

    return {
        "name": name,
        "label": label,
        "type": str(parm_type),
        "value": value,
        "string_value": string_value,
        "expression": expression,
        "keyframes": keyframe_records,
        "menus": menus,
    }


def _report_connections(node):
    print("Input ports and connections:")
    try:
        input_names = node.inputNames()
    except Exception as exc:
        print("  <could not read input ports: {}>".format(exc))
        input_names = ()

    for index, name in enumerate(input_names):
        try:
            source = node.input(index)
        except Exception as exc:
            print("  input[{}] {!r}: <read failed: {}>".format(index, name, exc))
            continue
        if source is None:
            print("  input[{}] {!r}: <unconnected>".format(index, name))
        else:
            print("  source {} -> this node {} input[{}] {!r}".format(
                source.path(), node.path(), index, name
            ))

    # Include connection objects as a second view to expose output indices.
    try:
        connections = node.inputConnections()
    except Exception as exc:
        print("Input connection details: <unavailable: {}>".format(exc))
        return
    print("Connection details:")
    if not connections:
        print("  <no connected input>")
        return
    for connection in connections:
        # HOM NodeConnection.inputNode() is the upstream source; outputNode()
        # is the downstream node that owns the connected input.
        source = _safe_call(connection, "inputNode")
        destination = _safe_call(connection, "outputNode")
        print("  upstream source {} output[{}] -> downstream destination {} input[{}]".format(
            _safe_call(source, "path", "<unknown source>"),
            _safe_call(connection, "outputIndex", "?"),
            _safe_call(destination, "path", "<unknown destination>"),
            _safe_call(connection, "inputIndex", "?"),
        ))


def inspect_selected_filecache(hou_module=None):
    """Report one selected SOP's type, connections, and cache-related parameters."""
    if hou_module is None:
        try:
            hou_module = __import__("hou")
        except ImportError:
            print("ERROR: hou is unavailable. Run this script inside Houdini 21.")
            return False

    print("=== File Cache SOP inspection (read-only; no cache write) ===")
    try:
        print("Houdini project: {}".format(
            hou_module.hipFile.path() or "<unsaved Houdini project>"
        ))
    except Exception as exc:
        print("Houdini project: <unavailable: {}>".format(exc))

    try:
        selected = hou_module.selectedNodes()
    except Exception as exc:
        print("ERROR: Could not read selected nodes: {}".format(exc))
        return False
    if len(selected) != 1:
        print("ERROR: Select exactly one existing File Cache SOP; found {}.".format(
            len(selected)
        ))
        return False

    node = selected[0]
    try:
        node_type = node.type()
        category = node_type.category().name()
        type_name = node_type.name()
    except Exception as exc:
        print("ERROR: Selected node type is unavailable: {}".format(exc))
        return False

    print("Node path: {}".format(node.path()))
    print("Node type: {}".format(type_name))
    print("Node category: {}".format(category))
    if category.lower() != "sop":
        print("ERROR: Selected node is not in the SOP context.")
        return False
    if "filecache" not in type_name.lower():
        print(
            "WARNING: Type name does not contain 'filecache'. This may be a custom "
            "or differently named cache SOP; inspect the reported type before proceeding."
        )

    _report_connections(node)

    try:
        records = [_parameter_record(parm) for parm in node.parms()]
    except Exception as exc:
        print("ERROR: Could not inspect parameters: {}".format(exc))
        return False

    print("Parameter inventory (name | label | parameter type):")
    for record in records:
        print("  {} | {} | {}".format(
            record["name"], record["label"], record["type"]
        ))

    print("Cache/path/frame-related parameter details:")
    selected_records = [
        record for record in records
        if any(keyword in (record["name"] + " " + record["label"]).lower()
               for keyword in _PARAMETER_KEYWORDS)
    ]
    if not selected_records:
        print("  <none matched; use full inventory above>")
    for record in selected_records:
        print("  {} | {} | {} | value={}".format(
            record["name"], record["label"], record["type"], record["value"]
        ))
        if record["string_value"] is not None:
            print("    string value: {!r}".format(record["string_value"]))
        if record["expression"]:
            print("    expression: {!r}".format(record["expression"]))
        if record["keyframes"]:
            print("    keyframes: {!r}".format(record["keyframes"]))
        if record["menus"]:
            print("    menu items: {}".format(", ".join(record["menus"])))

    print("No nodes or parameters were modified; no cache was written.")
    return True


if __name__ == "__main__":
    inspect_selected_filecache()
