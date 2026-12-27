import importlib.util
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "project_context.py"
spec = importlib.util.spec_from_file_location("project_context", SCRIPT)
context = importlib.util.module_from_spec(spec)
spec.loader.exec_module(context)


class ProjectContextTests(unittest.TestCase):
    def test_short_overview_skips_metadata_and_retains_relative_evidence(self):
        note = "---\nupdated: 2025-02-03\nsummary: obsolete\n---\n# Demo\n\nSee [[data|table]]."
        view = context.excerpt(note)
        self.assertIn("# Demo", view)
        self.assertIn("[[data|table]]", view)
        self.assertNotIn("obsolete", view)
        self.assertIn("L5", view)

    def test_optional_summary_keeps_details_accessible_and_obeys_the_budget(self):
        note = "# Demo\n## Current status\nReady\n<!-- more -->\n## Methods\nOriginal detail"
        view = context.excerpt(note)
        self.assertIn("Ready", view)
        self.assertNotIn("Original detail", view)
        self.assertIn("Methods", context.excerpt(note, outline=True))
        self.assertIn("Original detail", context.excerpt(note, section="Methods"))
        self.assertIn("Original detail", context.excerpt(note, from_line=5))
        literal = "# Usage\n~~~\n<!-- more -->\n~~~\nKeep this"
        self.assertIn("Keep this", context.excerpt(literal))

    def test_progress_section_keeps_dates_limits_and_nested_headings(self):
        note = ("# Demo\n## 最近进展：round 6（2026-12-10）\nTwo probes submitted, no results.\n"
                "### Conditions\n97 jobs on hold.\n## 2. 当前科学进展（截至 2026-11-23）\n"
                + "old baseline\n" * 200)
        view = context.excerpt(note)
        self.assertIn("2026-12-10", view)
        self.assertIn("no results", view)
        self.assertIn("97 jobs on hold", view)
        self.assertNotIn("old baseline", view)
        self.assertIn("L2", view)
        self.assertNotIn("2026-11-23", view)

    def test_formal_plan_is_not_a_status_and_legacy_sections_are_retrievable(self):
        note = ("# Study\n## 当前正式方案：直接搜索\n" + "input prepared\n" * 150 +
                "#### 2026-11-28｜方案 B 弛豫完成\nResults at [[table]].\n#### Next topic\nunrelated")
        outline = context.excerpt(note)
        self.assertIn("outline", outline)
        self.assertIn("方案 B 弛豫完成", outline)
        self.assertNotIn("input prepared", outline)
        section = context.excerpt(note, section="方案 B 弛豫完成")
        self.assertIn("Results at [[table]]", section)
        self.assertNotIn("unrelated", section)
        self.assertNotIn("input prepared", section)

    def test_code_and_comments_are_not_headings(self):
        note = ("# Demo\n~~~md\n## 当前进展\nold\n~~~\n<!--\n## 当前进展\n-->\n"
                "## 当前进展\nreal evidence\n````text\n```\n## example\n````\nstill here\n"
                "## History\n" + "past\n" * 500)
        view = context.excerpt(note)
        self.assertIn("real evidence", view)
        self.assertIn("still here", view)
        self.assertNotIn("old", view)
        self.assertNotIn("past", view)

    def test_conflicting_status_headings_show_locations_without_picking_a_winner(self):
        note = "# Demo\n## 当前进展\none\n## 当前进展\ntwo\n" + "history\n" * 250
        view = context.excerpt(note)
        self.assertIn("outline", view)
        self.assertIn("L2", view)
        self.assertIn("L4", view)
        self.assertNotIn("one\n", view)
        self.assertNotIn("two\n", view)
        with self.assertRaisesRegex(ValueError, "multiple"):
            context.excerpt(note, section="当前进展")
        self.assertIn("two", context.excerpt(note, section="当前进展", from_line=4))

    def test_budgeted_read_never_splits_a_line_and_has_a_continuation(self):
        note = "## Current status\n" + "do not split this finding\n" * 100 + "## Old\nobsolete"
        view = context.excerpt(note, max_chars=240)
        self.assertLessEqual(len(view), 240)
        self.assertIn("do not split this finding", view)
        self.assertNotIn("obsolete", view)
        self.assertIn("--from-line", view)
        for line in view.splitlines():
            if line.startswith("do"):
                self.assertEqual(line, "do not split this finding")
        view = context.excerpt("x" * 3000, max_chars=240)
        self.assertIn("--max-chars", view)
        self.assertNotIn("xxx", view)

    def test_invalid_selection_does_not_silently_return_another_section(self):
        with self.assertRaises(ValueError):
            context.excerpt("## Other\nother", section="missing")
        with self.assertRaises(ValueError):
            context.excerpt("# Demo", from_line=2)
        with self.assertRaises(ValueError):
            context.excerpt("# Demo", max_chars=-1)
        with self.assertRaises(ValueError):
            context.excerpt("---\nsecret: metadata without closing marker")

    def test_long_outline_can_be_paged(self):
        note = "\n".join(f"## Section {i}\nbody" for i in range(200))
        first = context.excerpt(note, outline=True, max_chars=260)
        self.assertLessEqual(len(first), 260)
        self.assertIn("--from-line", first)
        self.assertNotIn("body", first)
        last = context.excerpt(note, outline=True, from_line=399, max_chars=260)
        self.assertIn("Section 199", last)
        self.assertNotIn("Section 0", last)
        automatic = context.excerpt(note, max_chars=260)
        self.assertIn("--outline --from-line", automatic)

    def test_continuation_is_lossless_and_scope_stays_inside_heading(self):
        rows = ["## Pilot", "Not yet submitted."] + [f"constraint {i}" for i in range(28)]
        rows.append("Submitted on 2026-12-02. Queue status unknown.")
        note = "\n".join(rows + ["## Unrelated", "different project"])
        start = None
        collected = []
        for _ in range(12):
            page = context.excerpt(note, section="Pilot", max_chars=210, from_line=start)
            self.assertLessEqual(len(page), 210)
            label, *body = page.splitlines()
            self.assertNotIn("different project", page)
            nxt = re.search(r"--from-line (\d+)", body[-1])
            if nxt:
                body.pop()
            collected.extend(body)
            self.assertIn(f"–L{len(collected)} ", label)
            if not nxt:
                break
            start = int(nxt[1])
            self.assertEqual(start, len(collected) + 1)
        self.assertEqual(collected, rows)

    def test_near_limit_line_never_causes_an_endless_page_loop(self):
        note = "X" * 176 + "\nmore evidence" * 10
        view = context.excerpt(note, max_chars=210)
        self.assertTrue("X" * 176 in view or "--max-chars" in view)

    def test_budgeted_status_continuation_does_not_expose_old_snapshot(self):
        note = "## 当前进展\n" + "step A\n" * 40 + "closed\n## old\nsuperseded"
        view = context.excerpt(note, max_chars=200, from_line=40)
        self.assertIn("closed", view)
        self.assertNotIn("superseded", view)

    def test_cli_reads_only_selected_markdown_and_makes_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            note = directory / "项目 总览.md"
            note.write_text("# Demo\n## Current status\n[[logs]]\n## Data\nother", encoding="utf-8-sig")
            (directory / "logs.md").write_text("secret history", encoding="utf-8")
            before = {p: p.read_bytes() for p in directory.iterdir()}
            command = [sys.executable, "-X", "utf8", "-B", str(SCRIPT)]
            result = subprocess.run(command + [str(note), "--section", "current status"],
                                    cwd=tmp, capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("[[logs]]", result.stdout)
            self.assertNotIn("other", result.stdout)
            self.assertNotIn("secret history", result.stdout)
            self.assertEqual(before, {p: p.read_bytes() for p in directory.iterdir()})


class PortableWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.projects = self.root / "移动 工作区" / "projects"
        self.index = self.projects / "README.md"
        self.note = self.projects / "Research" / "Study A" / "当前 方案.md"
        self.note.parent.mkdir(parents=True)
        self.note.write_text("# Study\n## 当前进展\nTwo probes submitted.\n## Earlier\nold", encoding="utf-8")
        self.other = self.projects / "Other" / "repo.md"
        self.other.parent.mkdir()
        self.other.write_text("# Repository\nReusable code", encoding="utf-8")
        self.rows = ("# Projects\n| Project | Aliases | Purpose |\n| --- | --- | --- |\n"
                     "| [材料](Research/Study%20A/当前%20方案.md) | O3_NaCoO2、NaCoO₂ | Research |\n"
                     "| [Repo](Other/repo.md) | Agent, Toolbox | Development |\n")
        self.index.write_text(self.rows, encoding="utf-8-sig")

    def cli(self, *args, target=None):
        return subprocess.run([sys.executable, "-I", "-X", "utf8", "-B", str(SCRIPT),
                               str(target or self.projects), *args], cwd=self.root,
                              capture_output=True, encoding="utf-8")

    def test_portable_directory_and_index_work_without_private_configuration(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        home = self.cli()
        self.assertEqual(home.returncode, 0, home.stderr)
        self.assertIn("O3_NaCoO2", home.stdout)
        for query in ("NaCoO2", "o3_nacoo2", "材料"):
            result = self.cli("--project", query, "--section", "当前进展", "--max-chars", "360")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("当前 方案.md", result.stdout)
            self.assertIn("Two probes submitted", result.stdout)
            self.assertNotIn("Reusable code", result.stdout)
            self.assertNotIn("old", result.stdout)
            self.assertLessEqual(len(result.stdout.rstrip("\n")), 360)
        repo = self.cli("--project", "agent", target=self.index)
        self.assertEqual(repo.returncode, 0, repo.stderr)
        self.assertIn("Reusable code", repo.stdout)
        self.assertNotIn("probes", repo.stdout)
        checked = self.cli("--check")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("2", checked.stdout)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_does_not_guess_from_partial_or_conflicting_aliases(self):
        before = self.cli("--project", "CoO2")
        self.assertNotEqual(before.returncode, 0)
        self.assertEqual(before.stdout, "")
        self.index.write_text(self.rows.replace("Toolbox", "NaCoO2"), encoding="utf-8")
        for args in (("--project", "NaCoO₂"), ("--check",)):
            result = self.cli(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("ambiguous", result.stderr.lower())
            self.assertNotIn("probes", result.stdout)

    def test_paths_choose_the_most_specific_registered_root_only(self):
        study = self.root / "research data"
        code = study / "analysis"
        other = self.root / "second location"
        for folder in (study, code, other):
            folder.mkdir()
        self.note.write_text(f"---\nworkspaces:\n  - {study.as_posix()}\n  - '{other.as_posix()}'\n"
                             "---\n# Study\nverified data", encoding="utf8")
        self.other.write_text(f'---\nworkspaces: ["{code.as_posix()}"]\n---\n# Source\nlibrary', encoding="utf8")
        for folder, term in ((study, "verified data"), (code, "library"), (other, "verified data")):
            file = folder / "result.txt"
            file.touch()
            result = self.cli("--workspace", str(file))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(term, result.stdout)
            self.assertNotIn("workspaces:", result.stdout)
        sibling = self.root / "research data 2"
        sibling.mkdir()
        self.assertNotEqual(self.cli("--workspace", str(sibling)).returncode, 0)
        self.assertNotEqual(self.cli("--workspace", str(code / "absent")).returncode, 0)

    def test_workspace_conflicts_do_not_prevent_explicit_read(self):
        for note in (self.note, self.other):
            note.write_text(f"---\nworkspaces:\n  - {self.root.as_posix()}\n---\n# Content", encoding="utf8")
        for args in (("--workspace", str(self.root)), ("--check",)):
            found = self.cli(*args)
            self.assertNotEqual(found.returncode, 0)
            self.assertIn("workspace", found.stderr.lower())
        self.assertIn("Content", self.cli("--project", "材料").stdout)

    def test_offline_workspace_does_not_disable_other_connections_or_the_menu(self):
        directory = self.root / "data"
        directory.mkdir()
        for note, path in ((self.note, directory), (self.other, self.root / "offline")):
            note.write_text(f'---\nworkspaces: ["{path.as_posix()}"]\n---\n# Study\nPurpose', encoding="utf8")
        self.assertNotEqual(self.cli("--check").returncode, 0)
        auto = self.cli("--connect", "--workspace", str(directory))
        self.assertEqual(auto.returncode, 0, auto.stderr)
        self.assertEqual(auto.stdout, self.cli("--connect", "--project", "材料").stdout)
        self.assertIn("[Choose a project]", self.cli("--connect").stderr)
        self.assertIn("Workspace unavailable", self.cli("--connect", "--project", "Repo").stdout)

    def test_connect_from_a_registered_notes_folder_is_read_only(self):
        sub = self.note.parent / "logs"
        sub.mkdir()
        result = self.cli("--workspace", str(sub))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Two probes", result.stdout)
        self.assertFalse(list(sub.iterdir()))
        self.assertNotEqual(self.cli("--workspace", str(self.projects)).returncode, 0)
        self.assertNotEqual(self.cli("--workspace", str(self.projects.parent)).returncode, 0)
        self.assertNotEqual(self.cli("--workspace", str(self.note.parent),
                                     "--project", "Agent").returncode, 0)

    def test_connection_is_a_map_not_a_log_or_an_overview_dump(self):
        data = self.root / "data files"
        data.mkdir()
        self.note.write_text(f"---\nworkspaces:\n  - {data.as_posix()}\n---\n"
                             "# Project\n\nCompare [[projects/Other/repo|measurements]].\n"
                             "## 当前进展\nBatch 23 private result.\n<!-- more -->\n## Past\nOld plan",
                             encoding="utf8")
        for folder in (".private", "logs", "topics"):
            sub = self.note.parent / folder
            sub.mkdir()
            (sub / "old-note.md").write_text("private body", encoding="utf8")
        (self.note.parent / "Index.md").write_text("unrequested data", encoding="utf8")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        view = self.cli("--connect", "--project", "NaCoO2")
        self.assertEqual(view.returncode, 0, view.stderr)
        for term in ("材料", "Compare measurements", "Index.md", "topics/", data.resolve().as_posix(),
                     "Other/repo.md", "当前 方案.md"):
            self.assertIn(term, view.stdout)
        for term in ("old-note", "Old plan", "Batch 23", ".private", "unrequested data", "Reusable code"):
            self.assertNotIn(term, view.stdout)
        self.assertLessEqual(len(view.stdout.rstrip()), 800)
        self.assertEqual(view.stdout, self.cli("--connect", "--workspace", str(data)).stdout)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_connect_uses_callers_directory_but_never_guesses_from_vault_root(self):
        cmd = [sys.executable, "-B", "-X", "utf8", str(SCRIPT), str(self.projects), "--connect"]
        for folder, success in ((self.projects, False), (self.note.parent, True)):
            result = subprocess.run(cmd, cwd=folder, capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode == 0, success, result.stderr)
            if success:
                self.assertIn("材料", result.stdout)
            else:
                self.assertEqual(result.stdout, "")
                self.assertIn("Repo", result.stderr)
        self.assertNotEqual(self.cli("--connect", "--check").returncode, 0)
        self.assertNotEqual(self.cli("--connect", "--project", "unregistered").returncode, 0)
        self.assertIn("Reusable code", self.cli("--connect", "--project", "Agent").stdout)

    def test_menu_uses_only_index_labels_and_folder_categories(self):
        self.index.write_text("~~~\n" + self.rows + "~~~\n" + self.rows.replace(
            "[Repo](Other/repo.md)", r"[[projects/Other/repo\|Repo]]"), encoding="utf8")
        # Even a bad workspace binding and unreadable body cannot prevent listing.
        self.other.write_bytes(b"\xff")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        menu = self.cli("--connect", "--menu")
        self.assertEqual(menu.returncode, 0, menu.stderr)
        self.assertEqual(menu.stdout.splitlines(),
                         ["[Choose a project]", "Research", "1. 材料", "Other", "2. Repo"])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        for arg in ("--project", "--workspace"):
            self.assertNotEqual(self.cli("--connect", "--menu", arg, "Agent").returncode, 0)

    def test_unresolved_connection_offers_the_menu_and_waits_for_a_name(self):
        menu = self.cli("--connect", "--menu").stdout
        self.assertIn("2. Repo", menu)
        for args in ((), ("--project", "not-registered"), ("--workspace", str(self.projects))):
            result = self.cli("--connect", *args)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertIn(menu, result.stderr)
        # Resolve a reply against the displayed list even if the index has since changed.
        selected = menu.splitlines()[-1].split(". ", 1)[1]
        self.index.write_text("| [New](Other/new.md) | new |\n" + self.rows, encoding="utf8")
        result = self.cli("--connect", "--project", selected)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Reusable code", result.stdout)
        self.assertNotIn("Two probes", result.stdout)

    def test_conflicting_workspaces_offer_choices_without_opening_a_project(self):
        for note in (self.note, self.other):
            note.write_text(f"---\nworkspaces:\n  - {self.root.as_posix()}\n---\nprivate", encoding="utf8")
        result = self.cli("--connect")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("1. 材料", result.stderr)
        self.assertIn("2. Repo", result.stderr)
        self.assertNotIn("private", result.stderr)
        self.assertNotIn("Choose a project", self.cli("--check").stderr)

    def test_menu_includes_later_projects_and_handles_an_empty_index(self):
        extra = "".join(f"| [Tool {i}](Other/tool{i}.md) | - |\n" for i in range(1, 14))
        self.index.write_text(self.rows + extra, encoding="utf8")
        self.assertIn("15. Tool 13", self.cli("--connect", "--menu").stdout)
        self.index.write_text(context.EMPTY_INDEX + "\n", encoding="utf8")
        result = self.cli("--connect", "--menu")
        self.assertEqual(result.stdout.strip(), "[No registered projects]")
        self.assertNotIn("Choose a project", self.cli("--connect").stderr)

    def test_connect_filters_examples_and_honors_small_limits(self):
        self.note.write_text("# Project\n```\nnot the goal\n```\n> an old quote\n"
                             "## 研究目标\nStudy the phase response.\n## Current status\nold secret",
                             encoding="utf8")
        for number in range(12):
            (self.note.parent / ("note-%d.md" % number)).touch()
        view = self.cli("--connect", "--project", "材料", "--max-chars", "260")
        self.assertEqual(view.returncode, 0, view.stderr)
        self.assertLessEqual(len(view.stdout.rstrip()), 260)
        self.assertIn("Study the phase response.", view.stdout)
        for secret in ("not the goal", "old quote", "old secret"):
            self.assertNotIn(secret, view.stdout)

    def test_connect_many_preserves_first_choice_and_only_loads_navigation(self):
        self.note.write_text("# Study\nFind the stable phase.\n## Current status\nPrivate result\n"
                             "[[projects/Other/repo|Tool]]\n", encoding="utf8")
        for name in ("数据索引.md", "绘图要求.md", "long unneeded experiment name.md"):
            (self.note.parent / name).write_text("private data", encoding="utf8")
        (self.note.parent / "日志").mkdir()
        (self.other.parent / "文件索引.md").write_bytes(b"\xff")
        (self.other.parent / "logs").mkdir()
        self.other.write_text("# Tool\nReusable code.\n[[projects/Research/Study A/当前 方案|Study]]\n",
                              encoding="utf8")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.cli("--connect", "--project", "NaCoO2", "--project", "Agent",
                          "--project", "材料", "--project", "Toolbox")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("# 材料"), result.stdout)
        for term in ("当前 方案.md", "Other/repo.md", "Find the stable phase.", "Reusable code.",
                     "数据索引.md", "绘图要求.md", "文件索引.md"):
            self.assertEqual(result.stdout.count(term), 1, result.stdout)
        for term in ("Private result", "private data", "long unneeded", "日志/", "logs/"):
            self.assertNotIn(term, result.stdout)
        self.assertEqual(result.stdout, self.cli("--connect", "--project", "材料", "--project", "Repo").stdout)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_connect_many_fails_as_a_group_and_does_not_broaden_other_modes(self):
        # No overview body should be read until all names have resolved.
        self.note.write_bytes(b"\xff")
        result = self.cli("--connect", "--project", "材料", "--project", "unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("[Choose a project]", result.stderr)
        self.assertEqual(result.stdout, "")
        for mode in ([], ["--outline"], ["--section", "methods"]):
            result = self.cli("--project", "材料", "--project", "Repo", *mode)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--connect", result.stderr)
            self.assertEqual(result.stdout, "")

    def test_connect_many_shares_one_budget_and_never_truncates_a_path(self):
        self.index.write_text("", encoding="utf8")
        flags = ["--connect"]
        paths = []
        for i in range(8):
            path = f"Group/Study {i}/Overview.md"
            paths.append(path)
            note = self.projects / path
            note.parent.mkdir(parents=True)
            note.write_text("# Study\n" + "Goal " * 300, encoding="utf8")
            with self.index.open("a", encoding="utf8") as index:
                index.write(f"| [[projects/{path}\\|Study {i}]] | S{i} |\n")
            flags.extend(["--project", f"S{i}"])
        for limit in (800, 490):
            view = self.cli(*flags, "--max-chars", str(limit))
            self.assertEqual(view.returncode, 0, view.stderr)
            self.assertLessEqual(len(view.stdout.rstrip()), limit)
            for path in paths:
                self.assertIn(path, view.stdout)
        small = self.cli(*flags, "--max-chars", "160")
        self.assertNotEqual(small.returncode, 0)
        self.assertEqual(small.stdout, "")

    def test_connection_suppresses_logs_and_selects_local_reference_links(self):
        lookup = self.note.parent / "功能" / "公共接口速查.md"
        lookup.parent.mkdir()
        lookup.write_bytes(b"\xff")
        (self.note.parent / "logs").mkdir()
        self.note.write_text("# Study\nProject purpose.\n[[projects/Research/Study A/功能/公共接口速查|API]]\n"
                             "[[projects/Research/Study A/logs/old|Log]]\n"
                             "[[projects/Other/missing|Absent]]", encoding="utf8")
        view = self.cli("--connect", "--project", "材料")
        self.assertEqual(view.returncode, 0, view.stderr)
        self.assertIn("功能/公共接口速查.md", view.stdout)
        self.assertNotIn("logs/", view.stdout)
        self.assertNotIn("missing", view.stdout)

    def test_section_hints_respect_summary_boundary_and_retain_technical_names(self):
        self.other.write_text("# Tool\nTwo packages. Core processes data and Plot draws figures. Extra preface.\n"
                              "## Usage\nOpen the guide.\n<!-- more -->\n## Private methods\nOld notes.",
                              encoding="utf8")
        view = self.cli("--connect", "--project", "材料", "--project", "Agent")
        self.assertEqual(view.returncode, 0, view.stderr)
        self.assertIn("Core processes data and Plot draws figures.", view.stdout)
        self.assertIn("Sections · Usage", view.stdout)
        self.assertNotIn("Extra preface", view.stdout)
        self.assertNotIn("Private methods", view.stdout)

    def test_body_and_invalid_properties_cannot_register_workspaces(self):
        self.other.write_text(f"# Fake\nworkspaces:\n  - {self.root.as_posix()}", encoding="utf8")
        self.assertNotEqual(self.cli("--workspace", str(self.root)).returncode, 0)
        for bad in ("../outside", "~", '""', "relative/path", self.root.anchor):
            self.note.write_text(f"---\nworkspaces:\n  - {bad}\n---\n# Study", encoding="utf8")
            self.assertNotEqual(self.cli("--check").returncode, 0, bad)

    def test_unrelated_missing_note_does_not_prevent_isolated_read(self):
        self.index.write_text(self.rows.replace("Other/repo.md", "Other/missing.md"), encoding="utf-8")
        result = self.cli("--project", "材料")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Two probes submitted", result.stdout)
        checked = self.cli("--check")
        self.assertNotEqual(checked.returncode, 0)
        self.assertIn("missing.md", checked.stderr)

    def test_recall_prefers_the_named_feature_over_an_overview_mention(self):
        self.note.write_text("# Study\n## 当前进展\nSee [[功能/Model#Score rule|Score rule]].\n"
                             "## 下一步\nCompare the held-out batch.\n<!-- more -->\n"
                             "## 下一步\nOld batch.\n", encoding="utf8")
        folder = self.note.parent / "功能"
        folder.mkdir()
        (folder / "Model.md").write_text(
            "# Model\n### Score rule\nPower defaults to 2.\n#### Worked example\n"
            "Power was set to 1 for this example.\n## 历史\n### Score rule\nOutdated\n",
            encoding="utf8")
        for subfolder in ("日志", "data", "论文"):
            directory = self.note.parent / subfolder
            directory.mkdir()
            (directory / "2026-06-18.md").write_bytes(b"\xff")
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        args = ["--project", "材料", "--recall"]
        answer = self.cli(*args, "score RULE")
        self.assertEqual(answer.returncode, 0, answer.stderr)
        self.assertIn("功能/Model.md L3", answer.stdout)
        self.assertIn("Power defaults to 2.", answer.stdout)
        for hidden in ("Outdated", "See [[", "this example"):
            self.assertNotIn(hidden, answer.stdout)
        step = self.cli(*args, "下一步").stdout
        self.assertIn("Compare the held-out batch", step)
        self.assertNotIn("Old batch", step)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob("*")})

    def test_recall_scopes_terms_and_reports_ties_without_merging_answers(self):
        self.note.write_text("# Study\n## Current status\nCell A uses Epoch 2 with one model.\n"
                             "Cell B uses Epoch 20 with four models.\n"
                             "> hidden\n~~~\n## hidden\nfenced\n~~~\n<!-- hidden -->\n", encoding="utf8")
        topics = self.note.parent / "topics"
        topics.mkdir()
        for name in ("Film", "Powder"):
            (topics / f"{name}.md").write_text(
                f"## Cutoff\n{name} private answer\n", encoding="utf8")
        (topics / "Old.md").write_text("---\nlifecycle: archived\n---\n## Cutoff\nRetired\n", encoding="utf8")
        args = ["--project", "材料", "--recall"]
        found = self.cli(*args, "Cell Epoch 2").stdout
        self.assertIn("one model", found)
        self.assertNotIn("four models", found)
        choices = self.cli(*args, "Cutoff").stdout
        self.assertIn("Film.md", choices)
        self.assertIn("Powder.md", choices)
        self.assertNotIn("private answer", choices)
        self.assertNotIn("Old.md", choices)
        self.assertIn("Film private answer", self.cli(*args, "Film Cutoff").stdout)
        for query in ("hidden", "one four", "Retired"):
            self.assertIn("No current match", self.cli(*args, query).stdout)
        self.assertNotEqual(self.cli("--recall", "Cutoff").returncode, 0)
        self.assertNotEqual(self.cli(*args, "Cutoff", "--connect").returncode, 0)

    def test_recall_limits_output_and_does_not_mix_registered_projects(self):
        folder = self.note.parent / "features"
        folder.mkdir()
        (folder / "Metric.md").write_text("# Metric\n## Stretch\n" + "long " * 500, encoding="utf8")
        run = self.cli("--project", "材料", "--recall", "Stretch", "--max-chars", "160")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Metric.md L3", run.stdout)
        self.assertLessEqual(len(run.stdout.strip()), 160)
        self.assertIn("No current match", self.cli("--project", "Repo", "--recall", "Stretch").stdout)

    def test_lookup_returns_only_project_topic_names_and_one_days_task_locations(self):
        folder = self.note.parent
        topics = folder / "主题"
        topics.mkdir()
        (topics / "Bulk-Surface-共用模型-讨论中.md").write_bytes(b"\xff")
        (topics / "Surface-收敛性-完成.md").touch()
        (topics / ".hidden.md").touch()
        (self.other.parent / "topics").mkdir()
        (self.other.parent / "topics" / "Bulk-Surface-other.md").touch()
        logs = folder / "日志"
        logs.mkdir()
        (logs / "2026-06-17.md").write_bytes(b"\xff")
        (logs / "2026-06-18.md").write_text(
            "# Day\n~~~\n## Fake heading\n~~~\n## R3 第一批\n\nPrivate body\n\n"
            "> [!info]- 记录来源\n> 来源：本地文件 <artifact>/result.csv\n"
            "## R3 第二批\n\nOther result\n", encoding="utf8")
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        topics_only = self.cli("--project", "材料", "--lookup", "surface BULK")
        self.assertEqual(topics_only.returncode, 0, topics_only.stderr)
        self.assertIn("主题/Bulk-Surface-共用模型-讨论中.md", topics_only.stdout)
        self.assertNotIn("第二批", topics_only.stdout)
        self.assertNotIn("收敛性", topics_only.stdout)
        self.assertNotIn("other.md", topics_only.stdout)
        args = ["--project", "材料", "--date", "2026-06-18", "--lookup"]
        matches = self.cli(*args, "R3 result.csv")
        self.assertIn("L5", matches.stdout)
        self.assertIn("R3 第一批", matches.stdout)
        self.assertNotIn("第二批", matches.stdout)
        all_rows = self.cli(*args)
        for term in ("第一批", "第二批", "收敛性"):
            self.assertIn(term, all_rows.stdout)
        for term in ("Private body", "Fake heading", "<artifact>", "Other result", ".hidden", "other.md"):
            self.assertNotIn(term, all_rows.stdout)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob("*")})

    def test_lookup_is_bounded_and_never_searches_the_vault_by_default(self):
        folder = self.note.parent / "topics"
        folder.mkdir()
        for i in range(30):
            (folder / f"Question {i} on two models.md").touch()
        view = self.cli("--project", "材料", "--lookup", "--max-chars", "200")
        self.assertEqual(view.returncode, 0, view.stderr)
        self.assertLessEqual(len(view.stdout.strip()), 200)
        self.assertIn("Narrow", view.stdout)
        for flags in (["--lookup"], ["--project", "Repo", "--date", "2026-06-18"],
                      ["--project", "Repo", "--lookup", "--date", "../data"],
                      ["--project", "Repo", "--lookup", "--connect"]):
            self.assertNotEqual(self.cli(*flags).returncode, 0)

    def test_local_budget_is_optional_and_can_be_overridden_for_one_read(self):
        cfg = self.projects.parent / "local.toml"
        cfg.write_text('[paths]\nnotes_root="projects"\n[limits]\ncontext_chars=360\n', encoding="utf-8")
        self.note.write_text("# Study\n## 当前进展\n" + "same batch\n" * 32 + "last update", encoding="utf-8")
        command = [sys.executable, "-I", "-X", "utf8", "-B", str(SCRIPT),
                   "--config", str(cfg), "--project", "材料"]
        def run(*flags):
            result = subprocess.run([*command, *flags], cwd=self.root, capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.rstrip("\n")
        short = run()
        self.assertLessEqual(len(short), 360)
        self.assertIn("--from-line", short)
        self.assertNotIn("last update", short)
        self.assertIn("last update", run("--max-chars", "800"))

    def test_long_project_home_shows_rows_even_when_it_needs_paging(self):
        self.index.write_text(self.rows + "\n## Usage\n" + "directions\n" * 180, encoding="utf-8")
        view = self.cli()
        self.assertEqual(view.returncode, 0, view.stderr)
        self.assertIn("O3_NaCoO2", view.stdout)
        self.assertNotIn("[outline", view.stdout)
        self.assertIn("--from-line", view.stdout)

    def test_obsidian_table_alias_and_vault_path_resolve_from_another_folder(self):
        table = ("---\ntitle: Projects\n---\n| Project | Aliases | Jump |\n| --- | --- | --- |\n"
                 "| [[projects/Research/Study A/当前 方案\\|材料]] | NaCoO₂、O3_NaCoO2 | "
                 "[[projects/Other/repo\\|Code]] |\n"
                 "| [[projects/Other/repo]] | Toolbox | Code |\n")
        self.index.write_text(table, encoding="utf-8")
        self.assertEqual(self.cli("--check").returncode, 0)
        for name in ("材料", "nacoo2", "O3_NaCoO2"):
            target, header = context.select_project(self.index, table, name)
            self.assertEqual(target, self.note.resolve())
            self.assertIn("材料", header)
        target, _ = context.select_project(self.index, table, "Repo")
        self.assertEqual(target, self.other.resolve())
        self.assertIn("Two probes", self.cli("--project", "材料").stdout)

    def test_invalid_wikilinks_and_hidden_index_rows_do_not_route(self):
        for link in (r"[[projects/../outside\|X]]", r"[[projects/Other/repo|X]]",
                     r"[[projects/Other/repo#other\|X]]", r"[[Elsewhere/Other/repo\|X]]"):
            with self.assertRaises(ValueError):
                context.select_project(self.index, f"| {link} | alias |", "alias")
        with self.assertRaises(ValueError):
            context.select_project(self.index, "%%\n" + self.rows + "%%", "材料")

    def test_escaped_external_and_non_markdown_targets_never_open(self):
        outside = self.projects.parent / "outside.md"
        outside.write_text("out-of-scope", encoding="utf-8")
        for target in ("../outside.md", "%2E%2E%2Foutside.md", outside.as_posix(),
                       "https://example.org/outside.md", "Other/data.json", "Other/repo.md#part"):
            with self.subTest(target=target):
                self.index.write_text(self.rows.replace("Other/repo.md", target), encoding="utf-8")
                result = self.cli("--project", "repo")
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("out-of-scope", result.stdout)

    def test_example_table_is_not_an_entry_and_duplicate_titles_fail(self):
        self.index.write_text("```md\n" + self.rows + "```\n" + self.rows, encoding="utf-8")
        self.assertEqual(self.cli("--check").returncode, 0)
        self.index.write_text(self.rows + "| [Repo](Other/repo.md) | test | other |\n", encoding="utf-8")
        self.assertNotEqual(self.cli("--check").returncode, 0)


class PublishedExamplesTests(unittest.TestCase):
    def test_quick_starts_in_both_languages(self):
        for filename in ("README.md", "README.zh-CN.md"):
            readme = (ROOT / filename).read_text(encoding="utf-8")
            prefix = "python -X utf8 -B scripts/project_context.py "
            commands = [shlex.split(line[len(prefix):]) for line in readme.splitlines()
                        if line.startswith(prefix + "examples/demo-vault/projects ")]
            self.assertEqual(len(commands), 3)
            for args, expected in zip(commands, ("2 projects", "B3", "measured zero")):
                with self.subTest(filename=filename, args=args):
                    run = subprocess.run([sys.executable, "-X", "utf8", "-B", str(SCRIPT), *args],
                                         cwd=ROOT, capture_output=True, encoding="utf-8")
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertIn(expected, run.stdout)
                    self.assertLessEqual(len(run.stdout.rstrip()), context.DEFAULT_LIMIT)

    def test_copied_film_examples_support_section_lookup(self):
        for filename in ("README.md", "README.zh-CN.md"):
            readme = (ROOT / filename).read_text(encoding="utf-8")
            index, overview = re.findall(r"```markdown\n(.*?)\n```", readme, re.S)
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp) / "projects"
                note = folder / "Research" / "Film" / "Overview.md"
                note.parent.mkdir(parents=True)
                note.write_text(overview, encoding="utf-8")
                target, _ = context.select_project(folder / "README.md", index, "Film")
                self.assertEqual(target, note.resolve())
                self.assertIn("2026-06-18", context.excerpt(overview, section="当前进展"))

    def test_demo_wikilinks_resolve_and_logs_share_one_source(self):
        vault = ROOT / "examples" / "demo-vault"
        logs = []
        for path in (vault / "projects").rglob("*.md"):
            text = path.read_text(encoding="utf-8")
            if path.parent.name == "logs":
                logs.append(path)
                self.assertIn("[[projects/Conversation|", text)
            for raw in re.findall(r"\[\[([^\]\n]+)\]\]", text):
                link = raw.replace("\\|", "|").split("|", 1)[0]
                name, _, heading = link.partition("#")
                dest = vault / (name + ".md")
                self.assertTrue(dest.is_file(), f"{path} -> {link}")
                if heading:
                    titles = list(context.headings(dest.read_text(encoding="utf-8").splitlines(), 0))
                    self.assertIn(heading, [title for _, _, title in titles])
        self.assertEqual(len(logs), 2)


if __name__ == "__main__":
    unittest.main()
