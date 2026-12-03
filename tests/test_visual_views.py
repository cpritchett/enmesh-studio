import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from workbench.visual_views import (HEIGHT, PANEL, PANEL_HEIGHT, WIDTH, RenderBudgetExceeded,
                                    render_inspected_views, render_views)


class VisualViewTests(unittest.TestCase):
    def _pixels(self, png):
        self.assertTrue(png.startswith(b'\x89PNG\r\n\x1a\n'))
        offset = 8
        compressed = b''
        while offset < len(png):
            length = struct.unpack_from('>I', png, offset)[0]
            kind = png[offset + 4:offset + 8]
            payload = png[offset + 8:offset + 8 + length]
            if kind == b'IHDR':
                self.assertEqual(struct.unpack_from('>II', payload), (WIDTH, HEIGHT))
            if kind == b'IDAT':
                compressed += payload
            offset += 12 + length
        rows = zlib.decompress(compressed)
        return [rows[y * (WIDTH * 3 + 1) + 1:(y + 1) * (WIDTH * 3 + 1)]
                for y in range(HEIGHT)]

    def test_four_views_come_from_the_stl_and_are_repeatable(self):
        # An asymmetric wedge gives each camera a different silhouette.
        vertices = ((0, 0, 0), (40, 0, 0), (0, 17, 0), (0, 0, 23))
        faces = ((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3))
        data = bytearray(b'model' + b'\0' * 75)
        data.extend(struct.pack('<I', len(faces)))
        for face in faces:
            coordinates = [value for point in face for value in vertices[point]]
            data.extend(struct.pack('<12fH', 0, 0, 0, *coordinates, 0))
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / 'wedge.stl'
            file.write_bytes(data)
            image = render_views(file)
            self.assertEqual(image, render_views(file))
            rows = self._pixels(image)
        counts = []
        for panel in range(4):
            row, column = divmod(panel, 2)
            counts.append(sum(rows[y][x * 3:x * 3 + 3] != b'\xf3\xf6\xf8'
                              for y in range(row * PANEL_HEIGHT + 10, (row + 1) * PANEL_HEIGHT - 10)
                              for x in range(column * PANEL + 10, (column + 1) * PANEL - 10)))
        self.assertTrue(all(count > 1500 for count in counts), counts)
        self.assertGreaterEqual(len(set(counts)), 3)

    def test_ascii_stl_and_invalid_geometry(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / 'triangle.stl'
            file.write_text('solid triangle\n facet normal 0 0 1\n outer loop\n'
                            'vertex 0 0 0\nvertex 8 0 0\nvertex 0 8 8\n'
                            'endloop\n endfacet\nendsolid triangle\n')
            self.assertTrue(render_views(file).startswith(b'\x89PNG'))
            file.write_text('solid triangle\nvertex nan 0 0\nvertex 8 0 0\nvertex 0 8 8\n')
            with self.assertRaisesRegex(ValueError, 'invalid coordinates'):
                render_views(file)
            file.write_bytes(b'bad STL')
            with self.assertRaisesRegex(ValueError, 'supported STL'):
                render_views(file)

    def test_budget_uses_the_inspected_preview_and_rejects_corruption(self):
        points = [[0, 0, 0], [12, 0, 0], [0, 9, 0], [0, 0, 15]]
        faces = [[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]]
        preview = {'points': points, 'faces': faces}
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / 'tetrahedron.stl'
            data = bytearray(b'model' + b'\0' * 75)
            data.extend(struct.pack('<I', len(faces)))
            for face in faces:
                coordinates = [value for index in face for value in points[index]]
                data.extend(struct.pack('<12fH', 0, 0, 0, *coordinates, 0))
            file.write_bytes(data)
            with patch('workbench.visual_views.MAX_FACETS', 2):
                with self.assertRaises(RenderBudgetExceeded):
                    render_views(file)
            image = render_inspected_views(preview)
            rows = self._pixels(image)
            for panel in range(4):
                row, column = divmod(panel, 2)
                painted = sum(rows[y][x * 3:x * 3 + 3] != b'\xf3\xf6\xf8'
                              for y in range(row * PANEL_HEIGHT + 8, (row + 1) * PANEL_HEIGHT - 8)
                              for x in range(column * PANEL + 8, (column + 1) * PANEL - 8))
                self.assertGreater(painted, 1000)
            struct.pack_into('<f', data, 84 + 12 + 50 * 3, float('nan'))
            file.write_bytes(data)
            with patch('workbench.visual_views.MAX_FACETS', 2):
                with self.assertRaisesRegex(ValueError, 'invalid coordinates'):
                    render_views(file)
        preview['points'][0][0] = float('nan')
        with self.assertRaisesRegex(ValueError, 'invalid coordinates'):
            render_inspected_views(preview)


if __name__ == '__main__':
    unittest.main()
