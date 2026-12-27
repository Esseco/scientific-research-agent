"""Read bounded local handoff evidence. Never extract or execute a package."""

import hashlib
import json
import re
import stat
import zipfile
from pathlib import Path

MAX_MEMBER = 8 * 1024 * 1024
MAX_PAYLOAD = 128 * 1024 * 1024
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_ENTRIES = 20000
IDENTITY = ("bundle_id", "plan_checksum", "config_version", "model_version")
DIGEST = re.compile("[0-9a-f]{64}")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(items):
    obj = dict(items)
    require(len(obj) == len(items), "duplicate JSON key")
    return obj


def document(data):
    result = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_object)
    require(isinstance(result, dict), "expected a JSON object")
    return result


def read_note(path):
    require(path.stat().st_size <= MAX_MEMBER, f"metadata too large: {path}")
    return document(path.read_bytes())


def clean_path(name):
    require(isinstance(name, str) and "\\" not in name and ":" not in name
            and all(part not in ("", ".", "..") for part in name.split("/"))
            and all(ord(c) >= 32 for c in name), f"invalid relative path: {name!r}")
    return name


def source_path(name, repositories):
    """Only explicit component prefixes or exact portable filenames are aliases."""
    matches = set()
    for label, spec in repositories.items():
        target = spec.get("files", {}).get(name.rsplit("/", 1)[-1])
        if target:
            matches.add((label, target))
        for prefix, root in spec.get("prefixes", {}).items():
            _, sep, tail = ("/" + name).partition("/" + prefix)
            if sep:
                matches.add((label, clean_path(root + tail)))
    require(len(matches) <= 1, f"ambiguous source mapping: {name}")
    return next(iter(matches), None)


def checked_members(archive, kind, select):
    """Check the inventory and authenticate the bytes used for this comparison."""
    entries = archive.infolist()
    require(len(entries) <= MAX_ENTRIES, "too many ZIP entries")
    names = {}
    for item in entries:
        name = clean_path(item.orig_filename)
        require(name == item.filename and name not in names
                and not stat.S_ISLNK(item.external_attr >> 16), f"invalid ZIP entry: {name}")
        names[name] = item
    manifest = names.pop("transfer_manifest.json", None)
    require(manifest and manifest.file_size <= MAX_MEMBER, "missing or oversized manifest")
    info = document(archive.read(manifest))
    require(type(info.get("schema")) is int and info["schema"] == 1 and info.get("kind") == kind
            and isinstance(info.get("files"), list), "unsupported transfer manifest")
    expected = {}
    for row in info["files"]:
        require(isinstance(row, dict), "invalid file description")
        name = clean_path(row.get("path"))
        require(name in names and name not in expected and type(row.get("size")) is int
                and row["size"] == names[name].file_size
                and DIGEST.fullmatch(str(row.get("sha256"))), f"invalid manifest entry: {name}")
        expected[name] = row["sha256"]
    require(names.keys() == expected.keys(), "unlisted archive contents")
    total = 0
    for name, item in sorted(names.items()):
        if select(name):
            total += item.file_size
            require(item.file_size <= MAX_MEMBER and total <= MAX_PAYLOAD, "source size limit")
            data = archive.read(item)
            require(hashlib.sha256(data).hexdigest() == expected[name], f"checksum failed: {name}")
            yield name, data, expected[name]


def identifier(key, value):
    if value is not None:
        require(isinstance(value, str) and re.fullmatch(r"[\w.+@:-]{1,256}", value), f"invalid {key}")
    return value


def identity(obj):
    return {key: identifier(key, obj[key]) for key in IDENTITY if obj.get(key) is not None}


def record_status(value):
    """Keep short state identifiers only, never copy free-form diagnostic objects."""
    if value is None:
        return None
    states = value if isinstance(value, list) else [value]
    require(len(states) <= 64 and all(isinstance(s, str) and re.fullmatch(r"[a-zA-Z][\w-]{0,63}", s)
                                      for s in states), "invalid status field")
    return value


