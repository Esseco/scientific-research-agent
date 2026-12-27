"""Build and query a private, local snapshot of calculation input provenance."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import tomllib
import zipfile

if __package__:
    from .provenance_git import change_evidence, change_objects, revision, scan_repository
    from .provenance_inputs import DIGEST, MAX_MEMBER, clean_path, collect, require
else:
    if sys.flags.isolated:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    from provenance_git import change_evidence, change_objects, revision, scan_repository
    from provenance_inputs import DIGEST, MAX_MEMBER, clean_path, collect, require

FORMAT = "research-agent/provenance-v2"
PREVIEW_FORMAT = "research-agent/provenance-v1"


def settings(path):
    raw = path.read_bytes()
    config = tomllib.loads(raw.decode("utf-8-sig"))
    require(config.keys() <= {"roots", "extra_inputs", "repositories", "references"},
            "unknown provenance setting")
    repos = config.get("repositories")
    require(isinstance(repos, dict) and repos, "configure at least one repository")
    roots = config.get("roots", [])
    require(isinstance(roots, list) and all(isinstance(p, str) and p for p in roots), "invalid roots")
    config["roots"] = [(path.parent / p).resolve() for p in roots]
    extras = config.get("extra_inputs", [])
    require(isinstance(extras, list), "invalid extra_inputs")
    config["extra_inputs"] = []
    for item in extras:
        entry = {"path": item} if isinstance(item, str) else item
        require(isinstance(entry, dict) and set(entry) in ({"path"}, {"path", "project", "epoch"})
                and isinstance(entry["path"], str) and entry["path"], "invalid staging entry")
        if "project" in entry:
            require("/" not in clean_path(entry["project"]) and isinstance(entry["epoch"], str)
                    and re.fullmatch(r"epoch[0-9]+", entry["epoch"]), "invalid staging project or epoch")
        config["extra_inputs"].append(dict(entry, path=(path.parent / entry["path"]).resolve()))
    require(config["roots"] or config["extra_inputs"], "configure roots or extra_inputs")
    for label, spec in repos.items():
        require(isinstance(spec, dict) and spec.keys() <= {"path", "files", "prefixes"}
                and isinstance(spec.get("path"), str) and spec["path"], f"invalid repository: {label}")
        spec["path"] = (path.parent / spec["path"]).resolve()
        require(spec.get("files") or spec.get("prefixes"), f"missing source mappings: {label}")
        for key in ("files", "prefixes"):
            require(isinstance(spec.get(key, {}), dict), f"invalid {key}: {label}")
        for name, target in spec.get("files", {}).items():
            require("/" not in clean_path(name) and name.endswith(".py")
                    and clean_path(target).endswith(".py"), f"invalid file mapping: {name}")
        for prefix, target in spec.get("prefixes", {}).items():
            for part in (prefix, target):
                require(isinstance(part, str) and part.endswith("/") and clean_path(part[:-1]),
                        "directory mappings must end in /")
    refs = config.get("references", [])
    require(isinstance(refs, list), "references must be an array of tables")
    for ref in refs:
        require(isinstance(ref, dict) and ref.keys() <= {
            "repository", "commit", "path", "first", "last", "archive_sha256", "job", "project"
        } and ref.get("repository") in repos and isinstance(ref.get("path"), str)
                and isinstance(ref.get("commit"), str), "invalid evidence reference")
        ref["path"] = (path.parent / ref["path"]).resolve()
        if "project" in ref:
            require("/" not in clean_path(ref["project"]), "invalid reference project")
    return config, hashlib.sha256(raw).hexdigest()


def read_reference(ref, repositories):
    """Link exact mentions in a designated passage without indexing private prose."""
    path, first, last = ref["path"], ref["first"], ref["last"]
    require(type(first) is int and type(last) is int and 1 <= first <= last < first + 20,
            "specify a reference of 1 to 20 lines")
    require(path.suffix.lower() == ".md" and path.stat().st_size <= MAX_MEMBER,
            f"expected a small Markdown reference: {path}")
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    require(last <= len(lines), f"missing reference lines: {path}")
    excerpt = "\n".join(lines[first - 1:last])
    commit = revision(repositories[ref["repository"]]["path"], ref["commit"])
    tokens = re.findall(r"(?<![0-9a-z])[0-9a-f]{7,64}(?![0-9a-z])", excerpt.lower())
    require(any(commit.startswith(t) and t.startswith(ref["commit"].lower()) for t in tokens),
            f"commit not in designated reference: {path}")
    if "archive_sha256" in ref:
        sha = ref["archive_sha256"]
        require(isinstance(sha, str) and DIGEST.fullmatch(sha) and sha in tokens,
                f"archive digest not in designated reference: {path}")
    if "job" in ref:
        job = ref["job"]
        require(isinstance(job, str) and re.fullmatch(r"[0-9]+(?:_[0-9]+)?", job)
                and re.search(r"(?<![a-zA-Z0-9_])" + job + r"(?![a-zA-Z0-9_])", excerpt),
                f"job not in designated reference: {path}")
    return dict(ref, path=str(path), commit=commit,
                excerpt_sha256=hashlib.sha256(excerpt.encode()).hexdigest())


def rebuild(config, config_hash, destination):
    for root in config["roots"]:
        require(root.is_dir(), f"missing input root: {root}")
    repos = config["repositories"]
    snapshot = collect(config, repos)
    snapshot["files"] = {}
    snapshot["revisions"] = {}
    snapshot["repositories"] = {label: scan_repository(label, spec["path"], snapshot)
                                for label, spec in repos.items()}
    snapshot["references"] = [read_reference(r, repos) for r in config.get("references", [])]
    snapshot.update(format=FORMAT, config_sha256=config_hash,
                    built_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    if destination.exists():
        existing = json.loads(destination.read_text(encoding="utf-8"))
        require(isinstance(existing, dict) and existing.get("format") in (FORMAT, PREVIEW_FORMAT)
                and isinstance(existing.get("runs"), list) and "config_sha256" in existing,
                f"refusing to replace an unrelated file: {destination}")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent,
                                         delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(snapshot, stream, ensure_ascii=False, separators=(",", ":"))
        os.replace(temporary, destination)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
    return snapshot


def load_index(path, config_hash):
    require(path.is_file(), f"missing index: {path}. Run --build first")
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(snapshot, dict) and snapshot.get("format") == FORMAT
            and "revisions" in snapshot and snapshot.get("config_sha256") == config_hash,
            "snapshot version or settings changed. Run --build again")
    return snapshot


def package_diff(snapshot, tokens):
    def members(token):
        require(len(token) >= 8, "specify at least eight digits of the archive SHA-256")
        rows = [r for r in snapshot["runs"] if r["sha256"].startswith(token.lower())]
        require(len({r["sha256"] for r in rows}) == 1, f"unknown or ambiguous input: {token}")
        row = rows[0]
        files = dict(row["unmapped"])
        for sources in row["sources"].values():
            for variants in sources.values():
                for sha, paths in variants.items():
                    files.update(dict.fromkeys(paths, sha))
        return row["sha256"], files

    (left, before), (right, after) = map(members, tokens)
    return {"left": left, "right": right, "python_changes": {
        name: {"left": before.get(name), "right": after.get(name)}
        for name in sorted(before.keys() | after.keys()) if before.get(name) != after.get(name)
    }}


def selected_references(references, selected, args, requested):
    """A digest alone may be shared by several projects, scripts and submissions."""
    for ref in references:
        if args.repo and ref["repository"] != args.repo:
            continue
        if args.project and ref.get("project") != args.project:
            continue
        if args.job and ref.get("job") != args.job:
            continue
        if requested and ref["commit"] != requested:
            continue
        if args.run or args.file or not (requested or args.job):
            if not any(row["sha256"] == ref.get("archive_sha256")
                       and row["project"] == ref.get("project", row["project"]) for row in selected):
                continue
        yield ref


def select(snapshot, repositories, args):
    if args.project:
        scopes = {r["scope"] for r in snapshot["runs"] if r["project"] == args.project}
        scopes.update(r["scope"] for r in snapshot["unlinked_receipts"]
                      if Path(r["scope"]).parent.name == args.project)
        require(len(scopes) <= 1, "project name spans multiple roots. Use separate private snapshots")
    if args.repo:
        require(args.repo in repositories, f"unknown repository: {args.repo}")
    change = target = None
    if args.change or args.commit or args.file:
        require(args.repo, "--change, --commit and --file require --repo")
        repo = repositories[args.repo]["path"]
        if args.change:
            change = change_objects(repo, args.change)
        if args.commit:
            target = revision(repo, args.commit)
            require(target in snapshot["revisions"][args.repo],
                    "commit outside the indexed revisions. Refresh the snapshot before comparing")
        if args.file:
            clean_path(args.file)
            if change:
                require(args.file in change["files"], "file is not changed by this commit")
                change["files"] = {args.file: change["files"][args.file]}
    selected = []
    for row in snapshot["runs"]:
        if args.project and row["project"] != args.project:
            continue
        ref = " ".join([row["project"], row["epoch"], row["label"], row["sha256"],
                        row["batch"].get("bundle_id", ""), *row.get("staging", [])])
        if args.run:
            if re.fullmatch(r"epoch[0-9]+", args.run, re.I):
                if args.run.lower() != row["epoch"].lower():
                    continue
            elif args.run.casefold() not in ref.casefold():
                continue
        jobs = ([dict(r, jobs=[args.job]) for r in row["receipts"] if args.job in r["jobs"]]
                if args.job else row["receipts"])
        hints = [h for h in row.get("job_hints", []) if not args.job or args.job == h["job"]]
        if args.job and not (jobs or hints):
            continue
        info = {key: row[key] for key in
                ("project", "epoch", "label", "archive", "sha256", "batch", "registry", "results")}
        info.update(submitted=jobs, nearby=hints, unmapped_python=len(row["unmapped"]), sources={},
                    staging_only=row.get("staging_only", False), staging=row.get("staging", []))
        if args.file:
            variants = row["sources"].get(args.repo, {}).get(args.file)
            if not variants:
                continue
            files = snapshot["files"][args.repo]
            matches = {sha: files["groups"][files["paths"][args.file][sha]] for sha in variants}
            if target and not any(target in m["bytes"] + m["eol"] for m in matches.values()):
                continue
        elif target:
            comp = row.get("comparison", {}).get(args.repo)
            if not comp or target not in comp["bytes"] + comp["eol"]:
                continue
        for label in ([args.repo] if args.repo else repositories):
            sources = row["sources"].get(label, {})
            summary = row.get("comparison", {}).get(label, {})
            info["sources"][label] = {"paths": len(sources), **summary}
            if args.file:
                info["sources"][label].update(variants=variants, file_matches=matches)
            if change:
                info["change"] = change_evidence(sources, snapshot["fingerprints"], change)
        selected.append(info)
    result = {"runs": selected}
    if change:
        result["change"] = {"commit": change["commit"], "parent": change["parent"],
                            "files": list(change["files"])}
    if target:
        result["candidate"] = target
    if args.file:
        result["file"] = args.file
    if args.job:
        result["unlinked"] = [
            dict(r, jobs=[args.job]) for r in snapshot["unlinked_receipts"]
            if args.job in r["jobs"] and not args.run
            and (not args.project or Path(r["scope"]).parent.name == args.project)
        ]
    requested = change["commit"] if change else target
    result["references"] = list(selected_references(snapshot["references"], selected, args, requested))
    return result


def overview(snapshot):
    rows = snapshot["runs"]
    return {"repositories": snapshot["repositories"], "packages": len(rows),
            "registered_paths": sum(bool(r["registry"]) for r in rows),
            "submitted_by_digest": sum(bool(r["receipts"]) for r in rows),
            "nearby_job_records": sum(len(r.get("job_hints", [])) for r in rows),
            "reference_passages": len(snapshot["references"]),
            "unlinked_receipts": len(snapshot["unlinked_receipts"])}


def display(result):
    print("Snapshot", result["built_at"], "| Input evidence only. Runtime imports unverified.")
    if "python_changes" in result:
        print(result["left"][:12], "->", result["right"][:12], "| Python files only")
        for name, pair in result["python_changes"].items():
            print(name, (pair["left"] or "-")[:12], "->", (pair["right"] or "-")[:12])
        print(len(result["python_changes"]), "changed")
        return
    if "runs" not in result:
        for k, v in result.items():
            if k != "built_at":
                print(k, v)
        return
    if "change" in result:
        ch = result["change"]
        print("First parent", ch["parent"][:12], "->", ch["commit"][:12],
              "|", len(ch["files"]), "changed Python paths")
    if "candidate" in result:
        print("Compatible with", result["candidate"], "|", result.get("file", "all mapped paths"))
    for row in result["runs"]:
        print(row["sha256"][:12], row["project"], row["epoch"], row["label"],
              row["batch"].get("bundle_id", ""), "[staging only]" if row["staging_only"] else "")
        if row["registry"] or row["results"]:
            print("  Registered path:", [e["status"] for e in row["registry"]],
                  "| Same batch result (not variant-specific):", [e["status"] for e in row["results"]])
        for receipt in row["submitted"]:
            print("  Receipt SHA-256 match:", ", ".join(receipt["jobs"]), receipt["path"])
        for hint in row["nearby"]:
            print("  Directory clue only:", hint["job"], hint["path"])
        for label, details in row["sources"].items():
            count = details["paths"]
            if not count:
                print(" ", label, "no mapped Python sources")
                continue
            print(" ", label, count, "paths", end=" | ")
            if details["bytes"] or details["eol"]:
                for kind in ("bytes", "eol"):
                    ids = details[kind]
                    if ids:
                        print(kind, len(ids), "compatible", " ".join(i[:9] for i in ids[:3]), end=" ")
                print()
            elif details["nearest"]:
                near = details["nearest"][0]
                print("no match,", len(near["paths"]), "paths differ from nearest example",
                      near["commits"][0][:9], *near["paths"][:2])
            else:
                print("no matching files")
            for digest, members in details.get("variants", {}).items():
                match = details["file_matches"][digest]
                print("   ", digest, members[0], len(members), "copies",
                      "| file only:", len(match["bytes"]), "bytes,", len(match["eol"]), "eol",
                      " ".join(i[:9] for i in (match["bytes"] + match["eol"])[:3]))
        if "change" in row:
            evidence = row["change"]
            print("  File comparison:", evidence["status"], len(evidence["observed"]),
                  "observed,", len(evidence["unobserved"]), "unobserved")
            for path, variants in evidence["observed"].items():
                print("   ", path, ", ".join(sorted({v["side"] for v in variants.values()})))
    for receipt in result.get("unlinked", []):
        print("Submitted, no matching inputs:", receipt["sha256"][:12], receipt["path"])
    for ref in result["references"]:
        print("Reference only:", ref["repository"], ref["commit"][:12],
              ref.get("archive_sha256", "")[:12], ref.get("job", ""),
              f"{ref['path']} L{ref['first']}-{ref['last']}")
    print(len(result["runs"]), "packages in scope")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="private provenance.toml")
    parser.add_argument("--build", action="store_true", help="explicitly replace the local snapshot")
    parser.add_argument("--project", help="exact project directory name")
    parser.add_argument("--run", help="project, epoch, batch, package or archive SHA-256 substring")
    parser.add_argument("--job", help="exact scheduler ID")
    parser.add_argument("--repo", help="configured repository label")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--change", help="compare changed Python files with a commit and its parent")
    action.add_argument("--commit", help="only packages compatible with a local commit")
    parser.add_argument("--file", help="restrict comparisons to this repository-relative Python path")
    action.add_argument("--compare", nargs=2, metavar=("LEFT", "RIGHT"), help="two archive SHA-256s")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        path = args.config.resolve(strict=True)
        config, sha = settings(path)
        destination = path.with_suffix(".index.json")
        filters = (args.project, args.run, args.job, args.repo, args.change, args.commit, args.file)
        require(all(f is None or f.strip() for f in filters), "empty query filters are not allowed")
        query = any(filters)
        require(not (args.compare and query), "--compare accepts only two archive hashes")
        require(not (args.build and (query or args.compare)), "run --build separately from queries")
        if args.build:
            snapshot = rebuild(config, sha, destination)
        else:
            snapshot = load_index(destination, sha)
        if args.compare:
            result = package_diff(snapshot, args.compare)
        elif query:
            result = select(snapshot, config["repositories"], args)
        else:
            result = overview(snapshot)
        result["built_at"] = snapshot["built_at"]
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            display(result)
    except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
