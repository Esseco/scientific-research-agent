"""Exercise the binding CLI with isolated vaults and user homes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
NAME = "scientific-research-agent"


class InstallationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "codex"
        self.vault = self.root / "研究 notes"
        self.vault.mkdir()
        self.config = self.vault / NAME / "config.local.toml"
        self.index = self.vault / "projects" / "README.md"
        self.gateway = self.home / "skills" / NAME / "SKILL.md"
        self.connector = self.home / "skills/project-connect/SKILL.md"
        self.global_file = self.home / "AGENTS.md"

    def snapshot(self):
        return {p: p.read_bytes() if p.is_file() else None for p in self.root.rglob("*")}

    def cli(self, *args, ok=True, isolated=True):
        env = dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root),
                   CODEX_HOME=str(self.home), PYTHONUTF8="1")
        options = ["--codex-home", self.home] if isolated else []
        result = subprocess.run([sys.executable, "-X", "utf8", "-B", ROOT / "install.py",
                                 *options, *args], cwd=self.root, env=env, capture_output=True,
                                encoding="utf-8", timeout=15)
        if not ok:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertNotIn("Traceback", result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def bind(self, *args, **kwargs):
        return self.cli("--vault", self.vault, *args, **kwargs)

    def existing(self, folder="projects"):
        index = self.vault / folder / "README.md"
        index.parent.mkdir()
        (index.parent / "Study.md").write_text("# Study\n", encoding="utf8")
        index.write_text("| [Study](Study.md) | Sample | Demo |\n", encoding="utf8")
        return index

    def test_blank_preview_minimal_install_and_check(self):
        (self.vault / ".obsidian").mkdir()
        before = self.snapshot()
        self.bind("--dry-run")
        self.bind("--check", ok=False)
        self.assertEqual(before, self.snapshot())
        result = self.bind()
        self.assertEqual(result["record"], "manual")
        self.assertEqual(result["state"], "empty")
        self.assertEqual({p for p in self.vault.rglob("*") if p.is_file()}, {self.index, self.config})
        self.assertFalse(self.global_file.exists())
        self.assertIn((ROOT / "SKILL.md").as_posix(), self.gateway.read_text(encoding="utf8"))
        before = self.snapshot()
        self.assertEqual(self.bind()["changed"], [])
        self.assertEqual(self.cli("--check")["changed"], [])
        self.assertEqual(before, self.snapshot())
        self.index.write_text(self.index.read_text(encoding="utf8") + "| [Study](Study.md) | S | |\n",
                              encoding="utf8")
        (self.index.parent / "Study.md").write_text("# My first project", encoding="utf8")
        self.assertEqual(self.cli("--check")["state"], "ready")

    def test_auto_preserves_user_text_and_detects_drift(self):
        self.existing()
        self.home.mkdir()
        previous = b"\xef\xbb\xbf# Personal\r\n\r\n<!-- OMX:AGENTS:START -->\r\nKeep me\r\n"
        self.global_file.write_bytes(previous)
        self.gateway.parent.mkdir(parents=True)
        legacy = f"---\nname: {NAME}\ndescription: User\n---\nUse `{self.vault.as_posix()}`.\n".encode()
        self.gateway.write_bytes(legacy)
        self.bind("--record", "auto")
        self.assertTrue(self.gateway.read_bytes().startswith(legacy))
        self.assertEqual(self.global_file.read_bytes().count(b"OMX:AGENTS:START"), 1)
        self.assertEqual(self.global_file.read_bytes().count(b"$scientific-research-agent"), 1)
        self.assertNotIn("project-connect", self.global_file.read_text(encoding="utf-8-sig"))
        self.assertIn("--connect", self.connector.read_text(encoding="utf-8-sig"))
        self.assertEqual(self.cli("--check")["record"], "auto")
        self.global_file.write_bytes(previous)
        before = self.snapshot()
        self.cli("--check", ok=False)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.bind()["changed"], [self.global_file.resolve().as_posix()])
        self.bind("--record", "manual")
        self.assertEqual(self.global_file.read_bytes(), previous)
        self.assertEqual(self.cli("--check")["record"], "manual")

    def test_explicit_index_and_existing_config_take_priority(self):
        index = self.existing("Lab")
        self.bind("--projects-dir", "Lab")
        saved = self.config.read_bytes() + b"\n# custom settings\n"
        self.config.write_bytes(saved)
        paths = tomllib.loads(saved.decode())["paths"]
        self.assertEqual((self.config.parent / paths["notes_root"]).resolve(), index.parent)
        self.assertFalse(self.index.exists())
        self.assertEqual(self.bind()["changed"], [])
        self.bind("--projects-dir", "different", ok=False)
        self.assertEqual(self.config.read_bytes(), saved)

    def test_nonstandard_vault_is_bound_without_silent_writes(self):
        (self.vault / "my notes.md").write_text("Preserve", encoding="utf8")
        result = self.bind("--record", "auto")
        self.assertEqual((result["state"], result["record"]), ("unindexed", "manual"))
        self.assertFalse(self.global_file.exists())
        self.assertEqual(len(list(self.vault.rglob("*"))), 1)
        self.assertTrue(self.gateway.exists())
        self.cli("--check", ok=False)

    def test_check_warns_about_read_only_bindings_and_disconnected_drives(self):
        self.existing()
        self.bind()
        self.assertIn(".obsidian", " ".join(self.cli("--check")["warnings"]))
        (self.vault / ".obsidian").mkdir()
        offline = self.root / "disconnected"
        (self.index.parent / "Study.md").write_text(
            f'---\nworkspaces: ["{offline.as_posix()}"]\n---\n# Study\n', encoding="utf8")
        before = self.snapshot()
        report = self.cli("--check")
        self.assertIn("disconnected", " ".join(report["warnings"]))
        self.assertEqual(report["changed"], [])
        self.assertEqual(before, self.snapshot())
        offline.mkdir()
        self.assertFalse(self.cli("--check").get("warnings"))

    def test_invalid_index_or_external_folder_cannot_enable_writes(self):
        self.existing()
        self.index.write_text("| [Broken](missing.md) | X | |", encoding="utf8")
        before = self.snapshot()
        self.bind("--record", "auto", ok=False)
        self.bind("--projects-dir", "../escape", ok=False)
        self.assertEqual(before, self.snapshot())

    def test_refuse_unrelated_skill_before_touching_vault(self):
        self.gateway.parent.mkdir(parents=True)
        self.gateway.write_text("# Someone else's instructions", encoding="utf8")
        before = self.snapshot()
        self.bind(ok=False)
        self.assertEqual(before, self.snapshot())

    def test_normal_codex_discovery_uses_override_and_agent_skills(self):
        self.home.mkdir()
        override = self.home / "AGENTS.override.md"
        override.write_text("User policy\n", encoding="utf8")
        self.bind("--record", "auto", isolated=False)
        self.assertIn("$scientific-research-agent", override.read_text(encoding="utf8"))
        self.assertFalse(self.global_file.exists())
        self.assertTrue((self.root / ".agents" / "skills" / NAME / "SKILL.md").is_file())
        self.assertEqual(self.cli("--check", isolated=False)["changed"], [])

    def test_not_a_vault_or_private_repo(self):
        before = self.snapshot()
        self.cli("--vault", self.root / "absent", ok=False)
        self.cli("--vault", ROOT / "examples" / "demo-vault", ok=False)
        self.assertEqual(before, self.snapshot())

    def test_switching_override_does_not_leave_a_dormant_auto_rule(self):
        self.bind("--record", "auto")
        override = self.home / "AGENTS.override.md"
        override.write_bytes(b"Temporary user policy\n")
        self.cli("--check", ok=False)
        self.cli("--record", "manual")
        self.assertNotIn(b"$scientific-research-agent", self.global_file.read_bytes())
        self.assertEqual(override.read_bytes(), b"Temporary user policy\n")
        self.cli("--check")

    def test_invalid_or_oversize_global_instructions_leave_no_partial_install(self):
        self.home.mkdir()
        for content in (b"<!-- scientific-research-agent:start -->", b"x" * 32768):
            self.global_file.write_bytes(content)
            before = self.snapshot()
            self.bind("--record", "auto", ok=False)
            self.assertEqual(before, self.snapshot())

    def test_preserve_binding_when_another_vault_is_requested(self):
        self.bind("--record", "auto")
        other = self.root / "other"
        other.mkdir()
        before = self.snapshot()
        self.cli("--vault", other, ok=False)
        self.assertEqual(before, self.snapshot())

    def test_connector_is_separate_and_both_skills_use_the_same_vault(self):
        self.existing()
        self.bind()
        entry = self.connector.read_text(encoding="utf8")
        self.assertIn("name: project-connect", entry)
        self.assertIn(self.config.resolve().as_posix(), entry)
        self.assertIn((ROOT / "skills/project-connect/SKILL.md").as_posix(), entry)
        for option in ("--project", "--workspace", "--menu"):
            self.assertIn(option, entry)
        self.assertIn("Repeat --project", entry)
        ui = self.connector.parent / "agents/openai.yaml"
        self.assertIn("$project-connect", ui.read_text(encoding="utf8"))
        ui.write_text("interface: {}\n", encoding="utf8")
        self.assertEqual(self.bind()["changed"], [])
        self.assertEqual(ui.read_text(encoding="utf8"), "interface: {}\n")
        self.assertFalse(self.global_file.exists())

    def test_connector_name_collision_preserves_the_original_and_vault(self):
        self.connector.parent.mkdir(parents=True)
        self.connector.write_text("---\nname: project-connect\n---\nOld skill", encoding="utf8")
        before = self.snapshot()
        self.bind("--record", "auto", ok=False)
        self.assertEqual(self.snapshot(), before)

    def test_invalid_private_settings_are_not_overwritten(self):
        self.existing()
        self.config.parent.mkdir()
        for content in (b'paths = "not a table"', b'[paths]\nnotes_root = "../../elsewhere"'):
            self.config.write_bytes(content)
            before = self.snapshot()
            self.bind("--record", "auto", ok=False)
            self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
