"""Managed profile and HTTP checks with synthetic Orca settings."""

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench.profile_store import ProfileStore, _atomic_json
from workbench.web import JobStore, LocalServer


class FakeCatalog:
    def __init__(self, root):
        self.root = root

    def machines(self):
        return ["Sample printer 0.4 nozzle"]

    def choices(self, machine):
        if machine != "Sample printer 0.4 nozzle":
            raise ValueError("Unknown machine")
        return {"processes": ["Normal 0.20"], "filaments": ["PLA"],
                "default_process": "Normal 0.20", "default_filament": "PLA"}

    def resolve(self, kind, name, machine):
        if kind == "machine" and name != machine:
            raise ValueError("Wrong machine")
        if kind != "machine" and name not in self.choices(machine)["processes" if kind == "process" else "filaments"]:
            raise ValueError("The preset is incompatible with this machine")
        return {"name": name, "type": kind}

    def resolve_custom(self, kind, data, machine, *, selected_machine=None):
        return {**data, "type": kind}


class ProfileStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.legacy = {"id": "existing", "name": "Existing profile"}
        for kind in ("machine", "process", "filament"):
            path = self.root / f"legacy-{kind}.json"
            path.write_text(json.dumps({"name": kind}), encoding="utf-8")
            self.legacy[kind] = str(path)
        self.catalog = patch("workbench.profile_store.OrcaCatalog", FakeCatalog)
        self.catalog.start()
        self.addCleanup(self.catalog.stop)

    def test_managed_profile_survives_restart_and_preserves_legacy(self):
        profiles = {"existing": self.legacy.copy()}
        store = ProfileStore(self.root, profiles, self.root, "2.5.3")
        saved = store.save({"name": "My printer", "machine": "Sample printer 0.4 nozzle",
                            "process": "Normal 0.20", "filament": "PLA", "default": True})
        self.assertEqual(store.list()["default_id"], saved["id"])
        self.assertEqual(store.list()["profiles"][0]["name"], "Existing profile")
        self.assertEqual(json.loads(Path(profiles[saved["id"]]["machine"]).read_text())["name"],
                         "Sample printer 0.4 nozzle")
        manifest = json.loads((self.root / "managed-profiles" / "manifest.json").read_text())
        self.assertEqual(manifest["profiles"][0]["provenance"]["catalog_version"], "2.5.3")
        self.assertEqual(manifest["profiles"][0]["provenance"]["selections"]["filament"], "PLA")
        self.assertEqual(profiles[saved["id"]]["provenance"]["catalog_version"], "2.5.3")
        restarted = {"existing": self.legacy.copy()}
        after = ProfileStore(self.root, restarted, self.root, "2.5.3")
        self.assertEqual(after.list()["default_id"], saved["id"])
        self.assertEqual(set(restarted), {"existing", saved["id"]})
        self.assertEqual(after.set_default("existing"), {"default_id": "existing"})
        self.assertEqual(json.loads(after.manifest_path.read_text())["profiles"][0]["provenance"]["catalog_version"], "2.5.3")
        self.assertEqual(ProfileStore(self.root, {"existing": self.legacy.copy()}, self.root).default_id, "existing")
        second = after.save({"name": "PETG", "machine": "Sample printer 0.4 nozzle",
                             "process": "Normal 0.20", "filament": "PLA"})
        after.set_default(second["id"])
        again = ProfileStore(self.root, {"existing": self.legacy.copy()}, self.root, "newer-version")
        self.assertEqual(again.default_id, second["id"])
        self.assertEqual(again.profiles[saved["id"]]["provenance"]["catalog_version"], "2.5.3")
        self.assertEqual(again.list()["profiles"][1]["selections"]["filament"], "PLA")

    def test_import_rejects_postprocess_and_bad_selection_without_publishing(self):
        profiles = {"existing": self.legacy.copy()}
        store = ProfileStore(self.root, profiles, self.root)
        base = {"name": "Imported", "machine": {"name": "Sample printer 0.4 nozzle"},
                "process": {"name": "Normal 0.20"}, "filament": {"name": "PLA"}}
        harmful = {**base, "machine": {"name": "Sample printer 0.4 nozzle", "post_process": ["touch /tmp/x"]}}
        with self.assertRaisesRegex(ValueError, "postprocessing"):
            store.save(harmful)
        with self.assertRaisesRegex(ValueError, "incompatible"):
            store.save({"name": "Bad", "machine": "Sample printer 0.4 nozzle",
                        "process": "Wrong", "filament": "PLA"})
        self.assertEqual(list(profiles), ["existing"])
        self.assertFalse(store.manifest_path.exists())

    def test_first_custom_profile_becomes_default(self):
        store = ProfileStore(self.root, {}, self.root)
        saved = store.save({"name": "Custom machine", "machine": {"name": "Custom machine"},
                            "process": {"name": "Custom process"}, "filament": {"name": "Custom filament"}})
        self.assertEqual(store.default_id, saved["id"])

    def test_custom_import_without_stock_catalog(self):
        # The real index accepts a missing catalog for standalone custom exports.
        from workbench.orca_catalog import OrcaCatalog
        with patch("workbench.profile_store.OrcaCatalog", OrcaCatalog):
            store = ProfileStore(self.root, {}, None)
            saved = store.save({"name": "Imported",
                                "machine": {"name": "My printer", "printable_area": ["0x0", "100x100"],
                                            "nozzle_diameter": ["0.4"]},
                                "process": {"name": "My process", "layer_height": "0.2"},
                                "filament": {"name": "My PLA", "filament_type": ["PLA"],
                                             "nozzle_temperature": ["210"]}})
            self.assertEqual(store.default_id, saved["id"])
            self.assertEqual(store.list()["catalog_available"], False)

    def test_custom_child_presets_use_the_machine_parent_for_lookup(self):
        store = ProfileStore(self.root, {}, self.root)
        with patch.object(store.catalog, "resolve_custom", wraps=store.catalog.resolve_custom) as resolver:
            machine = {"name": "Tuned machine", "inherits": "Sample printer 0.4 nozzle"}
            # The fake catalog observes the lookup names without loading stock data.
            store.save({"name": "Tuned", "machine": machine,
                        "process": {"name": "Tuned process"}, "filament": {"name": "Tuned PLA"}})
        self.assertEqual([call.args[2] for call in resolver.call_args_list],
                         ["Tuned machine", "Sample printer 0.4 nozzle", "Sample printer 0.4 nozzle"])

    def test_custom_machine_can_use_stock_process_and_filament(self):
        store = ProfileStore(self.root, {}, self.root)
        custom = {"name": "Tuned machine", "inherits": "Sample printer 0.4 nozzle"}
        saved = store.save({"name": "Tuned", "machine": custom,
                            "process": "Normal 0.20", "filament": "PLA"})
        self.assertEqual(store.list()["profiles"][0]["selections"]["machine"], "Tuned machine")
        self.assertEqual(store.profiles[saved["id"]]["provenance"]["selections"]["process"], "Normal 0.20")
        with self.assertRaisesRegex(ValueError, "incompatible"):
            store.save({"name": "Bad", "machine": custom, "process": "Wrong", "filament": "PLA"})

    def test_failed_manifest_write_keeps_previous_default_and_profiles(self):
        store = ProfileStore(self.root, {"existing": self.legacy.copy()}, self.root)
        original = _atomic_json

        def fail_manifest(path, value):
            if path == store.manifest_path:
                raise OSError("disk full")
            return original(path, value)

        with patch("workbench.profile_store._atomic_json", side_effect=fail_manifest):
            with self.assertRaisesRegex(OSError, "disk full"):
                store.save({"name": "Unpublished", "machine": "Sample printer 0.4 nozzle",
                            "process": "Normal 0.20", "filament": "PLA", "default": True})
        self.assertEqual(store.list()["default_id"], "existing")
        self.assertEqual(len(store.list()["profiles"]), 1)
        self.assertEqual(list(store.directory.glob("preset-*")), [])


