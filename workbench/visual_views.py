"""Render bounded, single-color views of the printable STL for design review."""

import math
import struct
import zlib
from pathlib import Path

MAX_STL_BYTES = 32 * 1024 * 1024
MAX_FACETS = 120_000
MAX_RASTER_PIXELS = 24_000_000
WIDTH = 800
HEIGHT = 680
PANEL = WIDTH // 2
PANEL_HEIGHT = HEIGHT // 2


class RenderBudgetExceeded(ValueError):
    """The inspected solid needs its smaller preview mesh for visual review."""


def _unit(vector):
    length = math.sqrt(sum(value * value for value in vector))
    return tuple(value / length for value in vector)


def _cross(left, right):
    return (left[1] * right[2] - left[2] * right[1],
            left[2] * right[0] - left[0] * right[2],
            left[0] * right[1] - left[1] * right[0])


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def _triangles(data):
    count = struct.unpack_from('<I', data, 80)[0] if len(data) >= 84 else 0
    if len(data) == 84 + count * 50 and count:
        if count > MAX_FACETS:
            for offset in range(84, len(data), 50):
                coordinates = struct.unpack_from('<9f', data, offset + 12)
                if not all(math.isfinite(value) for value in coordinates):
                    raise ValueError('The model has invalid coordinates.')
            raise RenderBudgetExceeded('The model exceeds the detailed render budget.')
        for offset in range(84, len(data), 50):
            values = struct.unpack_from('<12f', data, offset)
            vertices = (values[3:6], values[6:9], values[9:12])
            if all(math.isfinite(value) for vertex in vertices for value in vertex):
                yield vertices
            else:
                raise ValueError('The model has invalid coordinates.')
        return
    if not data.lstrip().startswith(b'solid'):
        raise ValueError('The model is not a supported STL file.')
    vertices = []
    count = 0
    for line in data.splitlines():
        words = line.split()
        if len(words) == 4 and words[0].lower() == b'vertex':
            try:
                vertex = tuple(float(value) for value in words[1:])
            except ValueError as exc:
                raise ValueError('The model has invalid coordinates.') from exc
            if not all(math.isfinite(value) for value in vertex):
                raise ValueError('The model has invalid coordinates.')
            vertices.append(vertex)
            if len(vertices) == 3:
                count += 1
                if count <= MAX_FACETS:
                    yield tuple(vertices)
                vertices.clear()
    if count == 0 or vertices:
        raise ValueError('The model has no complete triangles.')
    if count > MAX_FACETS:
        raise RenderBudgetExceeded('The model exceeds the detailed render budget.')


def _chunk(kind, payload):
    return (struct.pack('>I', len(payload)) + kind + payload +
            struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff))


def _png(rgb):
    raw = b''.join(b'\0' + rgb[y * WIDTH * 3:(y + 1) * WIDTH * 3]
                   for y in range(HEIGHT))
    return (b'\x89PNG\r\n\x1a\n' +
            _chunk(b'IHDR', struct.pack('>IIBBBBB', WIDTH, HEIGHT, 8, 2, 0, 0, 0)) +
            _chunk(b'IDAT', zlib.compress(raw, 6)) + _chunk(b'IEND', b''))