def archive_evidence(path, repositories, fingerprints):
    """Keep all Python variants, even for multiple copies of the same repository path."""
    row = {"archive": str(path), "batch": {}, "sources": {}, "unmapped": {}}
    require(path.stat().st_size <= MAX_ARCHIVE, f"archive too large: {path}")
    with path.open("rb") as stream:
        row["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        with zipfile.ZipFile(stream) as archive:
            def selected(name):
                return name.endswith(".py") or name in ("batch.json", "submission_plan.json")

            for name, data, sha in checked_members(archive, "inputs", selected):
                if name == "batch.json":
                    row["batch"] = identity(document(data))
                if not name.endswith(".py"):
                    continue
                match = source_path(name, repositories)
                if not match:
                    row["unmapped"][name] = sha
                    continue
                label, target = match
                variants = row["sources"].setdefault(label, {}).setdefault(target, {})
                variants.setdefault(sha, []).append(name)
                fingerprints[sha] = hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()
    return row


def result_evidence(path):
    require(path.stat().st_size <= MAX_ARCHIVE, f"result archive too large: {path}")
    with zipfile.ZipFile(path) as archive:
        for _, data, _ in checked_members(archive, "results", lambda n: n == "result_summary.json"):
            summary = document(data)
            key = identity(summary)
            require(len(key) == len(IDENTITY), "incomplete result identity")
            return {"path": str(path), "batch": key, "status": record_status(summary.get("status"))}
    raise ValueError(f"missing result summary: {path}")


def receipt_evidence(path):
    note = read_note(path)
    sha = note.get("archive_sha256")
    jobs = note.get("jobs")
    require(isinstance(sha, str) and DIGEST.fullmatch(sha) and isinstance(jobs, dict),
            f"invalid submission receipt: {path}")
    submitted = []
    for entry in jobs.values():
        require(isinstance(entry, dict), f"invalid job record: {path}")
        if entry.get("status") == "submitted":
            job = str(entry.get("job_id", ""))
            require(re.fullmatch(r"[0-9]+(?:_[0-9]+)?", job), f"invalid job id: {path}")
            submitted.append(job)
    return {"path": str(path), "sha256": sha, "jobs": sorted(set(submitted))}


def registry_entries(runs):
    path = runs / "submission_index.json"
    if not path.is_file():
        return []
    note = read_note(path)
    require(note.get("schema_version") == 1, f"unknown submission index: {path}")
    entries = []
    for section, archive in (("relax_mc_batches", "input_archive"), ("handoffs", "upload_archive")):
        require(isinstance(note.get(section, []), list), f"invalid submission index section: {section}")
        for item in note.get(section, []):
            require(isinstance(item, dict) and isinstance(item.get(archive) or {}, dict),
                    f"invalid submission index entry: {section}")
            location = item.get(archive) or {}
            relative = location.get("relative_path")
            if relative:
                require(isinstance(relative, str), "invalid archive location")
                entries.append({"relative": clean_path(relative.replace("\\", "/")),
                                "status": record_status(item.get("status")),
                                "sha256": location.get("sha256"),
                                "bundle_id": identifier("bundle_id", item.get("bundle_id")),
                                "path": str(path)})
    return entries


def contained(path, root):
    resolved = path.resolve(strict=True)
    require(resolved == path.absolute(), f"redirected evidence path: {path}")
    require(resolved.is_relative_to(root), f"evidence outside configured root: {path}")
    return resolved


def receipt_paths(runs):
    # Validate each directory before descending, including Windows junctions.
    pending = list(runs.glob("epoch*/evidence/verified_results"))
    while pending:
        folder = contained(pending.pop(), runs)
        for path in folder.iterdir():
            if path.is_dir():
                pending.append(path)
            elif path.name == "submission_receipt.json":
                yield contained(path, runs)


def nearby_jobs(archive):
    """A scheduler receipt beside a staged ZIP is a lead, not a content binding."""
    hints = []
    for path in sorted(archive.parent.glob(".hpc-*.jsonl")):
        contained(path, archive.parent)
        require(path.stat().st_size <= MAX_MEMBER, f"oversized scheduler record: {path}")
        events = [document(line) for line in path.read_bytes().splitlines() if line.strip()]
        if len(events) != 2:
            continue
        intent, submitted = events
        remote = str(intent.get("directory", "")).rstrip("/").split("/")[-1]
        job = str(submitted.get("job", ""))
        if (intent.get("status") == "intent" and submitted.get("status") == "submitted"
                and remote == archive.parent.name and re.fullmatch(r"[0-9]+(?:_[0-9]+)?", job)):
            hints.append({"path": str(path), "job": job, "staged": str(archive)})
    return hints


def collect(settings, repositories):
    """Results prove a batch identity. Only receipt hashes bind submissions to bytes."""
    rows, receipts, results, fingerprints = [], [], [], {}
    paths = set()
    for root in settings["roots"]:
        for runs in sorted(root.glob("*/runs")):
            if not runs.is_dir():
                continue
            contained(runs, root)
            if (runs / "submission_index.json").is_file():
                contained(runs / "submission_index.json", root)
            entries = registry_entries(runs)
            archives = set(runs.glob("epoch*/delivery/*/*_input/inputs.zip"))
            for entry in entries:
                relative = entry["relative"]
                if re.fullmatch(r"epoch[0-9]+/(?:epoch[0-9]+/)?delivery/[^/]+/[^/]+/inputs\.zip", relative):
                    path = runs / relative
                    if path.is_file():
                        archives.add(path)
            for path in sorted(archives):
                path = contained(path, root)
                require(path not in paths, f"duplicate input: {path}")
                paths.add(path)
                row = archive_evidence(path, repositories, fingerprints)
                relative = path.relative_to(runs)
                row.update(project=runs.parent.name, epoch=relative.parts[0],
                           scope=str(runs), label=path.parent.name)
                row["registry"] = [e for e in entries if e["relative"] == relative.as_posix()]
                require(all(not e["bundle_id"] or e["bundle_id"] == row["batch"].get("bundle_id")
                            for e in row["registry"]), f"conflicting registered bundle: {path}")
                require(all(e["sha256"] is None or e["sha256"] == row["sha256"]
                            for e in row["registry"]), f"conflicting registered digest: {path}")
                rows.append(row)
            for path in sorted(runs.glob("epoch*/delivery/relax_mc/*_output/results.zip")):
                evidence = result_evidence(contained(path, root))
                evidence.update(scope=str(runs), epoch=path.relative_to(runs).parts[0])
                results.append(evidence)
            for path in sorted(receipt_paths(runs)):
                receipt = receipt_evidence(path)
                if not receipt["jobs"]:
                    continue
                receipt.update(scope=str(runs), epoch=path.relative_to(runs).parts[0])
                receipts.append(receipt)
    for entry in settings.get("extra_inputs", []):
        path = entry["path"]
        require(path not in paths, f"duplicate input: {path}")
        paths.add(path)
        row = archive_evidence(path, repositories, fingerprints)
        project, epoch = entry.get("project", "external"), entry.get("epoch", "")
        scope = ""
        candidates = []
        if "project" in entry:
            candidates = [r for r in rows if r["project"] == project and r["epoch"] == epoch
                          and not r.get("staging_only")]
            scopes = {r["scope"] for r in candidates}
            require(len(scopes) == 1, f"unknown or ambiguous staging scope: {path}")
            scope, = scopes
        copies = [r for r in candidates if r["sha256"] == row["sha256"]]
        if len(copies) == 1:
            row = copies[0]
        else:
            if candidates and not copies:
                require(len(row["batch"]) == len(IDENTITY)
                        and any(r["batch"] == row["batch"] for r in candidates),
                        f"staged input has no matching archive or batch: {path}")
            row.update(project=project, epoch=epoch, scope=scope, label=path.parent.name,
                       registry=[], staging_only=True)
            rows.append(row)
        row.setdefault("staging", []).append(str(path))
        row.setdefault("job_hints", []).extend(nearby_jobs(path))
    require(rows, "no input archives found in configured scope")
    for row in rows:
        row["results"] = [r for r in results if r["scope"] == row["scope"]
                          and r["epoch"] == row["epoch"] and r["batch"] == row["batch"]]
        row["receipts"] = [r for r in receipts if r["sha256"] == row["sha256"]
                           and (r["scope"], r["epoch"]) == (row["scope"], row["epoch"])]
    unlinked = [r for r in receipts if not any(r in row["receipts"] for row in rows)]
    return {"runs": rows, "unlinked_receipts": unlinked, "fingerprints": fingerprints}
