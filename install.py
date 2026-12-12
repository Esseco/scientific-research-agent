"""Bind a local Codex skill to one Obsidian vault. No background process."""

import argparse
import json
import os
from pathlib import Path
import re
import sys
import tomllib

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from scripts import project_context as context
from scripts.codex_incremental import atomic_write

ROOT = Path(__file__).resolve().parent
NAME = "scientific-research-agent"
START, END = (f"<!-- {NAME}:{tag} -->" for tag in ("start", "end"))
STARTER = f"""# Projects

{context.EMPTY_INDEX}

| Project | Aliases | Purpose |
| --- | --- | --- |
"""
HEADER = f"""---
name: {NAME}
description: Resume research, find project resources, record verified results or maintain personal skills.
---

# Scientific Research Agent

"""
TRIGGER = """For personal skill requests or substantive completed research/tool work, use $scientific-research-agent. Auto-record only new verified facts for registered projects. Ask before new judgments, plan changes or uncertain routing. Skip read-only requests, Q&A and opt-outs. Confirm verified writes in one line."""


def read(path):
    if path.resolve() != path:
        raise ValueError(f"Refusing a redirected file: {path}")
    return path.read_bytes() if path.exists() else None


def split_block(text):
    if START not in text and END not in text:
        return text, "", ""
    before, _, rest = text.partition(START)
    body, _, after = rest.partition(END)
    if text.count(START) != 1 or text.count(END) != 1 or END not in rest:
        raise ValueError("Incomplete or duplicate managed block. Preserve user text and repair the markers")
    return before, body, after.removeprefix("\r\n" if after.startswith("\r\n") else "\n")


def managed(original, body, *, global_file=False):
    """Only replace our delimited fragment. Keep the user's BOM and line endings."""
    text = (original or b"").decode("utf8")
    newline = "\r\n" if "\r\n" in text else "\n"
    before, _, after = split_block(text)
    if not body:
        return (before + after).encode()
    block = f"{START}\n{body}\n{END}\n".replace("\n", newline)
    if START not in text:
        if global_file:
            at = text.find("<!-- OMX:AGENTS:START -->")
            if at < 0:
                at = int(text.startswith("\ufeff"))
            before, after = text[:at], text[at:]
        elif not text:
            before = HEADER
        elif not text.endswith("\n"):
            before += newline
    return (before + block + after).encode()


def codex_paths(selected):
    home = (selected or Path(os.environ.get("CODEX_HOME") or "~/.codex")).expanduser().resolve()
    legacy = home / "skills" / NAME / "SKILL.md"
    standard = Path.home().resolve() / ".agents" / "skills" / NAME / "SKILL.md"
    if not selected and legacy.exists() and standard.exists() and not legacy.samefile(standard):
        raise ValueError("Two different installed skills found. Resolve the duplicate first")
    gateway = legacy if selected or legacy.exists() else standard
    return gateway, home


def existing_binding(raw, requested):
    text = (raw or b"").decode("utf-8-sig")
    _, current, _ = split_block(text)
    if text and not re.search(rf"^name: {NAME}\s*$", text, re.M):
        raise ValueError("Existing SKILL.md belongs to another skill")
    if START in text:
        match = re.search(r"^Vault `([^`\r\n]+)`\r?\nMode `(manual|auto)`\r?$", current, re.M)
        if not match:
            raise ValueError("Invalid managed vault or recording mode")
        bound = Path(match[1]).resolve()
        if requested and requested != bound:
            raise ValueError("Another vault is already bound. Keep its private gateway separate")
        return bound, match[2]
    if not requested:
        raise ValueError("Supply --vault for the first installation")
    if text and not any(Path(value) == requested for value in re.findall(r"`([^`\r\n]+)`", text)):
        raise ValueError("Cannot verify the vault of the existing skill")
    return requested, "manual"


def project_layout(vault, folder, changes):
    config = vault / NAME / "config.local.toml"
    raw = read(config)
    if raw is not None:
        paths = tomllib.loads(raw.decode("utf-8-sig"))["paths"]
        if not isinstance(paths, dict):
            raise ValueError("Expected a [paths] table in the private configuration")
        if (config.parent / Path(paths.get("vault_root", "..")).expanduser()).resolve() != vault:
            raise ValueError("Configured vault_root does not match the requested vault")
        notes = (config.parent / Path(paths["notes_root"]).expanduser()).resolve()
        if folder and notes != vault / folder:
            raise ValueError("--projects-dir conflicts with the existing configuration")
    else:
        notes = vault / (folder or "projects")
    if notes.parent != vault or notes.name.startswith(".") or notes.name == NAME:
        raise ValueError("Use a single project directory immediately below the vault")
    index = notes / "README.md"
    content = read(index)
    if content is None and not any(p.name != ".obsidian" for p in vault.iterdir()):
        content = STARTER.encode()
        changes[index] = (None, content)
    text = (content or b"").decode("utf-8-sig")
    rows = list(context.project_rows(text, notes.name))
    if not rows and context.EMPTY_INDEX not in text.splitlines():
        return index, "unindexed", None
    checked = context.select_project(index, text, None)
    if raw is None:
        template = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        value = json.dumps("../" + notes.name, ensure_ascii=False)
        changes[config] = (None, template.replace('notes_root = "../projects"', f"notes_root = {value}").encode())
    return index, "ready" if rows else "empty", checked


