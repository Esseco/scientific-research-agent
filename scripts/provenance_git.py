"""Compare packaged source bytes with local Git objects, independent of the worktree."""

import hashlib
import io
import os
import re
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__:
    from .provenance_inputs import MAX_MEMBER, require
else:
    from provenance_inputs import MAX_MEMBER, require


def git(repo, *args, data=None):
    # Ignore an inherited worktree/index. A partial clone must not fetch missing objects.
    env = {k: v for k, v in os.environ.items() if k not in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_OPTIONAL_LOCKS="0")
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(repo), *args], env=env,
                            input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise ValueError(f"{repo}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout


def revision(repo, token):
    require(re.fullmatch("[0-9a-fA-F]{7,64}", token), "use a Git commit hash (at least 7 hex digits)")
    commit = git(repo, "rev-parse", "--verify", f"{token}^{{commit}}").decode().strip()
    require(commit.startswith(token.lower()), "revision is not an unambiguous commit ID")
    return commit


def source_tree(repo, commit, wanted):
    tree = {}
    for record in git(repo, "ls-tree", "-r", "-z", commit).split(b"\x00"):
        if not record:
            continue
        header, raw_path = record.split(b"\t", 1)
        path = raw_path.decode("utf-8", "surrogateescape")
        if path in wanted:
            mode, kind, oid = header.split()
            if kind == b"blob" and mode in (b"100644", b"100755"):
                tree[path] = oid.decode()
    return tree


def blob_hashes(repo, ids):
    """Read each distinct blob once. Never run filters, textconv or a checkout."""
    if not ids:
        return {}
    sizes = git(repo, "cat-file", "--batch-check", data="".join(f"{i}\n" for i in ids).encode())
    batches, batch, total = [], [], 0
    for line in sizes.splitlines():
        oid, kind, size = line.split()
        require(kind == b"blob" and int(size) <= MAX_MEMBER, f"invalid or oversized Git blob: {oid!r}")
        if total + int(size) > 16 * 1024 * 1024:
            batches.append(batch)
            batch, total = [], 0
        batch.append(oid)
        total += int(size)
    batches.append(batch)
    result = {}
    for batch in batches:
        stream = io.BytesIO(git(repo, "cat-file", "--batch", data=b"\n".join(batch) + b"\n"))
        for expected in batch:
            oid, kind, size = stream.readline().split()
            data = stream.read(int(size))
            require(oid == expected and kind == b"blob" and len(data) == int(size)
                    and stream.read(1) == b"\n", "incomplete Git blob")
            result[oid.decode()] = (hashlib.sha256(data).hexdigest(),
                                    hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest())
    require(result.keys() == ids, "incomplete Git inventory")
    return result


def comparison(sha, fingerprints, blob):
    if blob is None:
        return "missing"
    if sha == blob[0]:
        return "bytes"
    return "eol" if fingerprints[sha] == blob[1] else "different"


def compare_sources(sources, fingerprints, tree, blobs):
    differences, eol = [], []
    for path, variants in sources.items():
        blob = blobs.get(tree.get(path))
        kinds = {comparison(sha, fingerprints, blob) for sha in variants}
        if kinds & {"different", "missing"}:
            differences.append(path)
        elif "eol" in kinds:
            eol.append(path)
    return sorted(differences), sorted(eol)


def file_matches(label, rows, groups, blobs, fingerprints):
    """Pool repeated candidate lists across paths so single-file lookup stays small."""
    variants = defaultdict(set)
    for row in rows:
        for path, copies in row["sources"][label].items():
            variants[path].update(copies)
    by_path = defaultdict(lambda: defaultdict(list))
    for group, commits in groups.items():
        for path, oid in group:
            by_path[path][oid].extend(commits)
    pool, paths = {}, {}
    for path, hashes in sorted(variants.items()):
        paths[path] = {}
        for sha in sorted(hashes):
            exact, eol = [], []
            for oid, commits in by_path[path].items():
                match = comparison(sha, fingerprints, blobs[oid])
                if match == "bytes":
                    exact.extend(commits)
                elif match == "eol":
                    eol.extend(commits)
            key = (tuple(sorted(exact)), tuple(sorted(eol)))
            paths[path][sha] = pool.setdefault(key, len(pool))
    return {"paths": paths, "groups": [{"bytes": exact, "eol": eol} for exact, eol in pool]}


def scan_repository(label, repo, index):
    root = git(repo, "rev-parse", "--show-toplevel").decode().strip()
    require(Path(root).resolve() == repo, f"expected repository root: {repo}")
    commits = git(repo, "rev-list", "--all", "HEAD").decode().splitlines()
    require(commits, f"no commits found: {repo}")
    index["revisions"][label] = commits
    rows = [row for row in index["runs"] if label in row["sources"]]
    wanted = {path for row in rows for path in row["sources"][label]}
    if wanted:
        # Group identical source trees so changes outside this scope cost no comparisons.
        groups = defaultdict(list)
        with ThreadPoolExecutor(max_workers=4) as pool:
            trees = pool.map(lambda oid: source_tree(repo, oid, wanted), commits)
            for commit, tree in zip(commits, trees):
                groups[tuple(sorted(tree.items()))].append(commit)
        blobs = blob_hashes(repo, {oid for group in groups for _, oid in group})
        index.setdefault("files", {})[label] = file_matches(
            label, rows, groups, blobs, index["fingerprints"])
        for row in rows:
            sources = row["sources"][label]
            matches = {"bytes": [], "eol": []}
            best = None
            nearest = []
            for group, candidates in groups.items():
                drift, eol = compare_sources(sources, index["fingerprints"], dict(group), blobs)
                if not drift:
                    matches["eol" if eol else "bytes"].extend(candidates)
                elif best is None or len(drift) < best:
                    best = len(drift)
                    nearest = [{"commits": candidates, "paths": drift}]
                elif len(drift) == best:
                    nearest.append({"commits": candidates, "paths": drift})
            if any(matches.values()) or best == len(sources):
                nearest = []
            row.setdefault("comparison", {})[label] = {**matches, "nearest": nearest}
    return {"commits": len(commits), "paths": len(wanted),
            "shallow": git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true"}


def change_objects(repo, token):
    """Compare a change to its first parent. Treat renames as deletion and addition."""
    commit = revision(repo, token)
    parents = git(repo, "rev-list", "--parents", "-1", commit).decode().split()[1:]
    require(parents, "change requires a locally available parent commit")
    parent = parents[0]
    paths = git(repo, "diff-tree", "-r", "--no-renames", "--name-only", "-z", parent, commit)
    changed = {name.decode("utf-8", "surrogateescape") for name in paths.split(b"\0")
               if name.endswith(b".py")}
    require(changed, "no Python source changes in this commit")
    before, after = (source_tree(repo, sha, changed) for sha in (parent, commit))
    blobs = blob_hashes(repo, set(before.values()) | set(after.values()))
    return {"commit": commit, "parent": parent, "files": {
        path: (blobs.get(before.get(path)), blobs.get(after.get(path))) for path in sorted(changed)
    }}


def change_evidence(sources, fingerprints, change):
    observed = {}
    for path, (old, new) in change["files"].items():
        if path not in sources:
            continue
        variants = {}
        for sha in sources[path]:
            left = comparison(sha, fingerprints, old)
            right = comparison(sha, fingerprints, new)
            if old and new and old[1] == new[1] and left in ("bytes", "eol"):
                side = "same-content"
            elif left == "bytes" or (left == "eol" and right != "bytes"):
                side = "before"
            elif right in ("bytes", "eol"):
                side = "after"
            else:
                side = "other"
            variants[sha] = {"side": side, "parent_match": left, "commit_match": right}
        observed[path] = variants
    sides = {v["side"] for variants in observed.values() for v in variants.values()}
    if not sides:
        status = "unobserved"
    elif len(sides) > 1:
        status = "mixed"
    else:
        status = next(iter(sides))
    return {"status": status, "observed": observed,
            "unobserved": sorted(change["files"].keys() - observed.keys())}
