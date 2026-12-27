from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from scripts import decisions, project_context as context, retrieval


def entry(revision=1, state="verified", claim="Arc needs cooling.", *, key="cooling",
          day="2026-06-01", scope="dry films", evidence="[[Measurements#Run A]]"):
    return (f"> [!decision] {key} v{revision} {day} {state}\n"
            f"> Scope: {scope}\n> Claim: {claim}\n> Evidence: {evidence}\n")


class DecisionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.projects = self.root / "projects"
        self.index = self.write("README.md", "| [Film](Film/Home.md) | Films |\n"
                                "| [Powder](Powder/Home.md) | Grains |\n")
        self.film = self.write("Film/Home.md", "# Film\nA control study.\n")
        self.other = self.write("Powder/Home.md", "# Powder\nIndependent investigation.\n")
        self.topic = self.write("Film/topics/Thermal.md", "## Protocol\n" + entry())
        self.targets = {self.film: "Film", self.other: "Powder"}

    def write(self, name, content):
        path = self.projects / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(content, encoding="utf-8")
        return path

    def cli(self, *args, fail=False):
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", context.__file__,
                                 str(self.projects), *args], capture_output=True, encoding="utf-8", cwd=self.root)
        self.assertNotIn("Traceback", result.stderr)
        if fail:
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(result.stdout, "")
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_same_day_revision_replaces_all_earlier_claims_and_lists_evidence(self):
        self.topic.write_text("## Protocol\n" + entry(state="hypothesis", claim="Arc at 40 C.") +
                              "\n" + entry(2, "preliminary", "Arc at 50 C.") +
                              "\n" + entry(3, "verified", "Arc at 60 C.", evidence="[[Run C]]"), encoding="utf-8")
        initial = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        for args in (("--project", "Films", "--recall", "Arc"), ("--discover", "Arc"),
                     ("--project", "Films", "--experience", "Arc")):
            result = self.cli(*args)
            for expected in ("v3", "verified", "dry films", "60 C", "[[Run C]]", "Thermal.md L12"):
                self.assertIn(expected, result)
            for unwanted in ("40 C", "50 C", "[[Measurements"):
                self.assertNotIn(unwanted, result)
        listing = self.cli("--project", "Films", "--decision")
        self.assertIn("cooling v3", listing)
        self.assertNotIn("v2", listing)
        history = self.cli("--project", "Films", "--decision", "COOLING")
        self.assertIn("[latest] cooling v3", history)
        self.assertIn("[history] cooling v1", history)
        self.assertLess(history.index("60 C"), history.index("50 C"))
        self.assertIn("[[Measurements#Run A]]", history)
        self.assertEqual(initial, {p: p.stat().st_mtime_ns for p in self.root.rglob("*")})

    def test_previous_wording_only_returns_latest_pointer(self):
        self.topic.write_text("## Protocol\nThe stale shortcut was OldSetting.\n" +
                              entry(claim="OldSetting enabled.") + "\n" +
                              entry(2, "unresolved", "Repeat after changing the holder."), encoding="utf-8")
        result = self.cli("--project", "Film", "--recall", "OldSetting")
        self.assertIn("previous wording", result)
        self.assertIn("--decision cooling", result)
        self.assertIn("unresolved", result)
        self.assertNotIn("OldSetting", result)
        self.assertNotIn("enabled", result)
        self.assertNotIn("OldSetting", self.cli("--experience", "OldSetting"))

    def test_rejected_and_superseded_return_references_only(self):
        for state in ("rejected", "superseded"):
            self.topic.write_text("## Protocol\n" + entry() + "\n" +
                                  entry(2, state, "Arc always wins."), encoding="utf-8")
            for result in (context.recall(self.film, "Arc"),
                           retrieval.experience(self.targets, None, "Arc", {}, 720)):
                self.assertIn(state, result)
                self.assertIn("[retired]", result)
                self.assertNotIn("wins", result)
                self.assertNotIn("needs cooling", result)
            self.assertIn("wins", decisions.history(self.film, "cooling", 1200))

    def test_non_final_states_remain_explicit_and_oldest_version_is_not_promoted(self):
        for state in ("hypothesis", "preliminary", "unresolved"):
            self.topic.write_text("## Protocol\n" + entry(state=state), encoding="utf-8")
            result = context.recall(self.film, "Arc")
            self.assertIn(state, result)
            self.assertNotIn("verified", result)
        self.topic.write_text("## Protocol\n" + entry() + "\n" +
                              entry(2, "unresolved", "Arc needs replication."), encoding="utf-8")
        self.assertIn("unresolved", context.recall(self.film, "Arc"))
        self.assertNotIn("verified", context.recall(self.film, "Arc"))

    def test_same_id_in_other_project_is_independent(self):
        self.other.write_text("## Protocol\n" + entry(claim="Arc for powder.", scope="powder"), encoding="utf-8")
        scoped = self.cli("--discover", "Arc", "--scope", "Film")
        self.assertNotIn("powder", scoped)
        mixed = self.cli("--experience", "Arc", "--project", "Grains")
        self.assertIn("[local] Powder", mixed)
        self.assertIn("[peer] Film", mixed)
        self.assertLess(mixed.index("powder."), mixed.index("dry films"))
        self.assertNotIn("powder", self.cli("--project", "Film", "--decision", "cooling"))

    def test_conflicts_and_malformed_records_do_not_expose_fallback_claims(self):
        for invalid in (entry(), entry(3), entry(2, day="2026-05-31"), entry(2, scope="other"),
                        entry(2, state="accepted"), entry(2, day="2025-02-29"), entry(2, evidence="TBD"),
                        entry(2, claim=" "), entry(2, scope=""), entry(2).split("> Evidence")[0],
                        entry(2) + "> except when wet\n",
                        "## Different heading\n" + entry(2)):
            with self.subTest(invalid=invalid):
                self.topic.write_text("## Protocol\n" + entry() + "\n" + invalid, encoding="utf-8")
                with self.assertRaises(ValueError):
                    context.recall(self.film, "Arc")
        self.assertIn("changed scope", self.cli("--discover", "Arc", fail=True))
        self.assertIn("Film", self.cli("--project", "Film", "--connect"))
        self.assertIn("No current match", self.cli("--discover", "Arc", "--scope", "Powder"))

    def test_archived_examples_quotes_logs_and_hidden_sections_are_inert(self):
        sample = entry(key="discard")
        self.topic.write_text("# Examples\n~~~md\n" + sample + "~~~\n<!--\n" + sample + "-->\n"
                              + "%%\n" + sample + "%%\n" + sample.replace("> ", ">> ") +
                              "## 已废弃\n### Inner\n" + sample + "<!-- more -->\n## Further\n" + sample,
                              encoding="utf-8")
        for name in ("rejected", "draft", "archived", "superseded", "withdrawn", "已否定"):
            self.write(f"Film/topics/{name}.md", f"---\nstatus: {name}\n---\n" + sample + "Arc secret")
        self.write("Film/logs/2026-06-01.md", sample)
        self.assertIn("No explicit decisions", decisions.history(self.film, "", 480))
        self.assertEqual(retrieval.search(self.targets, "Arc", {}), [])

    def test_chinese_fields_and_multiple_ids_in_a_single_section(self):
        text = (entry(key="first") + "\n" + entry(key="second", claim="Arc might melt."))
        self.topic.write_text("## Method\n" + text.replace("Scope:", "范围：").replace("Claim:", "判断：")
                              .replace("Evidence:", "依据："), encoding="utf-8")
        result = context.recall(self.film, "Arc")
        self.assertIn("Multiple matches", result)
        self.assertNotIn("might melt", result)
        self.assertEqual(len(retrieval.search(self.targets, "Arc", {})), 2)

    def test_limited_budget_does_not_cut_a_condition_in_half(self):
        self.topic.write_text("# Test\n" + entry(claim="Arc is suitable " + "sometimes " * 40 + "except on steel."),
                              encoding="utf-8")
        result = context.recall(self.film, "Arc", 160)
        self.assertLessEqual(len(result), 160)
        self.assertNotIn("is suitable", result)
        self.assertIn("--decision cooling", result)
        result = decisions.history(self.film, "cooling", 160)
        self.assertIn("--max-chars", result)
        self.assertLessEqual(len(result), 160)
        self.assertNotIn("is suitable", result)

    def test_default_overview_is_current_but_raw_section_and_history_are_auditable(self):
        source = ("# Film\n## Thresholds\nOld explanation.\n" + entry(key="gate", claim="Old threshold.") +
                  "\n" + entry(2, key="gate", claim="New threshold.") +
                  "\n## Other\n" + entry(key="obsolete", state="rejected", claim="Withdrawn proposal.") +
                  "\n## Next\nNext action\n")
        self.film.write_text(source, encoding="utf-8")
        default = self.cli("--project", "Film")
        self.assertNotIn("Old threshold", default)
        self.assertNotIn("Old explanation", default)
        self.assertNotIn("Withdrawn proposal", default)
        self.assertIn("New threshold", default)
        self.assertIn("Next action", default)
        self.assertIn("rejected", default)
        self.assertIn("Old threshold", self.cli("--project", "Film", "--section", "Thresholds"))
        self.assertEqual(self.film.read_text(encoding="utf-8"), source)
        self.assertIn("Home.md L9", self.cli("--project", "Film", "--recall", "threshold"))

    def test_repeated_headings_do_not_hide_other_sections(self):
        self.topic.write_text("## Method\n" + entry() + "\n## Method\nIndependent observation.",
                              encoding="utf-8")
        self.assertIn("Independent observation", context.recall(self.film, "Independent"))