def _render_panel(rgb, triangles, bounds, index, view, pixel_budget):
    column = index % 2
    row = index // 2
    toward = _unit(view)
    right = _unit(_cross((0, 0, 1), toward))
    up = _cross(toward, right)
    center = tuple((low + high) / 2 for low, high in bounds)
    corners = [(x, y, z) for x in (bounds[0][0], bounds[0][1])
               for y in (bounds[1][0], bounds[1][1])
               for z in (bounds[2][0], bounds[2][1])]
    extent_x = max(_dot(corner, right) for corner in corners) - min(_dot(corner, right) for corner in corners)
    extent_y = max(_dot(corner, up) for corner in corners) - min(_dot(corner, up) for corner in corners)
    if min(extent_x, extent_y) < 0 or max(extent_x, extent_y) <= 0:
        raise ValueError('The model has no visible extent.')
    scale = min(348 / max(extent_x, 1e-9), 278 / max(extent_y, 1e-9))
    ox = column * PANEL + PANEL / 2
    oy = row * PANEL_HEIGHT + PANEL_HEIGHT / 2 + 8
    zbuffer = [-math.inf] * (PANEL * PANEL_HEIGHT)
    light = _unit(tuple(toward[i] - 0.60 * right[i] + 1.10 * up[i] for i in range(3)))
    for triangle in triangles:
        vertices = []
        for vertex in triangle:
            relative = tuple(value - middle for value, middle in zip(vertex, center))
            vertices.append((ox + _dot(relative, right) * scale,
                             oy - _dot(relative, up) * scale,
                             _dot(relative, toward)))
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = vertices
        area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        if abs(area) < 1e-9:
            continue
        left = max(column * PANEL + 3, int(math.floor(min(ax, bx, cx))))
        right_edge = min((column + 1) * PANEL - 4, int(math.ceil(max(ax, bx, cx))))
        top = max(row * PANEL_HEIGHT + 3, int(math.floor(min(ay, by, cy))))
        bottom = min((row + 1) * PANEL_HEIGHT - 4, int(math.ceil(max(ay, by, cy))))
        if left > right_edge or top > bottom:
            continue
        pixel_budget[0] -= (right_edge - left + 1) * (bottom - top + 1)
        if pixel_budget[0] < 0:
            raise RenderBudgetExceeded('The model exceeds the raster render budget.')
        edge1 = tuple(b - a for a, b in zip(triangle[0], triangle[1]))
        edge2 = tuple(c - a for a, c in zip(triangle[0], triangle[2]))
        normal = _unit(_cross(edge1, edge2))
        shade = 0.48 + 0.52 * max(0, _dot(normal, light))
        color = (int(124 * shade), int(167 * shade), int(184 * shade))
        for y in range(top, bottom + 1):
            for x in range(left, right_edge + 1):
                px, py = x + 0.5, y + 0.5
                wa = ((by - cy) * (px - cx) + (cx - bx) * (py - cy)) / area
                wb = ((cy - ay) * (px - cx) + (ax - cx) * (py - cy)) / area
                wc = 1 - wa - wb
                if min(wa, wb, wc) < -1e-6:
                    continue
                depth = wa * az + wb * bz + wc * cz
                place = (y - row * PANEL_HEIGHT) * PANEL + x - column * PANEL
                if depth > zbuffer[place]:
                    zbuffer[place] = depth
                    offset = (y * WIDTH + x) * 3
                    rgb[offset:offset + 3] = bytes(color)


def _render(triangles):
    if not triangles:
        raise ValueError('The model has no triangles.')
    bounds = [(min(vertex[axis] for face in triangles for vertex in face),
               max(vertex[axis] for face in triangles for vertex in face))
              for axis in range(3)]
    rgb = bytearray((243, 246, 248) * (WIDTH * HEIGHT))
    pixel_budget = [MAX_RASTER_PIXELS]
    for index, view in enumerate(((0, -1, 0), (-1, 0, 0),
                                  (-1, -1, 0.7), (1, 1, 0.7))):
        _render_panel(rgb, triangles, bounds, index, view, pixel_budget)
    for y in range(HEIGHT):
        offset = (y * WIDTH + PANEL) * 3
        rgb[offset:offset + 3] = b'\xd9\xe0\xe4'
    row_start = PANEL_HEIGHT * WIDTH * 3
    for x in range(WIDTH):
        offset = row_start + x * 3
        rgb[offset:offset + 3] = b'\xd9\xe0\xe4'
    return _png(rgb)


def render_views(stl_path):
    """Return a four-view PNG from an STL. No network is used."""
    path = Path(stl_path)
    if not path.is_file():
        raise ValueError('The model is missing for visual review.')
    if path.stat().st_size > MAX_STL_BYTES:
        raise RenderBudgetExceeded('The model exceeds the STL render budget.')
    return _render(list(_triangles(path.read_bytes())))


def render_inspected_views(preview):
    """Render the worker's bounded preview of the same independently inspected solid."""
    if not isinstance(preview, dict):
        raise ValueError('The inspected model has no usable preview.')
    points = preview.get('points')
    faces = preview.get('faces')
    if not isinstance(points, list) or not isinstance(faces, list) or not 0 < len(points) <= 7500 or not 0 < len(faces) <= 2500:
        raise ValueError('The inspected model has no usable preview.')
    if any(not isinstance(point, list) or len(point) != 3 or any(
            not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
            for value in point) for point in points):
        raise ValueError('The inspected preview has invalid coordinates.')
    if any(not isinstance(face, list) or len(face) != 3 or any(
            not isinstance(index, int) or isinstance(index, bool) or index < 0 or index >= len(points)
            for index in face) for face in faces):
        raise ValueError('The inspected preview has invalid faces.')
    return _render([tuple(points[index] for index in face) for face in faces])
