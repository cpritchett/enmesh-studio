"""Small native FreeCAD helpers injected into an isolated CAD program.

The prelude uses only the objects already present in the worker's namespace.
It creates ordinary Sketcher and PartDesign objects that survive FCStd reopen.
"""

MODELING_PRELUDE = '''\
def _plane_frame(plane):
    if plane == "XY":
        return App.Rotation(), App.Vector(0, 0, 1)
    if plane == "XZ":
        return App.Rotation(App.Vector(1, 0, 0), 90), App.Vector(0, -1, 0)
    if plane == "YZ":
        return App.Rotation(App.Vector(1, 1, 1), 120), App.Vector(1, 0, 0)
    raise ValueError("Use the XY, XZ, or YZ plane")


def loft_round(name, plane, sections, ruled=True):
    """Create a solid through (offset, center_u, center_v, radius) circles.

    The offsets increase along the positive plane normal. The helper returns a
    native PartDesign Body that can be used as an input to Part::MultiFuse.
    The default connects sections with straight slopes. Set ruled=False for
    smooth interpolation. FreeCAD can extend a smooth loft beyond its section
    radii, so measure the saved envelope when size matters.
    """
    if len(sections) < 2 or len(sections) > 24:
        raise ValueError("A round loft needs 2 to 24 sections")
    rotation, normal = _plane_frame(plane)
    body = doc.addObject("PartDesign::Body", name)
    body.Label = name
    profiles = []
    previous_offset = None
    for index, section in enumerate(sections):
        if len(section) != 4:
            raise ValueError("Each round section needs offset, center_u, center_v, radius")
        offset, center_u, center_v, radius = section
        if not all(math.isfinite(value) for value in section) or radius <= 0:
            raise ValueError("Round section coordinates and radius must be finite and positive")
        if previous_offset is not None and offset <= previous_offset:
            raise ValueError("Round section offsets must increase")
        sketch = body.newObject("Sketcher::SketchObject", name + "Section")
        sketch.Label = name + " section " + str(index + 1)
        sketch.Placement = App.Placement(normal * offset, rotation)
        sketch.addGeometry(Part.Circle(App.Vector(center_u, center_v, 0), App.Vector(0, 0, 1), radius), False)
        profiles.append(sketch)
        previous_offset = offset
    loft = body.newObject("PartDesign::AdditiveLoft", name + "Loft")
    loft.Profile = profiles[0]
    loft.Sections = profiles[1:]
    loft.Ruled = bool(ruled)
    doc.recompute()
    if loft.Shape.isNull() or len(loft.Shape.Solids) != 1 or not loft.Shape.isValid():
        raise ValueError("The round loft did not form one valid solid")
    return body


def _polygon_area(points):
    if len(points) < 3 or len(points) > 64:
        raise ValueError("A polygon needs 3 to 64 points")
    if any(len(point) != 2 or not all(math.isfinite(value) for value in point) for point in points):
        raise ValueError("Polygon points must contain finite plane coordinates")
    pairs = list(zip(points, points[1:] + points[:1]))
    if any(start[0] == end[0] and start[1] == end[1] for start, end in pairs):
        raise ValueError("Polygon edges must have positive length")
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in pairs)
    if abs(area) < 1e-6:
        raise ValueError("Polygon points must enclose an area")
    return area


def _polygon_sketch(body, name, points, offset, rotation, normal):
    sketch = body.newObject("Sketcher::SketchObject", name)
    sketch.Label = name
    sketch.Placement = App.Placement(normal * offset, rotation)
    for start, end in zip(points, points[1:] + points[:1]):
        sketch.addGeometry(Part.LineSegment(App.Vector(start[0], start[1], 0),
                                            App.Vector(end[0], end[1], 0)), False)
    return sketch


def loft_polygon(name, plane, sections, ruled=True):
    """Loft matching closed polygons through (offset, [(u, v), ...]) sections.

    Use the same vertex count, winding, and starting corner at each station.
    The default gives predictable straight slopes. Smooth lofts can extend
    beyond the given sections, so measure the saved envelope when size matters.
    """
    if len(sections) < 2 or len(sections) > 24:
        raise ValueError("A polygon loft needs 2 to 24 sections")
    rotation, normal = _plane_frame(plane)
    station_data = []
    previous_offset = None
    vertex_count = None
    first_area = None
    for section in sections:
        if len(section) != 2:
            raise ValueError("Each polygon section needs an offset and polygon points")
        offset, points = section
        if not math.isfinite(offset) or (previous_offset is not None and offset <= previous_offset):
            raise ValueError("Polygon section offsets must increase and be finite")
        points = list(points)
        area = _polygon_area(points)
        if vertex_count is None:
            vertex_count, first_area = len(points), area
        elif len(points) != vertex_count or area * first_area <= 0:
            raise ValueError("Polygon sections need matching vertices and winding")
        station_data.append((offset, points))
        previous_offset = offset
    body = doc.addObject("PartDesign::Body", name)
    body.Label = name
    profiles = [_polygon_sketch(body, name + " section " + str(index + 1), points,
                                offset, rotation, normal)
                for index, (offset, points) in enumerate(station_data)]
    loft = body.newObject("PartDesign::AdditiveLoft", name + "Loft")
    loft.Profile = profiles[0]
    loft.Sections = profiles[1:]
    loft.Ruled = bool(ruled)
    doc.recompute()
    if loft.Shape.isNull() or len(loft.Shape.Solids) != 1 or not loft.Shape.isValid():
        raise ValueError("The polygon loft did not form one valid solid")
    return body


def extrude_polygon(name, plane, points, depth_mm, offset_mm=0):
    """Extrude a closed polygon along the plane's positive normal."""
    if not math.isfinite(depth_mm) or depth_mm <= 0 or not math.isfinite(offset_mm):
        raise ValueError("A polygon extrusion needs a positive finite depth and offset")
    points = list(points)
    _polygon_area(points)
    rotation, normal = _plane_frame(plane)
    body = doc.addObject("PartDesign::Body", name)
    body.Label = name
    sketch = _polygon_sketch(body, name + " outline", points, offset_mm, rotation, normal)
    pad = body.newObject("PartDesign::Pad", name + "Pad")
    pad.Profile = sketch
    pad.Length = depth_mm
    doc.recompute()
    if pad.Shape.isNull() or len(pad.Shape.Solids) != 1 or not pad.Shape.isValid():
        raise ValueError("The polygon extrusion did not form one valid solid")
    return body


def set_round_section_radius(sketch, radius_mm):
    """Resize the one free circle in a round loft section."""
    if not math.isfinite(radius_mm) or radius_mm <= 0:
        raise ValueError("Section radius must be finite and positive")
    if sketch.TypeId != "Sketcher::SketchObject" or sketch.GeometryCount != 1 or sketch.ConstraintCount:
        raise ValueError("Select a round loft sketch with one unconstrained circle")
    circle = sketch.Geometry[0]
    if not isinstance(circle, Part.Circle):
        raise ValueError("Select a circular loft section")
    circle.Radius = radius_mm
    sketch.Geometry = [circle]


def fuse_parts(name, objects):
    """Join native features as a group. Their order does not imply adjacency."""
    objects = list(objects)
    if not 2 <= len(objects) <= 96:
        raise ValueError("A group union needs between 2 and 96 features")
    doc.recompute()
    for item in objects:
        if item.Shape.isNull() or not item.Shape.isValid():
            raise ValueError("Invalid union input " + str(item.Name)[:48])
    union = doc.addObject("Part::MultiFuse", name)
    union.Shapes = objects
    doc.recompute()
    if union.Shape.isNull() or not union.Shape.isValid():
        raise ValueError("Invalid union " + str(union.Name)[:48])
    solids = union.Shape.Solids
    if len(solids) != 1:
        if 2 <= len(solids) <= 96:
            # The smallest component is often an unattached detail.
            smallest = min(range(len(solids)), key=lambda i: solids[i].Volume)
            piece = solids[smallest]
            rest = Part.makeCompound([solid for i, solid in enumerate(solids) if i != smallest])
            gap, pairs, _ = piece.distToShape(rest)
            if pairs:
                a, b = pairs[0]
                raise ValueError(("Union {} has {} solids; smallest component near "
                                  "({:.2f},{:.2f},{:.2f}) is {:.3f} mm from "
                                  "({:.2f},{:.2f},{:.2f})").format(
                    union.Name, len(solids), a.x, a.y, a.z, gap, b.x, b.y, b.z))
        raise ValueError("Group union did not form one solid")
    return union


def require_joint(fixed, attachment):
    """Require measured volume overlap for one suspected contact.

    The probe reads the recomputed shapes. It does not move or fuse either one.
    A tangent contact has zero overlap and fails like a separated contact.
    """
    doc.recompute()
    fixed_shape, attachment_shape = fixed.Shape, attachment.Shape
    fixed_name = str(fixed.Name)[:48]
    attachment_name = str(attachment.Name)[:48]
    if fixed_shape.isNull() or attachment_shape.isNull():
        raise ValueError("Joint " + fixed_name + " to " + attachment_name + " has an empty shape")
    overlap = fixed_shape.common(attachment_shape)
    if not overlap.isNull() and overlap.Volume > 1e-6:
        return overlap.Volume
    gap, pairs, _ = fixed_shape.distToShape(attachment_shape)
    if not math.isfinite(gap) or not pairs:
        raise ValueError("Joint " + fixed_name + " to " + attachment_name + " has no measurable contact")
    fixed_point, attachment_point = pairs[0]
    fixed_xyz = "({:.2f}, {:.2f}, {:.2f})".format(fixed_point.x, fixed_point.y, fixed_point.z)
    attachment_xyz = "({:.2f}, {:.2f}, {:.2f})".format(
        attachment_point.x, attachment_point.y, attachment_point.z)
    raise ValueError("Joint " + fixed_name + " to " + attachment_name
                     + " has no volume overlap; gap {:.3f} mm; closest ".format(gap)
                     + fixed_name + " " + fixed_xyz + ", " + attachment_name + " " + attachment_xyz)
'''
