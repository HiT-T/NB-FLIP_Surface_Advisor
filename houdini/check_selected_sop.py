"""Read-only inspection of the currently selected SOP in Houdini.

Run this file from Houdini 21's Python Shell. It does not create, edit, or
save nodes and does not write or overwrite caches.
"""

from __future__ import print_function


def _attribute_names(attributes):
    """Return attribute names without assuming a particular geometry schema."""
    try:
        return sorted(attribute.name() for attribute in attributes)
    except Exception as exc:
        return ["<unavailable: {}>".format(exc)]


def _format_vector(vector):
    try:
        return "({}, {}, {})".format(
            float(vector[0]), float(vector[1]), float(vector[2])
        )
    except Exception:
        return str(vector)


def _primitive_type_label(primitive):
    """Describe a primitive using its HOM type and Python wrapper class."""
    try:
        type_value = str(primitive.type())
    except Exception as exc:
        type_value = "<type unavailable: {}>".format(exc)
    class_name = type(primitive).__name__
    return "{} [{}]".format(type_value, class_name)


def _primitive_name_counts(geometry, primitives):
    """Count primitive name values, or return None when no name attribute exists."""
    try:
        name_attrib = geometry.findPrimAttrib("name")
    except Exception:
        name_attrib = None
    if name_attrib is None:
        return None

    counts = {}
    for primitive in primitives:
        try:
            value = primitive.attribValue(name_attrib)
            label = str(value)
        except Exception as exc:
            label = "<unreadable: {}>".format(exc)
        counts[label] = counts.get(label, 0) + 1
    return counts


def inspect_selected_sop(hou_module=None):
    """Inspect exactly one selected SOP; return True on successful inspection."""
    if hou_module is None:
        try:
            hou_module = __import__("hou")
        except ImportError:
            print("ERROR: hou is unavailable. Run this script inside Houdini 21.")
            return False

    print("=== NB-FLIP SOP input inspection (read-only) ===")
    try:
        hip_path = hou_module.hipFile.path() or "<unsaved Houdini project>"
    except Exception as exc:
        hip_path = "<unavailable: {}>".format(exc)
    print("Houdini project: {}".format(hip_path))

    try:
        selected_nodes = hou_module.selectedNodes()
    except Exception as exc:
        print("ERROR: Could not read selected nodes: {}".format(exc))
        return False

    if len(selected_nodes) != 1:
        print(
            "ERROR: Select exactly one cached-fluid SOP node; found {}.".format(
                len(selected_nodes)
            )
        )
        return False

    node = selected_nodes[0]
    try:
        node_path = node.path()
        category_name = node.type().category().name()
    except Exception as exc:
        print("ERROR: Selected item is not a readable Houdini node: {}".format(exc))
        return False

    print("Selected node: {}".format(node_path))
    print("Node category: {}".format(category_name))
    if category_name.lower() != "sop":
        print("ERROR: The selected node is not in the SOP context.")
        return False

    try:
        geometry = node.geometry()
    except Exception as exc:
        print("ERROR: Could not cook/read SOP geometry: {}".format(exc))
        return False

    try:
        points = geometry.points()
        primitives = geometry.prims()
        point_count = len(points)
        primitive_count = len(primitives)
    except Exception as exc:
        print("ERROR: Could not inspect cooked geometry: {}".format(exc))
        return False

    print("Geometry points: {}".format(point_count))
    print("Geometry primitives: {}".format(primitive_count))
    print("Point attributes: {}".format(_attribute_names(geometry.pointAttribs())))
    print("Primitive attributes: {}".format(_attribute_names(geometry.primAttribs())))

    primitive_type_counts = {}
    packed_count = 0
    vdb_count = 0
    volume_count = 0
    for primitive in primitives:
        label = _primitive_type_label(primitive)
        primitive_type_counts[label] = primitive_type_counts.get(label, 0) + 1
        normalized_label = label.lower()
        if "packed" in normalized_label:
            packed_count += 1
        if "vdb" in normalized_label:
            vdb_count += 1
        elif "volume" in normalized_label:
            volume_count += 1

    print("Primitive type counts:")
    if primitive_type_counts:
        for label in sorted(primitive_type_counts):
            print("  {}: {}".format(label, primitive_type_counts[label]))
    else:
        print("  <no primitives>")

    name_counts = _primitive_name_counts(geometry, primitives)
    if name_counts is None:
        print("Primitive name counts: <no primitive 'name' attribute>")
    else:
        print("Primitive name counts:")
        if name_counts:
            for name in sorted(name_counts):
                print("  {!r}: {}".format(name, name_counts[name]))
        else:
            print("  <no primitives>")

    print("Packed geometry primitives: {}".format(packed_count))
    print("VDB primitives: {}".format(vdb_count))
    print("Volume primitives (excluding VDB): {}".format(volume_count))

    if point_count:
        try:
            bounds = geometry.boundingBox()
            print("Bounding box min: {}".format(_format_vector(bounds.minvec())))
            print("Bounding box max: {}".format(_format_vector(bounds.maxvec())))
            print("Bounding box size: {}".format(_format_vector(bounds.sizevec())))
        except Exception as exc:
            print("Bounding box: <unavailable: {}>".format(exc))
    else:
        print("Bounding box: <empty geometry>")

    if point_count == 0 and primitive_count == 0:
        print(
            "Basic check: geometry is empty; "
            "PFS compatibility is not established."
        )
    else:
        print(
            "Basic check: geometry is cookable and non-empty (point-only input "
            "is not rejected). This does not yet confirm all Particle Fluid "
            "Surface input requirements."
        )
    print("No nodes or cache files were modified.")
    return True


if __name__ == "__main__":
    inspect_selected_sop()