def plan_trigger(home, mode, changes):
    """Maintain the active rule and retire our own block when an override takes over."""
    override, default = home / "AGENTS.override.md", home / "AGENTS.md"
    files = {path: read(path) for path in (override, default)}
    active = override if (files[override] or b"").strip() else default
    for path, original in files.items():
        enable = mode == "auto" and path == active
        if not enable and START.encode() not in (original or b""):
            continue
        updated = managed(original, TRIGGER if enable else "", global_file=True)
        if enable and len(updated) > 32768:
            raise ValueError("Global instructions exceed 32 KiB. Shorten them or use manual mode")
        if updated != original:
            changes[path] = (original, updated)


def plan_connector(gateway, home, vault, index, changes, *, isolated):
    """Install a small read-only entry next to the research skill, sharing its checkout."""
    source = ROOT / "skills/project-connect"
    entry = gateway.parent.parent / "project-connect/SKILL.md"
    if not isolated:
        for parent in (home, Path.home().resolve() / ".agents"):
            other = parent / "skills/project-connect/SKILL.md"
            if other != entry and other.exists():
                raise ValueError(f"An independent project-connect entry exists at {other}")
    raw = read(entry)
    template = (source / "SKILL.md").read_text(encoding="utf8")
    header, separator, _ = template.partition("\n---\n")
    if not separator or "\nname: project-connect\n" not in header:
        raise ValueError("Invalid project-connect skill")
    if raw is not None:
        prefix, binding, _ = split_block(raw.decode("utf-8-sig"))
        if "\nname: project-connect\n" not in prefix.replace("\r\n", "\n") or (
                f"Vault `{vault.as_posix()}`" not in binding.splitlines()):
            raise ValueError(f"Cannot replace an unrelated project-connect entry at {entry}")
    body = f"""Vault `{vault.as_posix()}`
Index `{index.as_posix()}`
Follow `{source.as_posix()}/SKILL.md`.
Reader `python -X utf8 -B "{ROOT.as_posix()}/scripts/project_context.py" --config "{vault.as_posix()}/{NAME}/config.local.toml" --connect`. Repeat --project for multiple names, or use --workspace or --menu."""
    updated = managed(raw or (header + separator + "\n").encode(), body)
    if raw != updated:
        changes[entry] = (raw, updated)
    ui = entry.parent / "agents/openai.yaml"
    if read(ui) is None:
        changes[ui] = (None, (source / "agents/openai.yaml").read_bytes())
    return entry.as_posix()


def plan(args):
    gateway, home = codex_paths(args.codex_home)
    raw = read(gateway)
    vault, mode = existing_binding(raw, args.vault.expanduser().resolve() if args.vault else None)
    if not vault.is_dir() or vault.is_relative_to(ROOT) or ROOT.is_relative_to(vault):
        raise ValueError("Choose an existing vault separate from the tool repository")
    if not (ROOT / "SKILL.md").is_file():
        raise ValueError("Missing shared SKILL.md")
    changes = {}
    index, state, checked = project_layout(vault, args.projects_dir, changes)
    mode = (args.record or mode) if checked else "manual"
    for path in (ROOT, index, gateway, home):
        if any(c in path.as_posix() for c in "`\r\n"):
            raise ValueError("Paths must fit on a single Markdown code span")
    if any(p.is_relative_to(vault) or p.is_relative_to(ROOT) for p in (gateway, home)):
        raise ValueError("Keep Codex settings outside the repository and the vault")
    target = f"Index `{index.as_posix()}`" if checked else "No registered index. Stay read-only."
    body = f"""Vault `{vault.as_posix()}`
Mode `{mode}`
{target}
Use `{ROOT.as_posix()}/SKILL.md` for routing, recording and maintenance.
Read optional `{NAME}/SKILL.md` in this vault for local preferences.
In manual mode write only on request. Never scan history automatically."""
    skill = managed(raw, body)
    if skill != raw:
        changes[gateway] = (raw, skill)
    connector = (plan_connector(gateway, home, vault, index, changes, isolated=bool(args.codex_home))
                 if checked else None)
    plan_trigger(home, mode, changes)
    report = dict(vault=vault.as_posix(), state=state, record=mode, index=index.as_posix(),
                  projects=checked, skill=gateway.as_posix(), connector=connector,
                  changed=[p.as_posix() for p in changes])
    if args.check and state == "ready":
        warnings = []
        if not (vault / ".obsidian").is_dir():
            warnings.append("No .obsidian directory. Bound vault log writes are unavailable.")
        try:
            context.workspace_map(index, index.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            warnings.append(f"Workspace check failed. Project names still work. {error}")
        if warnings:
            report["warnings"] = warnings
    return report, changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path, help="Existing vault. Required on first installation")
    parser.add_argument("--projects-dir", help="Top-level folder containing the project README.md")
    parser.add_argument("--record", choices=["manual", "auto"], help="Opt in to task-end recording")
    parser.add_argument("--codex-home", type=Path, help="Isolated home for both instructions and skill")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--dry-run", action="store_true", help="Preview changes without writing")
    action.add_argument("--check", action="store_true", help="Fail on drift or an unrecognized index")
    args = parser.parse_args()
    try:
        report, changes = plan(args)
        if not (args.dry_run or args.check):
            for path, (original, updated) in changes.items():
                if read(path) != original:
                    raise ValueError(f"File changed during installation: {path}")
                atomic_write(path, updated)
                if read(path) != updated:
                    raise ValueError(f"Could not verify {path}")
        report["action"] = "check" if args.check else "preview" if args.dry_run else "install"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return int(args.check and (bool(changes) or report["state"] == "unindexed"))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
