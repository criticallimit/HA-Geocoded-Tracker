"""Installer recovery against real temporary directories."""

import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "installer", ROOT / "geocoded_tracker/rootfs/install_companion.py"
)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        shutil.copytree(
            ROOT / "geocoded_tracker/rootfs/component/geocoded_tracker", self.source
        )
        self.components = self.root / "components"
        self.target = self.components / "geocoded_tracker"
        self.backup = self.components / ".geocoded_tracker.previous"
        self.pending = self.root / "pending"

    def test_first_install_and_identical_restart(self):
        self.assertTrue(installer.install(self.source, self.components, self.pending))
        self.assertTrue((self.target / "brand/icon.png").is_file())
        self.assertTrue((self.target / "brand/logo.png").is_file())
        self.assertTrue((self.target / "brand/dark_icon.png").is_file())
        self.assertTrue((self.target / "brand/dark_logo.png").is_file())
        self.pending.unlink()
        # Core's generated caches must not trigger reinstallation/restart.
        (self.target / "__pycache__").mkdir(exist_ok=True)
        (self.target / "__pycache__/sensor.pyc").write_bytes(b"cache")
        self.assertFalse(installer.install(self.source, self.components, self.pending))
        self.assertFalse(self.pending.exists())

    def test_interrupted_swap_recovers_backup(self):
        self.components.mkdir()
        shutil.copytree(self.source, self.backup)
        self.assertFalse(installer.install(self.source, self.components, self.pending))
        self.assertTrue((self.target / "manifest.json").exists())
        self.assertFalse(self.backup.exists())

    def test_bad_bundle_does_not_touch_installed_files(self):
        installer.install(self.source, self.components, self.pending)
        before = installer.files(self.target)
        (self.source / "sensor.py").write_text("def invalid(")
        with self.assertRaises(SyntaxError):
            installer.install(self.source, self.components, self.pending)
        self.assertEqual(installer.files(self.target), before)

    def test_failed_final_rename_restores_existing_component(self):
        installer.install(self.source, self.components, self.pending)
        before = installer.files(self.target)
        with (self.source / "sensor.py").open("a") as file:
            file.write("\n# Changed source without a version bump\n")
        original = Path.rename

        def rename(path, destination):
            if path.name == ".geocoded_tracker.new":
                raise OSError("Simulated final swap failure")
            return original(path, destination)

        with patch.object(Path, "rename", rename), self.assertRaises(OSError):
            installer.install(self.source, self.components, self.pending)
        self.assertEqual(installer.files(self.target), before)

    def test_changed_contents_record_restart_before_swap(self):
        installer.install(self.source, self.components, self.pending)
        self.pending.unlink()
        with (self.source / "sensor.py").open("a") as file:
            file.write("\n# Changed contents\n")
        original = Path.rename

        def rename(path, destination):
            if path == self.target:
                self.assertTrue(self.pending.exists())
            return original(path, destination)

        with patch.object(Path, "rename", rename):
            self.assertTrue(
                installer.install(self.source, self.components, self.pending)
            )
