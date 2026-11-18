"""The Windows install / uninstall scripts (desktop/install_windows.ps1, uninstall_windows.ps1).

Every script must parse. Where PowerShell 7 (``pwsh``) is installed, the file side of
installing and uninstalling also runs end to end in a temporary folder: the registry and
shortcut steps are Windows-only and switched off elsewhere, so on Linux/macOS these tests
check the copy, the marker, the dry run, the removal and the safety refusals.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DESKTOP = REPO / "desktop"
PWSH = shutil.which("pwsh") or (
    "/opt/pwsh/pwsh" if Path("/opt/pwsh/pwsh").exists() else None
)
SCRIPTS = ("build_windows.ps1", "install_windows.ps1", "uninstall_windows.ps1")
# pyre's one version number: the Cargo workspace's, which maturin hands to Python.
VERSION = re.search(
    r'^\s*version\s*=\s*"([^"]+)"', (REPO / "Cargo.toml").read_text(), re.MULTILINE
).group(1)


def _pwsh(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    assert PWSH is not None
    return subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", *args],
        capture_output=True, text=True, timeout=120, env={**os.environ, **(env or {})},
    )


class TestScriptText(unittest.TestCase):
    """What the scripts promise, checked as text (runs everywhere)."""

    def test_uninstaller_scope(self):
        text = (DESKTOP / "uninstall_windows.ps1").read_text(encoding="utf-8")
        for part in ("CurrentVersion\\Uninstall\\Freyja", "freyja-install.json", "[switch]$DryRun",
                     "[switch]$RemoveSettings", "[switch]$Yes", "Your projects are kept",
                     '"recent.json", "webview", "logs"'):
            self.assertIn(part, text)
        # The legacy database and projects are never in the list of things it removes.
        self.assertNotIn("workbench.db", text)
        self.assertNotIn("Freyja Projects\"", text)

    def test_installer_registers_the_uninstaller(self):
        text = (DESKTOP / "install_windows.ps1").read_text(encoding="utf-8")
        for part in ("UninstallString", "QuietUninstallString", "DisplayIcon", "InstallLocation",
                     "EstimatedSize", "NoModify", "Uninstall Freyja.cmd", "-DryRun -Yes",
                     "WScript.Shell", 'GetFolderPath("Desktop")', 'GetFolderPath("Programs")',
                     '"$Installed,0"', "Freyja.lnk", "Programs\\Freyja"):
            self.assertIn(part, text)
        build = (DESKTOP / "build_windows.ps1").read_text(encoding="utf-8")
        self.assertIn('"install_windows.ps1"', build)

    def test_cmd_launchers(self):
        uninstall = (DESKTOP / "uninstall.cmd").read_bytes()
        install = (DESKTOP / "install.cmd").read_bytes()
        for data in (uninstall, install):
            self.assertIn(b"\r\n", data)  # Windows line endings
        # The folder holding uninstall.cmd is deleted while it runs: the call and the exit
        # must be on one line, read before PowerShell starts.
        self.assertIn(b'uninstall_windows.ps1" %* & exit /b', uninstall)
        self.assertIn(b"install_windows.ps1", install)


@unittest.skipIf(PWSH is None, "PowerShell 7 (pwsh) is not installed")
class TestScriptsRun(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.source = self.tmp / "dist" / "Freyja"
        (self.source / "_internal").mkdir(parents=True)
        (self.source / "Freyja.exe").write_bytes(b"MZ fake exe")
        (self.source / "_internal" / "lib.dat").write_bytes(b"x" * 2048)
        self.target = self.tmp / "Programs" / "Freyja"
        self.settings = self.tmp / "home" / ".freyja"
        self.env = {"FREYJA_HOME": str(self.settings)}

    def _install(self) -> subprocess.CompletedProcess:
        return _pwsh("-File", str(DESKTOP / "install_windows.ps1"),
                     "-SourceDir", str(self.source), "-InstallDir", str(self.target), env=self.env)

    def _uninstall(self, *flags: str, install_dir: Path | None = None) -> subprocess.CompletedProcess:
        return _pwsh("-File", str(DESKTOP / "uninstall_windows.ps1"),
                     "-InstallDir", str(install_dir or self.target), *flags, env=self.env)

    def test_every_script_parses(self):
        for name in SCRIPTS:
            command = (
                "$errors = $null; "
                f"[System.Management.Automation.Language.Parser]::ParseFile('{DESKTOP / name}', "
                "[ref]$null, [ref]$errors) | Out-Null; "
                "$errors | ForEach-Object { $_.ToString() }; exit $errors.Count"
            )
            result = _pwsh("-Command", command)
            self.assertEqual(result.returncode, 0, f"{name}: {result.stdout}{result.stderr}")

    def test_install_then_uninstall(self):
        result = self._install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ("Freyja.exe", "_internal/lib.dat", "uninstall_windows.ps1",
                     "Uninstall Freyja.cmd", "freyja-install.json"):
            self.assertTrue((self.target / name).exists(), name)
        marker = json.loads((self.target / "freyja-install.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(marker["name"], "Freyja Pricing Workbench")
        # Settings > Apps shows the package version, not the 0.0.0 fallback.
        self.assertEqual(marker["version"], VERSION)
        self.assertNotEqual(VERSION, "0.0.0")
        # The install ends with the uninstaller's dry run, which found the folder.
        self.assertIn("Dry run: nothing removed.", result.stdout)
        self.assertIn(f"the app folder {self.target}", result.stdout)

        dry = self._uninstall("-DryRun", "-Yes")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertTrue((self.target / "Freyja.exe").exists())

        gone = self._uninstall("-Yes")
        self.assertEqual(gone.returncode, 0, gone.stdout + gone.stderr)
        self.assertIn("Freyja has been uninstalled.", gone.stdout)
        self.assertFalse(self.target.exists())

        again = self._uninstall("-Yes")
        self.assertEqual(again.returncode, 0)
        self.assertIn("nothing to remove", again.stdout)

    def test_reinstall_replaces_an_earlier_install(self):
        self.assertEqual(self._install().returncode, 0)
        (self.target / "stale.txt").write_text("from the old version")
        self.assertEqual(self._install().returncode, 0)
        self.assertFalse((self.target / "stale.txt").exists())

    def test_uninstall_refuses_a_folder_that_is_not_freyja(self):
        other = self.tmp / "Important"
        other.mkdir()
        (other / "keep.txt").write_text("not Freyja")
        result = self._uninstall("-Yes", install_dir=other)
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not look like a Freyja install", result.stdout)
        self.assertTrue((other / "keep.txt").exists())

    def test_install_refuses_to_replace_a_folder_that_is_not_freyja(self):
        self.target.mkdir(parents=True)
        (self.target / "keep.txt").write_text("not Freyja")
        result = self._install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not a Freyja install", result.stdout + result.stderr)
        self.assertTrue((self.target / "keep.txt").exists())

    def test_remove_settings_keeps_projects_and_the_legacy_database(self):
        self.assertEqual(self._install().returncode, 0)
        (self.settings / "webview").mkdir(parents=True)
        (self.settings / "logs").mkdir()
        (self.settings / "recent.json").write_text("[]")
        (self.settings / "workbench.db").write_bytes(b"legacy")
        projects = self.tmp / "home" / "Documents" / "Freyja Projects" / "Acme.freyja"
        projects.mkdir(parents=True)
        (projects / "project.db").write_bytes(b"sqlite")

        kept = self._uninstall("-Yes")
        self.assertEqual(kept.returncode, 0)
        self.assertTrue((self.settings / "recent.json").exists())  # kept without the switch

        self.assertEqual(self._install().returncode, 0)
        result = self._uninstall("-Yes", "-RemoveSettings")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ("recent.json", "webview", "logs"):
            self.assertFalse((self.settings / name).exists(), name)
        self.assertTrue((self.settings / "workbench.db").exists())
        self.assertTrue((projects / "project.db").exists())


if __name__ == "__main__":
    unittest.main()
