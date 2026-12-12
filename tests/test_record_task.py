"""Current-task recording uses only temporary Markdown and an existing artifact."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import codex_incremental as archive
from scripts import record_task as task


class TaskNotesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / "vault"
        (self.vault / ".obsidian").mkdir(parents=True)
        self.config = self.vault / "s" / "config.local.toml"
        self.config.parent.mkdir()
        self.config.write_text('[paths]\nvault_root=".."\nnotes_root="../projects"\nstate_dir="state"\n',
                               encoding="utf8")
        self.state = self.config.parent / "state"
        self.projects = self.vault / "projects"
        for name, logs in (("Study", "日志"), ("Tool", "logs")):
            base = self.projects / name
            (base / logs).mkdir(parents=True)
            data = self.root / name
            data.mkdir()
            (data / "result.csv").write_text("result", encoding="utf8")
            (base / "Overview.md").write_text(
                f'---\nworkspaces:\n  - "{data.as_posix()}"\n---\n# {name}\n', encoding="utf8")
        (self.projects / "README.md").write_text(
            "| [Study](Study/Overview.md) | Cell | | \n| [Tool](Tool/Overview.md) | Library | |\n",
            encoding="utf8")
        self.log = self.projects / "Study/日志/2026-06-18.md"
        self.artifact = self.root / "Study/result.csv"

    def run_task(self, **kwargs):
        args = dict(config=self.config, project="Cell", artifact=self.artifact, day="2026-06-18",
                    title="Round 2", fact="Verified 12 rows.", write=True)
        return task.record(**{**args, **kwargs})

    def test_preview_writes_nothing_then_one_task_replays_once(self):
        self.assertEqual(self.run_task(write=False)["status"], "would_record")
        self.assertFalse(self.log.exists())
        self.assertFalse(self.state.exists())
        self.assertEqual(self.run_task()["status"], "recorded")
        first = self.log.read_bytes()
        self.assertEqual(self.run_task(project="Study")["status"], "unchanged")
        self.assertEqual(first, self.log.read_bytes())
        self.assertIn(self.artifact.as_posix(), first.decode())
        self.assertEqual(first.count(b"## Round 2"), 1)
        self.assertFalse(list(self.state.glob("*.json*")))
        self.assertFalse(list(self.state.glob("*.pending")))

    def test_conflicting_evidence_missing_log_or_unregistered_project_cannot_write(self):
        for bad in (dict(project="Library"), dict(project="Other"), dict(artifact=self.config),
                    dict(artifact=self.root / "Study"), dict(artifact=self.root / "missing"),
                    dict(fact=""), dict(title="new\n## Extra"), dict(day="../escape"),
                    dict(run="x`\n"), dict(fact="test\n## Override")):
            with self.subTest(bad=bad), self.assertRaises((ValueError, OSError)):
                self.run_task(**bad)
        (self.projects / "Study" / "logs").mkdir()
        with self.assertRaises(ValueError):
            self.run_task()
        self.assertFalse(self.log.exists())
        self.assertFalse(list(self.projects.rglob("2026-06-18.md")))

    def test_replays_do_not_silently_change_user_edits_or_merge_independent_runs(self):
        self.run_task()
        self.log.write_bytes(self.log.read_bytes().replace(b"12 rows", b"13 rows"))
        edited = self.log.read_bytes()
        with self.assertRaises(ValueError):
            self.run_task()
        self.assertEqual(self.log.read_bytes(), edited)
        self.assertEqual(self.run_task(run="rerun-2", fact="Checked 15 rows.")["status"], "recorded")
        self.assertTrue(self.log.read_bytes().startswith(edited))

    def test_other_language_and_no_rename_of_existing_log(self):
        file = self.projects / "Tool/logs/2026-06-18.md"
        original = b"\xef\xbb\xbf# Tool\r\n\r\nMy own notes.\r\n"
        file.write_bytes(original)
        self.run_task(project="Library", artifact=self.root / "Tool/result.csv")
        result = file.read_bytes()
        self.assertTrue(result.startswith(original))
        self.assertNotIn(b"\n", result.replace(b"\r\n", b""))
        self.assertFalse(self.log.exists())

    def test_markdown_location_alone_does_not_authorize_a_write(self):
        with self.assertRaises(ValueError):
            self.run_task(artifact=self.projects / "Study/Overview.md")
        self.assertFalse(self.state.exists())
        self.assertFalse(self.log.exists())

    def test_other_offline_workspace_does_not_block_a_confirmed_artifact(self):
        (self.root / "Tool").rename(self.root / "Offline")
        self.assertEqual(self.run_task()["status"], "recorded")
        self.assertTrue(self.log.exists())

    def test_hidden_local_source_cannot_claim_a_completed_task(self):
        self.run_task()
        content = self.log.read_bytes()
        for start, end in ((b"~~~md", b"~~~"), (b"<!--", b"-->"), (b"%%", b"%%")):
            with self.subTest(start=start):
                example = start + b"\n" + content + end + b"\n"
                self.log.write_bytes(example)
                with self.assertRaisesRegex(ValueError, "hidden|visible"):
                    self.run_task()
                self.assertEqual(self.log.read_bytes(), example)

    def test_two_overviews_in_one_folder_cannot_silently_share_one_log(self):
        (self.projects / "Study/Other.md").write_text("# Other", encoding="utf8")
        with (self.projects / "README.md").open("a", encoding="utf8") as index:
            index.write("| [Other](Study/Other.md) | Other scope | |\n")
        with self.assertRaises(ValueError):
            self.run_task()
        self.assertFalse(self.log.exists())

    def test_unclosed_markdown_cannot_hide_a_new_entry(self):
        original = b"# Demo\n\n~~~\nOpen block\n"
        self.log.write_bytes(original)
        with self.assertRaises(ValueError):
            self.run_task()
        self.assertEqual(self.log.read_bytes(), original)

    def test_lock_and_changed_note_preserve_user_text(self):
        with archive.archive_lock(self.state), self.assertRaises(OSError):
            self.run_task()
        self.assertFalse(self.log.exists())
        original = archive.read_note
        def changed(path):
            if path == self.log and not path.exists():
                path.write_text("Human edit\n", encoding="utf8")
                return None
            return original(path)
        with patch.object(archive, "read_note", side_effect=changed), self.assertRaises(ValueError):
            self.run_task()
        self.assertEqual(self.log.read_text(encoding="utf8"), "Human edit\n")

    def test_later_codex_import_can_attach_sources_to_the_same_summary(self):
        self.run_task()
        source = "来源：Codex 会话 `example`，消息 `msg_one`（now）。"
        updated, _ = archive.obsidian_notes.append_task(self.log.read_bytes(), "Round 2",
                                                       "Verified 12 rows.", source, reuse=True)
        self.assertEqual(archive.recorded_tasks(updated.decode(), "example")["msg_one"],
                         "## Round 2\n\nVerified 12 rows.")
        self.log.write_bytes(updated)
        self.assertEqual(self.run_task()["status"], "unchanged")
        self.assertEqual(updated, self.log.read_bytes())

    def test_legacy_plain_source_can_be_reused_without_repeating_the_artifact(self):
        original = "# Demo\n\n## Round 2\n\nVerified 12 rows.\n\n来源：Codex 会话 `demo`，消息 `msg_one`（then）。\n"
        self.log.write_text(original, encoding="utf8")
        self.assertEqual(self.run_task()["status"], "recorded")
        first = self.log.read_bytes()
        self.assertEqual(self.run_task()["status"], "unchanged")
        self.assertEqual(first, self.log.read_bytes())
        self.assertEqual(first.count(b"result.csv"), 1)

    def test_identical_words_do_not_merge_different_outputs(self):
        self.run_task()
        before = self.log.read_bytes()
        second = self.artifact.parent / "independent.csv"
        second.write_text("second run", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "run"):
            self.run_task(artifact=second)
        self.assertEqual(self.log.read_bytes(), before)
        self.assertEqual(self.run_task(artifact=second, run="repeat-2")["status"], "recorded")
        self.assertEqual(self.run_task(artifact=second, run="repeat-2")["status"], "unchanged")
        self.assertEqual(self.log.read_bytes().count(b"## Round 2"), 2)

    def test_later_stage_in_one_day_appends_to_exact_parent_and_replays_once(self):
        self.run_task()
        suffix = "\n## Manual\n\nKeep this text.\n"
        manual = suffix.replace("\n", "\r\n").encode()
        self.log.write_bytes(self.log.read_bytes() + manual)
        before = self.log.read_bytes()
        result = self.artifact.parent / "check.csv"
        result.write_text("ok", encoding="utf8")
        follow = dict(artifact=result, append_to="Round 2", title="Validation", fact="Validated.")
        self.assertEqual(self.run_task(write=False, **follow)["status"], "would_record")
        self.assertEqual(self.log.read_bytes(), before)
        self.assertEqual(self.run_task(**follow)["status"], "recorded")
        self.assertEqual(self.run_task(**follow)["status"], "unchanged")
        self.assertEqual(self.run_task()["status"], "unchanged")
        text = self.log.read_text(encoding="utf8")
        self.assertEqual(text.count("## Round 2"), 1)
        self.assertEqual(text.count("### Validation"), 1)
        self.assertLess(text.index("Verified 12 rows."), text.index("Validated."))
        self.assertTrue(text.endswith(suffix))
        self.assertTrue(self.log.read_bytes().endswith(manual))
        with self.assertRaises(ValueError):
            self.run_task(**{**follow, "append_to":"Manual"})
        with self.assertRaises(ValueError):
            self.run_task(**follow, day="2026-06-19")
        self.assertFalse((self.log.parent / "2026-06-19.md").exists())

    def test_continuation_rejects_ambiguous_or_hidden_parents(self):
        self.run_task()
        original = self.log.read_bytes()
        result = self.artifact.parent / "new.csv"
        result.touch()
        for bad in (original + b"\n## Round 2\n", b"~~~\n" + original + b"~~~\n",
                    b"# Day\n## Round 2\nUntracked text\n"):
            self.log.write_bytes(bad)
            with self.assertRaises(ValueError):
                self.run_task(artifact=result, title="Check", fact="Done", append_to="Round 2")
            self.assertEqual(self.log.read_bytes(), bad)

    def test_continuation_cannot_override_known_run_identity(self):
        self.run_task(run="Batch-1")
        original = self.log.read_bytes()
        result = self.artifact.parent / "new.csv"
        result.touch()
        follow = dict(artifact=result, title="Check", fact="Verified", append_to="Round 2 · Batch-1")
        for write in (False, True):
            with self.assertRaisesRegex(ValueError, "run"):
                self.run_task(**follow, run="Batch-2", write=write)
            self.assertEqual(self.log.read_bytes(), original)
        self.assertEqual(self.run_task(**follow, run="Batch-1")["status"], "recorded")
        self.assertEqual(self.run_task(**follow, run="Batch-1")["status"], "unchanged")

    def test_no_existing_log_folder_requires_an_explicit_first_write(self):
        self.log.parent.rmdir()
        self.assertEqual(self.run_task(write=False)["status"], "would_record")
        self.assertFalse(self.log.parent.exists())
        self.assertFalse(self.state.exists())
        self.assertEqual(self.run_task()["status"], "recorded")
        self.assertTrue((self.projects / "Study/logs/2026-06-18.md").is_file())

    def test_first_log_for_a_chinese_project_uses_the_local_name(self):
        self.log.parent.rmdir()
        index = self.projects / "README.md"
        index.write_text(index.read_text(encoding="utf8").replace("[Study]", "[研究]"), encoding="utf8")
        self.assertEqual(self.run_task()["status"], "recorded")
        self.assertTrue(self.log.is_file())
        self.assertFalse((self.log.parent.parent / "logs").exists())

    def test_cli_checks_deliverable_even_when_running_in_a_tool_checkout(self):
        cmd = [sys.executable, "-B", "-X", "utf8", str(Path(task.__file__)), "--config", str(self.config),
               "--project", "Cell", "--artifact", str(self.artifact), "--date", "2026-06-18",
               "--title", "Analysis", "--fact", "Verified 12 rows."]
        for flags, status in [([], "would_record"), (["--write"], "recorded"), (["--write"], "unchanged")]:
            proc = subprocess.run([*cmd, *flags], cwd=self.root / "Tool", capture_output=True, encoding="utf8")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertEqual(result["status"], status)
            self.assertEqual(Path(result["path"]), self.log)
        self.assertFalse(list((self.projects / "Tool/logs").iterdir()))
