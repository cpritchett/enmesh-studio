import json
import tempfile
import unittest
from pathlib import Path

from workbench.orca_catalog import OrcaCatalog


class OrcaCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.vendor = self.root / "Example"
        for kind in ("machine", "process", "filament"):
            (self.vendor / kind).mkdir(parents=True)
        rows = {
            "machine_list": ["base", "Start code", "Example Mini 0.4 nozzle"],
            "process_list": ["process base", "0.20mm Standard", "Other printer process"],
            "filament_list": ["filament base", "Generic PLA", "Other printer filament"],
        }
        self._write(self.root / "Example.json", {
            key: [{"name": name, "sub_path": f"{key.removesuffix('_list')}/{name}.json"} for name in names]
            for key, names in rows.items()
        })
        self._write(self.vendor / "machine/base.json", {"name": "base", "nozzle_diameter": ["0.4"]})
        self._write(self.vendor / "machine/Start code.json", {"name": "Start code", "machine_start_gcode": "G28"})
        self._write(self.vendor / "machine/Example Mini 0.4 nozzle.json", {
            "name": "Example Mini 0.4 nozzle", "type": "machine", "instantiation": "true",
            "printer_model": "Example Mini", "inherits": "base", "include": ["Start code"],
            "default_print_profile": "0.20mm Standard", "default_filament_profile": ["Generic PLA"],
        })
        self._write(self.vendor / "process/process base.json", {"name": "process base", "layer_height": "0.20"})
        self._write(self.vendor / "process/0.20mm Standard.json", {
            "name": "0.20mm Standard", "instantiation": "true", "inherits": "process base",
            "compatible_printers": ["Example Mini 0.4 nozzle"]})
        self._write(self.vendor / "process/Other printer process.json", {
            "name": "Other printer process", "instantiation": "true", "compatible_printers": ["Other"]})
        self._write(self.vendor / "filament/filament base.json", {"name": "filament base", "temperature": ["210"]})
        self._write(self.vendor / "filament/Generic PLA.json", {
            "name": "Generic PLA", "instantiation": "true", "inherits": "filament base",
            "compatible_printers": ["Example Mini 0.4 nozzle"]})
        self._write(self.vendor / "filament/Other printer filament.json", {
            "name": "Other printer filament", "instantiation": "true", "compatible_printers": ["Other"]})

    @staticmethod
    def _write(path, content):
        path.write_text(json.dumps(content), encoding="utf-8")

    def test_select_and_resolve_complete_presets(self):
        catalog = OrcaCatalog(self.root)
        machine = "Example Mini 0.4 nozzle"
        self.assertEqual(catalog.machines(), [machine])
        self.assertEqual(catalog.choices(machine), {
            "processes": ["0.20mm Standard"], "filaments": ["Generic PLA"],
            "default_process": "0.20mm Standard", "default_filament": "Generic PLA"})
        resolved = catalog.resolve("machine", machine, machine)
        self.assertEqual(resolved["nozzle_diameter"], ["0.4"])
        self.assertEqual(resolved["machine_start_gcode"], "G28")
        self.assertNotIn("inherits", resolved)
        self.assertNotIn("include", resolved)
        self.assertEqual(catalog.resolve("process", "0.20mm Standard", machine)["layer_height"], "0.20")
        self.assertEqual(catalog.resolve("filament", "Generic PLA", machine)["temperature"], ["210"])
        with self.assertRaisesRegex(ValueError, "incompatible"):
            catalog.resolve("filament", "Other printer filament", machine)

    def test_custom_inheritance_and_rejected_fields(self):
        catalog = OrcaCatalog(self.root)
        machine = "Example Mini 0.4 nozzle"
        resolved = catalog.resolve_custom("machine", {
            "name": "My Mini", "inherits": machine, "machine_start_gcode": "G28 X",
        }, machine)
        self.assertEqual(resolved["machine_start_gcode"], "G28 X")
        with self.assertRaisesRegex(ValueError, "unsupported field"):
            catalog.resolve_custom("machine", {"name": "bad", "post_process": "echo bad"}, machine)
        custom_machine = catalog.resolve_custom("machine", {"name": "My private machine", "inherits": machine}, "My private machine")
        self.assertEqual(custom_machine["nozzle_diameter"], ["0.4"])
        self.assertEqual(OrcaCatalog(None).resolve_custom("filament", {"name": "Local PLA", "filament_type": ["PLA"], "nozzle_temperature": ["205"]}, "Custom")["nozzle_temperature"], ["205"])
        with self.assertRaisesRegex(ValueError, "installed machine"):
            catalog.resolve_custom("machine", {"name": "bad", "inherits": "missing"}, "Custom")
        with self.assertRaisesRegex(ValueError, "cycle"):
            catalog.resolve_custom("machine", {"name": "bad", "inherits": "bad"}, machine)
        clean = catalog.resolve_custom("process", {"name": "Custom process", "inherits": "0.20mm Standard", "filename_format": "../escape", "post_process": []}, machine)
        self.assertNotIn("filename_format", clean)
        self.assertNotIn("post_process", clean)
        with self.assertRaisesRegex(ValueError, "incompatible"):
            catalog.resolve_custom("filament", {"name": "Other", "inherits": "Generic PLA", "compatible_printers": ["Elsewhere"]}, machine)
        with self.assertRaisesRegex(ValueError, "required settings"):
            OrcaCatalog(None).resolve_custom("machine", {"name": "No geometry"}, "Custom")
        with self.assertRaisesRegex(ValueError, "inheritance must be"):
            catalog.resolve_custom("machine", {"name": "bad", "inherits": []}, machine)
        with self.assertRaisesRegex(ValueError, "compatibility must list"):
            catalog.resolve_custom("filament", {"name": "bad", "compatible_printers": [{}]}, machine)
        with self.assertRaisesRegex(ValueError, "size limit"):
            catalog.resolve_custom("machine", {"name": "huge", "machine_start_gcode": "X" * 2_000_001}, machine)

    def test_manifest_path_is_confined(self):
        self._write(self.root / "Example.json", {"machine_list": [{"name": "escape", "sub_path": "../../secret.json"}]})
        with self.assertRaisesRegex(ValueError, "outside"):
            OrcaCatalog(self.root)


if __name__ == "__main__":
    unittest.main()
