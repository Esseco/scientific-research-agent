"""Preview or append one verified, file-backed fact to a registered project's daily log."""

import argparse
from datetime import date
import json
from pathlib import Path
import re
import tomllib

if __package__:
    from . import codex_incremental as archive, obsidian_notes as notes, project_context as context
else:
    import codex_incremental as archive
    import obsidian_notes as notes
    import project_context as context


def destination(config, project, artifact, day):
    paths = tomllib.loads(config.read_text(encoding="utf-8-sig"))["paths"]
    vault, base, state = [(config.parent / Path(paths[key]).expanduser()).resolve()
                          for key in ("vault_root", "notes_root", "state_dir")]
    if (not (vault / ".obsidian").is_dir() or base.parent != vault or base.name.startswith(".")
            or vault not in state.parents or state.is_relative_to(base)):
        raise ValueError("Use the bound Obsidian vault and a separate private state directory")
    index = base / "README.md"
    if index.resolve() != index:
        raise ValueError("Refusing a redirected index")
    text = index.read_text(encoding="utf-8-sig")
    overview, _ = context.select_project(index, text, project)
    owner = context.workspace_owner(index, text, artifact)
    actual, _ = context.select_project(index, text, owner)
    if actual != overview or overview.parent == base:
        raise ValueError(f"Artifact belongs to {owner}. Check the intended project")
    targets, _ = context.project_targets(index, text)
    folder, owner = context.project_log_folder(overview.parent, targets)
    target = folder / (day + ".md")
    if target == artifact or target.resolve() != target:
        raise ValueError("Refusing a redirected or self-referential daily note")
    return target, state, owner


def proposed(old, day, owner, title, fact, source, *, append_to=None):
    existing = old or notes.new_log(day, owner)
    text = existing.decode("utf-8-sig").replace("\r\n", "\n")
    citations = {source, "> " + source}
    matching = [line for line in text.splitlines() if line in citations]
    if matching:
        # The same artifact and run must still belong to this exact task.
        _, evidence = notes.append_task(existing, title, fact, source, reuse=True, append_to=append_to)
        if len(matching) != 1 or matching[0] not in evidence.splitlines():
            raise ValueError("Existing evidence is ambiguous or belongs to a different task")
        updated = existing
    else:
        updated, evidence = notes.append_task(existing, title, fact, source, reuse=None, append_to=append_to)
        if "来源：本地文件 " in evidence:
            raise ValueError("Different files have the same summary. Use --run for an independent run")
    lines = updated.decode("utf-8-sig").splitlines()
    notes.unwrap_sources(lines)
    if not any(line == source for _, line in context.prose_lines(lines, context.body_start(lines))):
        raise ValueError("The source is hidden. Inspect the existing note")
    return updated


def record(*, config, project, artifact, day, title, fact, run="", write=False, append_to=None):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("Use a YYYY-MM-DD date")
    config = Path(config).expanduser().resolve(strict=True)
    artifact = Path(artifact).expanduser().resolve(strict=True)
    if not artifact.is_file():
        raise ValueError("Evidence must be an existing local file")
    title, fact, run = title.strip(), fact.strip(), run.strip()
    if not title or not fact or any(len(s.splitlines()) > 1 or re.search(r"[\x00-\x1f]|<!--|%%", s)
                                   for s in (title, fact, run, artifact.as_posix())):
        raise ValueError("Use one visible line per field")
    if "`" in run + artifact.as_posix():
        raise ValueError("Backticks are not supported in run labels or file paths")
    source = f"来源：本地文件 `{artifact.as_posix()}`"
    if run:
        source += f"，批次 `{run}`"
        title += f" · {run}"
    route = destination(config, project, artifact, day)
    path, state, owner = route
    original = archive.read_note(path)
    update = proposed(original, day, owner, title, fact, source, append_to=append_to)
    status = "would_record" if update != original else "unchanged"
    if write and update != original:
        with archive.archive_lock(state):
            if destination(config, project, artifact, day) != route or archive.read_note(path) != original:
                raise ValueError("Project or log changed. Recheck before retrying")
            archive.atomic_write(path, update)
            if archive.read_note(path) != update:
                raise ValueError("Could not verify written note")
        status = "recorded"
    return {"project": owner, "status": status, "path": str(path)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("config", "project", "artifact", "title", "fact"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--date", required=True, dest="day", help="Local date of the verified event")
    parser.add_argument("--run", default="", help="Distinguish independent runs sharing a file")
    parser.add_argument("--append-to", help="Exact existing task title for a verified same-day step")
    parser.add_argument("--write", action="store_true", help="Apply an authorized fact. Default is preview")
    try:
        print(json.dumps(record(**vars(parser.parse_args())), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
