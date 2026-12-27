from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from scripts import provenance as cli, provenance_git as history, provenance_inputs as evidence


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value).encode()


BATCH = dict(bundle_id="bundle-one", plan_checksum="a" * 64, config_version="fine", model_version="v2")
ENGINE = "runtime/engine/step.py"
MAPPED = "src/engine/step.py"


def package(path, files, kind="inputs", amend=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {"schema": 1, "kind": kind, "files": [
        {"path": name, "size": len(data), "sha256": digest(data)} for name, data in files.items()
    ]}
    if amend:
        amend(manifest)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        archive.writestr("transfer_manifest.json", encoded(manifest))
    return digest(path.read_bytes())


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.runs = self.root / "Study" / "runs"
        self.work = self.runs / "epoch1" / "delivery" / "relax_mc"
        self.archive = self.work / "Batch_input" / "inputs.zip"
        self.config = {"roots": [self.root]}
        self.specs = {"Engine": {"prefixes": {"runtime/engine/": "src/engine/"},
                                 "files": {"portable.py": MAPPED}}}

    def collect(self):
        return evidence.collect(self.config, self.specs)

    def note(self, relative, obj):
        dest = self.runs / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(encoded(obj))
        return dest

    def receipt(self, sha, job="101"):
        return self.note("epoch1/evidence/verified_results/set/part/submission_receipt.json",
                         {"archive_sha256": sha, "jobs": {
                             "launch.sh": {"job_id": job, "status": "submitted"},
                             "retry.sh": {"job_id": "102", "status": "failed"}}})

    def test_two_variants_share_batch_result_but_only_one_submission_and_registration(self):
        files = {"batch.json": encoded(BATCH), ENGINE: b"old"}
        first = package(self.archive, files)
        other = self.work / "Batch_alt_input" / "inputs.zip"
        second = package(other, {**files, ENGINE: b"new"})
        self.receipt(second)
        self.note("submission_index.json", {"schema_version": 1, "relax_mc_batches": [
            {"bundle_id": BATCH["bundle_id"], "status": "prepared",
             "input_archive": {"relative_path": self.archive.relative_to(self.runs).as_posix()}}]})
        package(self.work / "Batch_output" / "results.zip",
                {"result_summary.json": encoded(dict(BATCH, status="completed"))}, "results")
        index = self.collect()
        a, b = [next(r for r in index["runs"] if r["sha256"] == sha) for sha in (first, second)]
        self.assertEqual(a["registry"][0]["status"], "prepared")
        self.assertEqual(a["receipts"], [])
        self.assertEqual(b["registry"], [])
        self.assertEqual(b["receipts"][0]["jobs"], ["101"])
        self.assertTrue(a["results"])
        self.assertEqual(a["results"], b["results"])
        self.assertEqual(index["unlinked_receipts"], [])
        changes = cli.package_diff(index, [first[:9], second[:9]])
        self.assertEqual(changes["python_changes"], {ENGINE: {"left": digest(b"old"), "right": digest(b"new")}})

    def test_different_model_or_epoch_does_not_bind_receipts_or_results(self):
        sha = package(self.archive, {"batch.json": encoded(BATCH), ENGINE: b"x"})
        self.receipt("c" * 64)
        self.note("epoch2/evidence/verified_results/part/submission_receipt.json",
                  {"archive_sha256": sha, "jobs": {"script": {"job_id": 234, "status": "submitted"}}})
        package(self.work / "Batch_output" / "results.zip",
                {"result_summary.json": encoded(dict(BATCH, model_version="v3"))}, "results")
        index = self.collect()
        self.assertEqual(len(index["unlinked_receipts"]), 2)
        self.assertFalse(index["runs"][0]["receipts"])
        self.assertFalse(index["runs"][0]["results"])

    def test_failed_only_receipts_never_count_as_submissions(self):
        sha = package(self.archive, {ENGINE: b"x"})
        self.note("epoch1/evidence/verified_results/set/submission_receipt.json", {
            "archive_sha256": sha, "jobs": {"script": {"status": "failed", "job_id": "987"}}})
        index = self.collect()
        self.assertEqual(index["runs"][0]["receipts"], [])
        self.assertEqual(index["unlinked_receipts"], [])
        summary = cli.overview(dict(index, repositories={}, references=[]))
        self.assertEqual(summary["submitted_by_digest"], 0)

    def test_reject_free_text_in_status_or_identity_fields(self):
        package(self.archive, {"batch.json": encoded(BATCH), ENGINE: b"x"})
        for status in ({"diagnostics": "private text"}, "too long " * 20, ["valid", ["nested"]]):
            package(self.work / "Batch_output" / "results.zip",
                    {"result_summary.json": encoded(dict(BATCH, status=status))}, "results")
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "status field"):
                self.collect()
        with self.assertRaisesRegex(ValueError, "bundle_id"):
            evidence.identity({"bundle_id": "Free text\nwith unrelated prose"})
        self.assertEqual(evidence.record_status(["prepared", "results_synced"]),
                         ["prepared", "results_synced"])

    def test_directory_clues_stay_separate_from_content_bindings(self):
        package(self.archive, {ENGINE: b"x"})
        stage = self.root / "staged" / "Batch_input" / "inputs.zip"
        stage.parent.mkdir(parents=True)
        stage.write_bytes(self.archive.read_bytes())
        self.config["extra_inputs"] = [{"path": stage, "project": "Study", "epoch": "epoch1"}]
        for key, remote in (("match", "Batch_input"), ("other", "Other_input")):
            note = stage.parent / f".hpc-{key}.jsonl"
            note.write_bytes(encoded({"status": "intent", "directory": f"/data/{remote}"})
                             + b"\n" + encoded({"status": "submitted", "job": "42"}))
        row, = self.collect()["runs"]
        self.assertEqual([hint["job"] for hint in row["job_hints"]], ["42"])
        self.assertEqual(row["receipts"], [])
        self.config["extra_inputs"] = [{"path": stage}]
        self.receipt(digest(stage.read_bytes()))
        original, external = self.collect()["runs"]
        self.assertNotIn("job_hints", original)
        self.assertTrue(original["receipts"])
        self.assertFalse(external["receipts"])
        self.assertEqual(external["project"], "external")
        self.config["extra_inputs"] = [{"path": stage, "project": "Study", "epoch": "epoch2"}]
        with self.assertRaisesRegex(ValueError, "staging scope"):
            self.collect()

    def test_staging_scope_requires_exact_digest_or_complete_batch(self):
        package(self.archive, {"batch.json": encoded(BATCH), ENGINE: b"x"})
        stage = self.root / "staged" / "Fixed_input" / "inputs.zip"
        self.config["extra_inputs"] = [{"path": stage, "project": "Study", "epoch": "epoch1"}]
        package(stage, {"batch.json": encoded(BATCH), ENGINE: b"fixed"})
        primary, variant = self.collect()["runs"]
        self.assertEqual(variant["scope"], primary["scope"])
        self.assertTrue(variant["staging_only"])
        self.assertNotEqual(primary["sha256"], variant["sha256"])
        package(stage, {"batch.json": encoded({"bundle_id": BATCH["bundle_id"]}), ENGINE: b"fixed"})
        with self.assertRaisesRegex(ValueError, "no matching archive or batch"):
            self.collect()

    def test_refuse_redirects_to_another_project_or_epoch_within_same_root(self):
        sha = package(self.archive, {ENGINE: b"x"})
        receipt = self.receipt(sha)
        real_resolve = Path.resolve
        other_runs = self.root / "Other" / "runs"
        cross_epoch = self.runs / "epoch2" / "evidence" / "verified_results"
        for alias, actual in ((self.runs, other_runs), (receipt.parents[2], cross_epoch),
                              (receipt, other_runs / "submission_receipt.json"),
                              (self.archive, other_runs / "inputs.zip")):
            def redirect(path, *args, **kwargs):
                return actual if path == alias else real_resolve(path, *args, **kwargs)
            with self.subTest(alias=alias), patch.object(Path, "resolve", redirect), \
                    self.assertRaisesRegex(ValueError, "redirected"):
                self.collect()

    def test_explicit_nested_registration_and_bundle_conflict(self):
        nested = self.runs / "epoch1/epoch1/delivery/transfers/Train_input/inputs.zip"
        package(nested, {"batch.json": encoded(BATCH), ENGINE: b"x"})
        item = {"upload_archive": {"relative_path": nested.relative_to(self.runs).as_posix()}}
        self.note("submission_index.json", {"schema_version": 1, "handoffs": [item]})
        self.assertEqual(self.collect()["runs"][0]["archive"], str(nested))
        self.note("submission_index.json", {"schema_version": 1, "handoffs": [dict(item, bundle_id="other")]})
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.collect()
        item["upload_archive"]["sha256"] = "0" * 64
        self.note("submission_index.json", {"schema_version": 1, "handoffs": [item]})
        with self.assertRaisesRegex(ValueError, "registered digest"):
            self.collect()

    def test_unmapped_generated_code_is_visible_but_never_a_git_match(self):
        package(self.archive, {"batch.json": encoded(dict(BATCH, source_version="abcdef0")),
                               "notruntime/engine/step.py": b"x", "alt/step.py": b"y"})
        row, = self.collect()["runs"]
        self.assertEqual(row["sources"], {})
        self.assertEqual(len(row["unmapped"]), 2)
        self.assertNotIn("source_version", row["batch"])

    def test_refuse_corrupt_missing_duplicate_or_unlisted_source_metadata(self):
        for mutate in (lambda m: m["files"][0].update(sha256="f" * 64),
                       lambda m: m["files"][0].update(size=900),
                       lambda m: m["files"].append(m["files"][0]),
                       lambda m: m["files"].clear(),
                       lambda m: m.update(kind="results")):
            with self.subTest(mutate=mutate):
                package(self.archive, {ENGINE: b"body"}, amend=mutate)
                with self.assertRaises(ValueError):
                    self.collect()
        package(self.archive, {"batch.json": b'{"x":1,"x":2}'})
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            self.collect()

    def test_refuse_unsafe_names_oversize_and_ambiguous_mappings(self):
        for name in ("../bad.py", "/bad.py", "C:/bad.py", r"nested\bad.py", "a//b.py"):
            package(self.archive, {name: b"x"})
            with self.assertRaisesRegex(ValueError, "relative path"):
                self.collect()
        package(self.archive, {ENGINE: b"x" * 2048})
        with patch.object(evidence, "MAX_MEMBER", 1024):
            with self.assertRaisesRegex(ValueError, "size limit"):
                self.collect()
        self.specs["Conflicting"] = {"files": {"step.py": "step.py"}}
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.collect()
        with self.assertRaisesRegex(ValueError, "outside"):
            evidence.contained(self.root, self.runs)


class ProvenanceCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.repository = cls.root / "code"
        cls.repository.mkdir()

        def git(*args):
            return subprocess.check_output(["git", "-C", str(cls.repository), *args],
                                           stderr=subprocess.PIPE).decode().strip()

        def commit():
            git("add", ".")
            git("-c", "user.name=Example", "-c", "user.email=example@example.org",
                "-c", "commit.gpgsign=false", "commit", "-qm", "example")
            return git("rev-parse", "HEAD")

        git("init", "-q")
        git("config", "core.autocrlf", "false")
        engine = cls.repository / MAPPED
        engine.parent.mkdir(parents=True)
        engine.write_bytes(b"old\n")
        cls.first = commit()
        (cls.repository / "notes.md").write_bytes(b"different outside mapped sources")
        cls.parent = commit()
        engine.write_bytes(b"new\n")
        (cls.repository / "test.py").write_bytes(b"test\n")
        cls.change = commit()
        engine.write_bytes(b"dirty\n")
        cls.config = cls.root / "provenance.local.toml"
        cls.config.write_text('roots = ["data"]\n[repositories.Engine]\npath = "code"\n'
                              '[repositories.Engine.prefixes]\n"runtime/engine/" = "src/engine/"\n'
                              '[repositories.Engine.files]\n"portable.py" = "src/engine/step.py"\n',
                              encoding="utf-8")
        cls.work = cls.root / "data/Study/runs/epoch1/delivery/transfers"
        cls.old = package(cls.work / "Old_input/inputs.zip", {ENGINE: b"old\n"})
        cls.new = package(cls.work / "New_input/inputs.zip", {ENGINE: b"new\r\n"})
        (cls.root / "Evidence.md").write_text(
            f"# Preparation\nPrivate text {cls.change[:9]} for {cls.new}.\nLater job 678.\n",
            encoding="utf-8")
        with cls.config.open("a", encoding="utf-8") as stream:
            stream.write(f'[[references]]\nrepository = "Engine"\ncommit = "{cls.change[:9]}"\n'
                         f'path = "Evidence.md"\nfirst = 1\nlast = 2\narchive_sha256 = "{cls.new}"\n')
        cls.mixed = package(cls.work / "Mixed_input/inputs.zip",
                            {"a/portable.py": b"old\n", "b/portable.py": b"new\n"})
        package(cls.work / "Dirty_input/inputs.zip", {ENGINE: b"dirty\n"})
        package(cls.work / "Unknown_input/inputs.zip", {"other.py": b"old\n"})
        receipt = cls.work.parents[1] / "evidence/verified_results/submission_receipt.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_bytes(encoded({"archive_sha256": "e" * 64,
                                     "jobs": {"script": {"job_id": "321", "status": "submitted"}}}))
        cls.dest = cls.config.with_suffix(".index.json")
        cfg, sha = cli.settings(cls.config)
        cls.index = cli.rebuild(cfg, sha, cls.dest)

    def query(self, *args):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            cli.main(["--config", str(self.config), "--json", *args])
        return json.loads(stdout.getvalue())

    def test_changes_use_blobs_not_head_or_dirty_worktree_and_show_partial_coverage(self):
        result = self.query("--repo", "Engine", "--change", self.change[:9])
        self.assertEqual(result["change"]["parent"], self.parent)
        runs = {r["label"]: r for r in result["runs"]}
        self.assertEqual({k: v["change"]["status"] for k, v in runs.items()}, {
            "Old_input": "before", "New_input": "after", "Mixed_input": "mixed",
            "Dirty_input": "other", "Unknown_input": "unobserved"})
        self.assertEqual(runs["New_input"]["change"]["unobserved"], ["test.py"])
        self.assertEqual(runs["New_input"]["sources"]["Engine"]["eol"], [self.change])
        matches = runs["Old_input"]["sources"]["Engine"]["bytes"]
        self.assertCountEqual(matches, [self.first, self.parent])
        self.assertEqual((self.repository / MAPPED).read_bytes(), b"dirty\n")

    def test_file_query_keeps_distinct_task_copies_and_job_query_never_guesses(self):
        result = self.query("--run", "mixed", "--repo", "Engine", "--file", MAPPED)
        details = result["runs"][0]["sources"]["Engine"]
        self.assertEqual(len(details["variants"]), 2)
        self.assertFalse(details["bytes"] or details["eol"])
        self.assertEqual(details["file_matches"][digest(b"new\n")]["bytes"], [self.change])
        old = self.query("--repo", "Engine", "--file", MAPPED, "--commit", self.first)
        self.assertCountEqual([r["sha256"] for r in old["runs"]], [self.old, self.mixed])
        narrowed = self.query("--repo", "Engine", "--file", MAPPED, "--change", self.change)
        self.assertEqual(narrowed["change"]["files"], [MAPPED])
        self.assertEqual(len(narrowed["runs"]), 4)
        self.assertEqual(self.query("--job", "321")["runs"], [])
        self.assertEqual(len(self.query("--job", "321")["unlinked"]), 1)
        self.assertEqual(self.query("--job", "32")["unlinked"], [])

    def test_bound_passage_is_a_pointer_without_prose_or_automatic_job_links(self):
        reference, = self.query("--run", "New_input")["references"]
        self.assertEqual(reference["commit"], self.change)
        self.assertEqual(reference["archive_sha256"], self.new)
        self.assertNotIn("Private text", self.dest.read_text(encoding="utf-8"))
        self.assertFalse(self.query("--run", "Old_input")["references"])
        self.assertFalse(self.query("--job", "678", "--repo", "Engine",
                                    "--change", self.change)["references"])
        cfg, _ = cli.settings(self.config)
        ref, = cfg["references"]
        for invalid in ({"first": 1, "last": 1}, {"commit": self.first},
                        {"archive_sha256": self.old}, {"job": "678"}, {"last": 200}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                cli.read_reference(ref | invalid, cfg["repositories"])
        updated = cli.read_reference(ref | {"last": 3, "job": "678"}, cfg["repositories"])
        self.assertEqual(updated["job"], "678")
        self.assertNotEqual(reference["excerpt_sha256"], updated["excerpt_sha256"])

    def test_read_only_queries_and_isolated_python(self):
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        result = self.query("--repo", "Engine", "--commit", self.parent[:8])
        self.assertEqual([r["sha256"] for r in result["runs"]], [self.old])
        run = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", cli.__file__,
                              "--config", str(self.config), "--compare", self.old[:10], self.new[:10]],
                             cwd=self.root, capture_output=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn(ENGINE, run.stdout)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob("*")})

    def test_exact_scope_cannot_widen_to_another_study_or_epoch(self):
        self.assertEqual(len(self.query("--project", "Study", "--run", "epoch1")["runs"]), 5)
        self.assertFalse(self.query("--project", "Stud", "--run", "epoch1")["runs"])
        self.assertFalse(self.query("--job", "321", "--project", "Other")["unlinked"])
        self.assertFalse(self.query("--project", "Other", "--repo", "Engine",
                                    "--change", self.change)["references"])
        altered = {**self.index, "runs": [dict(self.index["runs"][0], epoch="epoch10")]}
        with patch.object(cli, "load_index", return_value=altered):
            self.assertFalse(self.query("--run", "epoch1")["runs"])
        with patch.object(cli, "load_index", return_value={**self.index, "revisions": {"Engine": []}}):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.query("--repo", "Engine", "--commit", self.change)

    def test_same_digest_cannot_override_project_job_or_commit_scope(self):
        row = next(r for r in self.index["runs"] if r["sha256"] == self.new)
        this = dict(row, receipts=[{"jobs": ["101", "105"]}])
        other = dict(row, project="Other", receipts=[{"jobs": ["222"]}])
        original = self.index["references"][0]
        another = dict(original, project="Other", job="222")
        own = dict(original, project="Study", job="101")
        index = dict(self.index, runs=[this, other], references=[original, another, own])
        with patch.object(cli, "load_index", return_value=index):
            self.assertEqual(self.query("--project", "Study", "--job", "101")["references"], [own])
            self.assertEqual(self.query("--job", "101")["runs"][0]["submitted"], [{"jobs": ["101"]}])
            self.assertEqual(self.query("--project", "Other")["references"], [another])
            self.assertFalse(self.query("--project", "Study", "--job", "222")["references"])
            self.assertFalse(self.query("--project", "Study", "--repo", "Engine",
                                        "--commit", self.parent)["references"])
        duplicate = dict(row, scope="/another/Study/runs")
        with patch.object(cli, "load_index", return_value=dict(index, runs=[this, duplicate])):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.query("--project", "Study")
        other_receipt = dict(index["unlinked_receipts"][0], scope="/another/Study/runs")
        with patch.object(cli, "load_index", return_value=dict(index, unlinked_receipts=[other_receipt])):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.query("--project", "Study", "--job", "321")
            self.assertEqual(self.query("--job", "321")["unlinked"], [other_receipt])

    def test_reject_invalid_combinations_and_untrusted_revision_syntax(self):
        for args in (["--repo", "Missing"], ["--change", self.change], ["--project", " "],
                     ["--repo", "Engine", "--commit", "HEAD~1"],
                     ["--repo", "Engine", "--change", self.first],
                     ["--compare", self.old, "1234"],
                     ["--compare", self.old, self.new, "--job", "321"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.query(*args)
        with self.assertRaisesRegex(ValueError, "settings changed"):
            cli.load_index(self.dest, "different")

    def test_failed_build_preserves_previous_index_and_cleans_temporary_file(self):
        before = self.dest.read_bytes()
        config, sha = cli.settings(self.config)
        contents = set(self.root.iterdir())
        with patch.object(cli, "collect", return_value={"runs": []}), \
                patch.object(cli, "scan_repository", return_value={}), \
                patch.object(cli.os, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                cli.rebuild(config, sha, self.dest)
        self.assertEqual(set(self.root.iterdir()), contents)
        self.assertEqual(self.dest.read_bytes(), before)

    def test_preview_snapshot_must_be_rebuilt_and_other_files_are_protected(self):
        config, sha = cli.settings(self.config)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "provenance.local.index.json"
            path.write_bytes(encoded(dict(self.index, format=cli.PREVIEW_FORMAT)))
            with self.assertRaisesRegex(ValueError, "Run --build"):
                cli.load_index(path, sha)
            with patch.object(cli, "collect", return_value={"runs": []}), \
                    patch.object(cli, "scan_repository", return_value={}):
                cli.rebuild(config, sha, path)
                self.assertEqual(cli.load_index(path, sha)["format"], cli.FORMAT)
                path.write_bytes(b'{"another": "document"}')
                with self.assertRaisesRegex(ValueError, "unrelated"):
                    cli.rebuild(config, sha, path)
                self.assertEqual(path.read_bytes(), b'{"another": "document"}')

    def test_eol_only_change_cannot_falsely_date_identical_code(self):
        blob = (digest(b"same"), digest(b"same"))
        obs = history.change_evidence({MAPPED: {blob[0]: ["step.py"]}},
                                      {blob[0]: blob[1]}, {"files": {MAPPED: (blob, blob)}})
        self.assertEqual(obs["status"], "same-content")


if __name__ == "__main__":
    unittest.main()
