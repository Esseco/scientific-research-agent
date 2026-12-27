from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import project_context as context, retrieval, terminology

SCRIPT = Path(context.__file__).resolve()


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.write("config.local.toml", '[paths]\nnotes_root="projects"\n')
        self.glossary = self.write("terminology.toml", '[terms.demo]\ncanonical="Arc"\n'
                                   'aliases=["弧线","Curved line"]\nrelated=["Bend"]\n')
        self.table = "| [Alpha](A/Home.md) | Item A |\n| [Beta](B/Home.md) | Item B |\n"
        self.index = self.write("projects/README.md", self.table)
        self.a = self.write("projects/A/Home.md", "# Current status\nArc operates on measured data.\n")
        self.b = self.write("projects/B/Home.md", "# Arc\nBeta result\n")
        self.terms = terminology.load(self.glossary)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf-8")
        return path

    def run_cli(self, *args, error=False):
        run = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(SCRIPT),
                              "--config", str(self.config), *args], cwd=self.root,
                             capture_output=True, encoding="utf-8")
        self.assertNotIn("Traceback", run.stderr)
        if error:
            self.assertNotEqual(run.returncode, 0, args)
            self.assertEqual(run.stdout, "")
            return run.stderr
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.rstrip()

    def test_scope_resolves_aliases_without_reading_other_projects_or_writing_notes(self):
        self.b.write_bytes(b"\xff")
        self.write("projects/A/logs/2025-01-02.md", "Arc log")
        self.write("projects/A/extra/data.md", "Arc data")
        self.write("projects/A/features/nested/data.md", "Arc hidden")
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        result = self.run_cli("--discover", "弧线", "--scope", "Alpha", "Item A")
        self.assertIn("1 project", result)
        self.assertIn("Alpha · Home.md L2", result)
        self.assertIn("[alias]", result)
        self.assertNotIn("Beta", result)
        self.assertEqual(result.count("[alias]"), 1)
        self.run_cli("--discover", "Arc", "--scope", "Alpha", "unknown", error=True)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob("*")})

    def test_alias_recall_preserves_ambiguity_and_does_not_change_writer_lookup(self):
        self.assertEqual(context.answer_hits(self.a, "弧线"), [])
        answer = self.run_cli("--recall", "弧线", "--project", "Alpha")
        self.assertIn("measured data", answer)
        self.assertNotIn("Beta", answer)
        for name in ("One", "Two"):
            self.write(f"projects/A/topics/{name}.md", f"## Arc\n{name} private answer")
        tied = self.run_cli("--recall", "弧线", "--project", "Alpha")
        self.assertIn("Multiple matches", tied)
        self.assertIn("One.md", tied)
        self.assertIn("Two.md", tied)
        self.assertNotIn("private answer", tied)
        self.assertEqual(context.answer_hits(self.a, "弧线"), [])

    def test_hidden_notes_and_non_prose_never_match(self):
        self.a.write_text("# Intro\n[[Hidden]]\n[Hidden](url)\n> Hidden\n~~~\nHidden\n~~~\n"
                          "<!-- Hidden -->\n## History\n### Hidden\nHidden\n## Next\nVisible\n"
                          "<!-- more -->\nHidden\n", encoding="utf-8")
        for status in ("archived", "retired", "deprecated", "superseded", "draft"):
            self.write(f"projects/A/topics/{status}.md", f"---\nstatus: {status}\n---\nHidden")
        for extra in ("logs/2026-01-02", "topics/.secret", "methods/_scratch", "papers/Hidden"):
            self.write(f"projects/A/{extra}.md", "Hidden")
        self.assertIn("No current match", self.run_cli("--discover", "Hidden"))

    def test_related_requires_opt_in_and_never_displaces_stronger_evidence(self):
        self.b.write_text("## Bend\nNearby material", encoding="utf-8")
        self.write("projects/A/topics/Other.md", "## Arc one\nFirst\n## Arc two\nSecond")
        self.assertNotIn("Beta", self.run_cli("--discover", "Arc"))
        result = self.run_cli("--discover", "Arc", "--related")
        self.assertIn("[related]", result)
        self.assertGreater(result.find("[related]"), result.rfind("[literal]"))
        self.assertNotIn("[related]", self.run_cli("--discover", "Arc", "--related", "--top-k", "3"))

    def test_diversity_section_dedup_and_overflow(self):
        self.a.write_text("## Arc 1\nArc first\nArc duplicate\n## Arc 2\nArc second\n"
                          "## Arc 3\nArc third\n## Arc 4\nArc fourth", encoding="utf-8")
        self.b.write_text("# Other\nArc lead", encoding="utf-8")
        targets = {self.a: "Alpha", self.b: "Beta"}
        ranked = retrieval.search(targets, "Arc", self.terms, strategy="ranked", top_k=3)
        self.assertEqual([h.project for h in ranked], ["Alpha"] * 3)
        hits = retrieval.search(targets, "Arc", self.terms)
        self.assertEqual([h.project for h in hits], ["Alpha", "Beta", "Alpha", "Alpha", "Alpha"])
        pair = self.run_cli("--discover", "Arc", "--scope", "Alpha", "Beta", "--top-k", "2")
        self.assertIn("Alpha · Home.md", pair)
        self.assertIn("Beta · Home.md", pair)
        self.assertEqual(len({h.title for h in hits}), 5)
        self.assertNotIn("duplicate", retrieval.render(hits, 2, 1200))

    def test_literal_first_terms_never_bridge_two_statements(self):
        self.a.write_text("## Other\n弧线 belongs here\nSecond line contains marker", encoding="utf-8")
        self.assertEqual(retrieval.search({self.a: "Alpha"}, "弧线 marker", self.terms), [])
        hits = retrieval.search({self.b: "Beta", self.a: "Alpha"}, "弧线", self.terms)
        self.assertEqual([h.reason for h in hits], ["literal", "alias"])

    def test_budgets_keep_the_matching_text_and_complete_location(self):
        self.a.write_text("# Data\n" + "unrelated " * 250 + "Arc evidence " + "later " * 120,
                          encoding="utf-8")
        for args in (("--discover", "弧线", "--scope", "Alpha"),
                     ("--project", "Alpha", "--recall", "弧线")):
            answer = self.run_cli(*args, "--max-chars", "160")
            self.assertLessEqual(len(answer), 160)
            self.assertIn("Home.md L2", answer)
            self.assertIn("Arc evidence", answer)
        self.assertLessEqual(len(self.run_cli("--discover", "Arc")), 1200)

    def test_ambiguous_index_and_non_project_paths_fail_closed(self):
        for row in ("| [Other](B/Home.md) | Item A |\n", "| [Other](A/Second.md) | item C |\n",
                    "| [Other](../Outside.md) | item D |\n"):
            self.write("projects/A/Second.md", "Arc")
            self.index.write_text(self.table + row, encoding="utf-8")
            self.run_cli("--discover", "Arc", error=True)

    def test_redirected_feature_directory_is_refused(self):
        linked = self.a.parent / "features"
        linked.mkdir()
        resolve = Path.resolve

        def redirected(path):
            return self.b.parent if path == linked else resolve(path)

        # Windows creation of real symlinks can require elevated privileges.
        with patch.object(Path, "resolve", redirected):
            with self.assertRaisesRegex(ValueError, "redirected"):
                retrieval.search({self.a: "Alpha"}, "Arc", self.terms)

    def test_nested_registered_project_is_not_a_feature_of_its_parent(self):
        self.write("projects/A/topics/Home.md", "Other project private content")
        self.index.write_text(self.table + "| [Nested](A/topics/Home.md) | - |\n", encoding="utf-8")
        self.run_cli("--discover", "private", "--scope", "Alpha", error=True)
        self.run_cli("--project", "Alpha", "--recall", "private", error=True)
        self.assertIn("private content", self.run_cli("--discover", "private", "--scope", "Nested"))

    def test_illegal_combinations_cannot_change_scope(self):
        for args in (("--scope", "Alpha"), ("--related",), ("--discover", " "),
                     ("--discover", "Arc", "--project", "Alpha"),
                     ("--discover", "Arc", "--top-k", "0"),
                     ("--discover", "Arc", "--lookup", "other"),
                     ("--discover", "Arc", "--date", "today"),
                     ("--discover", "Arc", "--from-line", "2")):
            with self.subTest(args=args):
                self.run_cli(*args, error=True)

    def test_bad_glossary_does_not_block_connection_or_legacy_lookup(self):
        self.glossary.write_text("[broken", encoding="utf-8")
        self.run_cli("--discover", "Arc", error=True)
        self.assertIn("Alpha", self.run_cli("--project", "Alpha", "--connect"))
        self.assertIn("No matches", self.run_cli("--project", "Alpha", "--lookup", "Arc"))

    def test_experience_is_bounded_diverse_and_keeps_the_focus_first(self):
        self.a.write_text("## Arc\nAvoid the first low-quality measurements.\n"
                          "## Arc data\nCheck low temperature values.", encoding="utf-8")
        self.b.write_text("## Arc\nUse this only if both endpoints converge.", encoding="utf-8")
        rows = self.table
        for name in ("Three", "Four", "Five"):
            rows += f"| [{name}]({name}/Home.md) | - |\n"
            self.write(f"projects/{name}/Home.md", "## Arc\nCheck the boundary. " + "sample " * 200)
        self.index.write_text(rows, encoding="utf-8")
        intro = self.run_cli("--connect", "--project", "Beta")
        self.assertNotIn("Alpha", intro)
        self.assertNotIn("Leads", intro)
        result = self.run_cli("--project", "Item B", "--experience", "弧线")
        self.assertLessEqual(len(result), 720)
        self.assertIn("[local] Beta", result.splitlines()[1])
        self.assertEqual(result.count("[peer]"), 2)
        self.assertEqual(result.count("Alpha ·"), 1)
        self.assertIn("[alias]", result)
        self.assertEqual(self.run_cli("--experience", "Arc").count("[peer]"), 3)
        self.assertLessEqual(len(self.run_cli("--experience", "Arc", "--max-chars", "160")), 160)

    def test_explicit_experience_scope_never_reads_unselected_peer(self):
        self.b.write_bytes(b"\xff")
        self.a.write_text("## Arc\nCheck the calibration before using this result.", encoding="utf-8")
        result = self.run_cli("--experience", "Arc", "--project", "Item A", "--scope", "Alpha")
        self.assertIn("calibration", result)
        self.assertNotIn("[peer]", result)
        self.run_cli("--project", "Alpha", "--scope", "Beta", "--experience", "Arc", error=True)
        self.run_cli("--experience", "Arc", "--scope", "Missing", error=True)
        self.run_cli("--experience", "Arc", "--related", error=True)
        self.run_cli("--experience", "Arc", "--top-k", "10", error=True)
        self.run_cli("--decision", "Arc", error=True)

    def test_experience_does_not_invent_lessons_from_navigation_or_logs(self):
        self.write("projects/A/topics/Arc.md", "## References\nAvoid heat in a different experiment.")
        self.write("projects/A/logs/2026-06-18.md", "Arc failed on the first run.")
        self.write("projects/A/topics/Noise.md", "## Arc\n返回 …。关联：…、…。\n")
        self.assertIn("No qualifying lead", self.run_cli("--experience", "Arc"))
        self.assertIn("No qualifying lead", self.run_cli("--experience", "Bend"))
        self.assertIn("No qualifying lead", self.run_cli("--experience", "Nonexistent"))

    def test_review_cues_are_not_scientific_verification_or_decision_entries(self):
        self.a.write_text("## Arc\n目前只是工作假设，Arc 尚未验证。", encoding="utf-8")
        self.b.write_text("---\nstatus: planned\n---\n# Arc\nCheck the calibration for this setup.", encoding="utf-8")
        result = self.run_cli("--project", "Alpha", "--experience", "Arc")
        self.assertEqual(result.count("[review]"), 2)
        self.assertNotIn("verified", result)
        self.assertIn("[review]", self.run_cli("--project", "Alpha", "--recall", "Arc"))
        self.assertIn("No explicit decisions", self.run_cli("--project", "Alpha", "--decision"))

    def test_demo_distinguishes_preliminary_comparison_from_missing_data(self):
        base = SCRIPT.parents[1] / "examples/demo-vault/projects"
        def demo(*args):
            return subprocess.check_output([sys.executable, "-I", "-B", "-X", "utf8", str(SCRIPT),
                                            str(base), "--project", "Battery", *args], encoding="utf-8")
        leads = demo("--experience", "missing")
        self.assertIn("[local] BatteryResearch", leads)
        self.assertIn("unresolved", leads)
        self.assertIn("[peer] MaterialsToolkit", leads)
        self.assertNotIn("percentage point", leads)
        self.assertIn("previous wording", demo("--recall", "one percentage point"))
        history = demo("--decision", "retention")
        self.assertIn("preliminary", history)
        self.assertIn("[latest] retention v2", history)
