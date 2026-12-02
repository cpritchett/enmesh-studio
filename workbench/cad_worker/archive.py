"""Passive, bounded FCStd screening before FreeCAD opens a document.

This is deliberately a narrow allowlist. Documents outside the qualified
native subset are withheld rather than interpreted in the inspector.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import PurePosixPath
import re
import xml.etree.ElementTree as ET
import zipfile

MAX_ARCHIVE = 32 * 1024 * 1024
MAX_EXPANDED = 96 * 1024 * 1024
MAX_ENTRY = 32 * 1024 * 1024
MAX_ENTRIES = 512

ALLOWED_PROPERTIES = {
    "App::PropertyAngle", "App::PropertyBool", "App::PropertyEnumeration",
    "App::PropertyExpressionEngine", "App::PropertyFloat", "App::PropertyFloatConstraint",
    "App::PropertyInteger", "App::PropertyIntegerList", "App::PropertyLength",
    "App::PropertyLink", "App::PropertyLinkList", "App::PropertyLinkListHidden",
    "App::PropertyLinkSub", "App::PropertyLinkSubList", "App::PropertyMap",
    "App::PropertyPlacement", "App::PropertyPrecision", "App::PropertyString",
    "App::PropertyUUID", "App::PropertyVector", "Materials::PropertyMaterial",
    "Part::PropertyGeometryList", "Part::PropertyPartShape",
    "Sketcher::PropertyConstraintList",
}
ALLOWED_XML_TAGS = {
    "Bool", "Circle", "ConstraintList", "Construction", "CustomEnumList",
    "Dep", "Document", "Element", "ElementMap", "ElementMap2", "Enum",
    "ExpressionEngine", "Extension", "Extensions", "Float", "GeoExtension",
    "GeoExtensions", "Geometry", "GeometryList", "I", "Integer", "IntegerList",
    "LineSegment", "Link", "LinkList", "LinkSub", "LinkSubList", "Map",
    "Object", "ObjectData", "ObjectDeps", "Objects", "Part", "Properties",
    "Property", "PropertyMaterial", "PropertyPlacement", "PropertyVector",
    "String", "StringHasher", "StringHasher2", "Uuid", "_Property",
}

ALLOWED_TYPES = {
    "App::Part", "App::DocumentObjectGroup", "App::Origin", "App::Line",
    "App::Plane", "App::Point", "Part::Feature", "Part::Box",
    "Part::Cylinder", "Part::Sphere", "Part::Cone", "Part::Torus", "Part::Ellipsoid",
    "Part::Cut", "Part::Fuse", "Part::Common", "Part::MultiFuse",
    "Part::MultiCommon", "Part::Compound", "Part::Extrusion", "Part::Revolution",
    "Part::Fillet", "Part::Chamfer", "Part::Thickness", "Part::Mirroring",
    "Part::Offset", "Part::Offset2D",
    "PartDesign::Body", "PartDesign::Feature", "PartDesign::Pad",
    "PartDesign::Pocket", "PartDesign::Revolution", "PartDesign::Groove",
    "PartDesign::Fillet", "PartDesign::Chamfer", "PartDesign::Thickness",
    "PartDesign::Hole", "PartDesign::AdditiveLoft", "PartDesign::SubtractiveLoft",
    "PartDesign::AdditivePipe", "PartDesign::SubtractivePipe",
    "PartDesign::LinearPattern", "PartDesign::PolarPattern",
    "PartDesign::Mirrored", "PartDesign::MultiTransform",
    "Sketcher::SketchObject", "PartDesign::ShapeBinder", "PartDesign::SubShapeBinder",
    "PartDesign::DatumPlane", "PartDesign::Line", "PartDesign::Plane",
}
ACTIVE_MARKERS = ("python", "script", "macro", "proxy", "import")


class UnsafeDocument(ValueError):
    pass


def screen_fcstd(data: bytes) -> dict:
    if not data or len(data) > MAX_ARCHIVE:
        raise UnsafeDocument("FreeCAD document exceeds the input limit")
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except (zipfile.BadZipFile, OSError) as error:
        raise UnsafeDocument("FreeCAD document is not a valid archive") from error
    with archive:
        members = archive.infolist()
        if len(members) > MAX_ENTRIES:
            raise UnsafeDocument("FreeCAD document contains too many entries")
        names = set()
        total = 0
        for entry in members:
            name = entry.filename
            path = PurePosixPath(name)
            if (not name or name.startswith("/") or "\\" in name or
                    any(part in {"", ".", ".."} for part in name.split("/")) or
                    name in names or entry.is_dir() or
                    (entry.external_attr >> 16) & 0o170000 == 0o120000):
                raise UnsafeDocument("FreeCAD archive has an unsafe entry path or type")
            names.add(name)
            total += entry.file_size
            if entry.file_size > MAX_ENTRY or total > MAX_EXPANDED:
                raise UnsafeDocument("FreeCAD document expansion exceeds the limit")
            if entry.compress_size and entry.file_size / entry.compress_size > 500:
                raise UnsafeDocument("FreeCAD archive compression ratio exceeds the limit")
            lower = name.lower()
            allowed_entry = (name == "Document.xml" or
                             name == "StringHasher.Table.txt" or
                             bool(re.fullmatch(r"[A-Za-z0-9_]+\.(?:Shape|InternalShape|AddSubShape|SuppressedShape)(?:\.Map\.txt|\.brp)", name)))
            if not allowed_entry:
                raise UnsafeDocument("FreeCAD archive contains an unqualified entry")
        if "Document.xml" not in names:
            raise UnsafeDocument("FreeCAD archive lacks Document.xml")
        try:
            xml = archive.read("Document.xml")
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError) as error:
            raise UnsafeDocument("FreeCAD archive cannot be read safely") from error
        if len(xml) > 16 * 1024 * 1024:
            raise UnsafeDocument("FreeCAD document XML exceeds policy")
        try:
            decoded = xml.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise UnsafeDocument("FreeCAD document XML encoding is not qualified") from error
        declaration = re.match(r"\s*<\?xml\b([^?]*)\?>", decoded, re.I)
        if ("\x00" in decoded or "<!DOCTYPE" in decoded.upper() or
                "<!ENTITY" in decoded.upper() or
                (declaration and re.search(r"encoding\s*=\s*['\"](?!utf-8['\"])",
                                           declaration.group(1), re.I))):
            raise UnsafeDocument("FreeCAD document XML has unqualified active content or encoding")
        try:
            root = ET.fromstring(xml)
        except ET.ParseError as error:
            raise UnsafeDocument("FreeCAD document XML is invalid") from error
        object_types = []
        object_names = set()
        for element in root.iter("Object"):
            name = element.attrib.get("name")
            if name:
                object_names.add(name)
        for element in root.iter():
            if element.tag not in ALLOWED_XML_TAGS:
                raise UnsafeDocument("FreeCAD document has an unqualified XML structure")
            tag = element.tag.lower()
            attributes = {key.lower(): value for key, value in element.attrib.items()}
            if tag == "object" and "type" in attributes:
                kind = attributes["type"]
                if kind not in ALLOWED_TYPES or "python" in kind.lower():
                    raise UnsafeDocument(f"FreeCAD object type is not qualified: {kind[:80]}")
                object_types.append(kind)
            elif tag == "property":
                prop_name = attributes.get("name", "").lower()
                prop_type = attributes.get("type", "").lower()
                if attributes.get("type") not in ALLOWED_PROPERTIES or any(
                    marker in prop_name or marker in prop_type for marker in ACTIVE_MARKERS):
                    raise UnsafeDocument("FreeCAD document has an active property")
            # A saved expression can import or execute indirectly during recompute.
            if tag == "expressionengine" and (
                    attributes.get("count") != "0" or list(element)):
                raise UnsafeDocument("FreeCAD expressions are outside the passive subset")
            if tag == "extension":
                if attributes.get("type") not in {
                    "App::SuppressibleExtension", "Part::PreviewExtension",
                    "App::GeoFeatureGroupExtension", "Part::PrismExtension",
                    "Part::AttachExtension", "App::OriginGroupExtension"}:
                    raise UnsafeDocument("FreeCAD extension is not qualified")
            if tag == "geometry" and attributes.get("type") not in {
                    "Part::GeomLineSegment", "Part::GeomCircle"}:
                raise UnsafeDocument("FreeCAD sketch geometry is not qualified")
            if tag == "geoextension":
                if attributes.get("type") not in {
                    "Sketcher::SketchGeometryExtension", "Sketcher::ExternalGeometryExtension"}:
                    raise UnsafeDocument("FreeCAD geometry extension is not qualified")
                if attributes.get("type") == "Sketcher::ExternalGeometryExtension" and attributes.get("ref"):
                    raise UnsafeDocument("FreeCAD external geometry reference is not qualified")
            if tag in {"link", "linksub", "linksublist", "linklist"}:
                if any(key in attributes for key in ("doc", "document", "file", "url", "uri")):
                    raise UnsafeDocument("FreeCAD document has an external link")
                target = attributes.get("value", "")
                if target and target not in object_names:
                    raise UnsafeDocument("FreeCAD document link points outside the local object list")
            for key, value in attributes.items():
                if re.search(r"file://|(?:^|[/\\])\.\.([/\\]|$)", value, re.I) or (
                    key in {"href", "src", "path", "file", "filename", "url", "uri"} and
                    (value not in names or value.startswith("/") or
                     re.match(r"[A-Za-z]:[/\\]", value) or
                     re.search(r"(?:https?|ftp)://", value, re.I))):
                    raise UnsafeDocument("FreeCAD document has an external reference")
        if not object_types:
            raise UnsafeDocument("FreeCAD document contains no qualified objects")
        return {"objects": len(object_types), "types": sorted(set(object_types)),
                "expanded_bytes": total}