class ProfileApiTests(ProfileStoreTests):
    def setUp(self):
        super().setUp()
        self.store = JobStore(self.root / "jobs", {"existing": self.legacy.copy()}, "freecad", "orca",
                              self.root, "2.5.3")
        self.server = LocalServer(("127.0.0.1", 0), self.store)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.store.close)

    def request(self, method, path, data=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        host = f"127.0.0.1:{self.server.server_port}"
        headers = {"Host": host}
        if method == "POST":
            headers.update({"Origin": f"http://{host}", "Content-Type": "application/json"})
        conn.request(method, path, body=json.dumps(data) if data is not None else None, headers=headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def test_profile_routes_save_and_set_default(self):
        self.assertEqual(self.request("GET", "/api/settings/presets")[1]["machines"],
                         ["Sample printer 0.4 nozzle"])
        self.assertEqual(self.request("GET", "/api/settings/presets?machine=Sample%20printer%200.4%20nozzle")[1]
                         ["default_process"], "Normal 0.20")
        status, result = self.request("POST", "/api/settings/profiles", {"name": "PLA profile",
                                      "machine": "Sample printer 0.4 nozzle", "process": "Normal 0.20",
                                      "filament": "PLA"})
        self.assertEqual(status, 201)
        self.assertEqual(self.request("GET", "/api/profiles")[1][-1]["id"], result["id"])
        self.assertEqual(self.request("POST", "/api/settings/profiles/default", {"id": result["id"]}),
                         (200, {"default_id": result["id"]}))
        self.assertEqual(self.request("GET", "/api/settings/profiles")[1]["default_id"], result["id"])
        self.assertEqual(self.request("POST", "/api/settings/profiles/default", {"id": "missing"})[0], 400)

    def test_viewer_cannot_change_profiles(self):
        class ViewerAuth:
            def role(self, cookie):
                return "viewer"

        self.server.auth = ViewerAuth()
        self.assertEqual(self.request("GET", "/api/settings/profiles")[0], 403)
        self.assertEqual(self.request("GET", "/api/settings/presets")[0], 403)
        self.assertEqual(self.request("POST", "/api/settings/profiles", {"name": "Disallowed"})[0], 403)
        self.assertEqual(self.request("POST", "/api/settings/profiles/default", {"id": "existing"})[0], 403)
        self.assertEqual(self.request("GET", "/api/profiles")[0], 200)

    def test_job_freezes_profile_and_provenance_before_another_profile_is_saved(self):
        request = {"name": "PLA profile", "machine": "Sample printer 0.4 nozzle",
                   "process": "Normal 0.20", "filament": "PLA"}
        first = self.store.profile_settings.save(request)
        with patch.object(self.store.executor, "submit"):
            job = self.store.create("part.FCStd", b"model", first["id"])
            self.store.profile_settings.save({**request, "name": "Another profile"})
        frozen = json.loads((self.store.job_path(job["id"]) / "profile.json").read_text())
        self.assertEqual(frozen["provenance"]["catalog_version"], "2.5.3")
        self.assertEqual(frozen["provenance"]["selections"]["machine"], request["machine"])
        self.assertEqual(Path(frozen["machine"]).read_text(),
                         (self.root / "jobs" / "managed-profiles" / first["id"] / "machine.json").read_text())
