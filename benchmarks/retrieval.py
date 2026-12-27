"""Repeatable source-level retrieval evaluation. No model, network or persistent test vault."""

import argparse
from contextlib import contextmanager
import json
from math import ceil
from pathlib import Path
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import project_context as context

HERE = Path(__file__).resolve().parent


@contextmanager
def corpus(config, dataset):
    """Materialize only the bundled fictional corpus. Never write to a configured project."""
    if config:
        if "notes" in dataset:
            raise ValueError("Private cases must contain labels only")
        paths = tomllib.loads(config.read_text(encoding="utf-8-sig"))["paths"]
        yield (config.parent / Path(paths["notes_root"]).expanduser()).resolve() / "README.md"
        return
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        rows = []
        for name, content in dataset["notes"].items():
            path = (root / name).resolve()
            if not path.is_relative_to(root) or path.suffix != ".md":
                raise ValueError("Expected a temporary Markdown fixture")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            if path.name == "Overview.md":
                rows.append(f"| [{path.parent.name}]({name}) | - |")
        (root / "config.local.toml").write_text('[paths]\nnotes_root="."\n', encoding="utf-8")
        (root / "terminology.toml").write_bytes((HERE / "retrieval_terms.toml").read_bytes())
        index = root / "README.md"
        index.write_text("\n".join(rows), encoding="utf-8")
        yield index


def reference(project, path, heading):
    return f"{project}/{path}" + (f"#{heading}" if heading else "")


def baseline(targets, query):
    """Keep the original one-project reader and its tie cap, in project table order."""
    for note, project in targets.items():
        for location, _ in context.answer_hits(note, query):
            file_line, _, title = location.partition(" · ")
            yield reference(project, file_line.rsplit(" L", 1)[0], title)


def score(expected, actual):
    """Score unique labeled sources. Queries without a target only count toward false positives."""
    expected = set(expected)
    if not expected:
        return {"false_positive": int(bool(actual))}
    found = [i for i, item in enumerate(actual[:5], 1) if item in expected]
    return {"hit1": int(1 in found), "hit3": int(any(i <= 3 for i in found)),
            "recall5": len(expected.intersection(actual[:5])) / len(expected),
            "mrr5": 1 / found[0] if found else 0}


def validate(cases, targets):
    names = set(targets.values())
    sources = {}
    for note, name in targets.items():
        for path in context.answer_files(note):
            file = path.relative_to(note.parent).as_posix()
            for title, number, *_ in context.current_lines(path):
                location = f"{file} L{number}" + (f" · {title}" if title else "")
                sources.setdefault(reference(name, file, title), set()).add(location)
    ids = set()
    for case in cases:
        scope = set(case["scope"]) or names
        expected = set(case["expected"])
        if (case["id"] in ids or not case["query"].strip() or not scope <= names
                or not expected <= sources.keys() or len(expected) != len(case["expected"])
                or any(ref.split("/", 1)[0] not in scope for ref in expected)):
            raise ValueError(f"Check case ID, query, scope or stale source labels in {case['id']}")
        ids.add(case["id"])
    return sources


def evaluate_cli(index, cases, config):
    """Check displayed evidence at real line numbers. Tied recall locations are unranked."""
    targets = context.retrieval_targets(index, index.read_text(encoding="utf-8-sig"), None)
    sources = validate(cases, targets)
    command = [sys.executable, "-I", "-B", "-X", "utf8", str(ROOT / "scripts" / "project_context.py"),
               "--config", str(config or index.with_name("config.local.toml"))]
    elapsed, incomplete, false_positives, ties = [], [], [], []
    longest = 0
    for case in cases:
        scope, query = case["scope"], case["query"]
        single = len(scope) == 1
        args = ["--project", scope[0], "--recall", query] if single else ["--discover", query]
        if not single and scope:
            args.extend(["--scope", *scope])
        start = perf_counter()
        run = subprocess.run(command + args, capture_output=True, encoding="utf-8", check=True)
        elapsed.append((perf_counter() - start) * 1000)
        output = run.stdout.rstrip()
        if len(output) > (480 if single else 1200):
            raise ValueError(f"Output over budget in {case['id']}")
        longest = max(longest, len(output))
        if "[Multiple matches" in output:
            ties.append(case["id"])
        if not case["expected"] and "[No current match]" not in output:
            false_positives.append(case["id"])
        lines = set(output.splitlines())
        for source in case["expected"]:
            name = source.split("/", 1)[0]
            labels = sources[source] if single else {
                f"{name} · {loc} [{why}]" for loc in sources[source] for why in ("literal", "alias")}
            if lines.isdisjoint(labels):
                incomplete.append(case["id"])
                break
    return {"mode": "cli", "cases": len(cases), "negative": sum(not c["expected"] for c in cases),
            "incomplete": incomplete, "false_positives": false_positives, "ties": ties,
            "max_chars": longest, "p95_ms": round(sorted(elapsed)[ceil(.95 * len(elapsed)) - 1], 2)}


def report(results, times, missed, leaks):
    metrics = {}
    for key in ("hit1", "hit3", "recall5", "mrr5", "false_positive"):
        values = [row[key] for row in results if key in row]
        if values:
            metrics[key] = round(statistics.mean(values), 4)
    return {"cases": len(results), "negative": sum("false_positive" in row for row in results),
            **metrics, "out_of_scope": leaks, "p95_ms": round(sorted(times)[ceil(.95 * len(times)) - 1], 2),
            "incomplete_or_false": missed}


def evaluate(index, cases, mode, terms=None):
    text = index.read_text(encoding="utf-8-sig")
    targets = context.retrieval_targets(index, text, None)
    validate(cases, targets)
    results, times, missed = [], [], []
    leaks = 0
    for case in cases:
        start = perf_counter()
        selected = {p: name for p, name in targets.items() if not case["scope"] or name in case["scope"]}
        if mode == "baseline":
            refs = baseline(selected, case["query"])
        else:
            from scripts import retrieval
            hits = retrieval.search(selected, case["query"], terms, strategy=mode)
            refs = (reference(hit.project, hit.file, hit.title) for hit in hits)
        actual = list(dict.fromkeys(refs))[:5]
        times.append((perf_counter() - start) * 1000)
        leaks += int(any(ref.split("/", 1)[0] not in selected.values() for ref in actual))
        row = score(case["expected"], actual)
        if row.get("false_positive") or row.get("recall5", 1) < 1:
            missed.append(case["id"])
        results.append(row)
    return report(results, times, missed, leaks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Private TOML, requires an explicit private case file")
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    parser.add_argument("--mode", choices=("baseline", "terms", "ranked", "discover", "all", "cli"), default="all")
    args = parser.parse_args()
    if bool(args.config) != bool(args.cases):
        parser.error("Use --config and --cases together, or neither for synthetic cases")
    dataset = json.loads((args.cases or HERE / "retrieval_cases.json").read_text(encoding="utf-8-sig"))
    cases = [c for c in dataset["cases"] if args.split == "all" or c["split"] == args.split]
    if not cases:
        parser.error("Empty split")
    with corpus(args.config, dataset) as index:
        if args.mode == "cli":
            print(json.dumps(evaluate_cli(index, cases, args.config)))
            return
        modes = ("baseline", "terms", "ranked", "discover") if args.mode == "all" else [args.mode]
        terms = None
        if args.mode != "baseline":
            from scripts import terminology
            terms = (terminology.for_config(args.config) if args.config
                     else terminology.load(HERE / "retrieval_terms.toml"))
        for mode in modes:
            print(json.dumps({"mode": mode, **evaluate(index, cases, mode, terms)}))


if __name__ == "__main__":
    main()
