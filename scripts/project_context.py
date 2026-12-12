"""Read a Markdown note or select one overview from a portable project index."""

import argparse
from datetime import date
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote

DEFAULT_LIMIT = 1600
EMPTY_INDEX = "<!-- scientific-research-agent:empty-index -->"
CURRENT = re.compile(r"^(?:当前进展|最近进展|当前状态|current status|current progress)(?:$|[：:（( ])", re.I)
OVERVIEW = {"项目概况", "项目概述", "project overview"}
SOURCE_HEADER = "> [!info]- 记录来源"


def unwrap_sources(lines):
    """Unquote only our designated source callout. Ordinary quotations stay quotations."""
    inside = False
    for i, line in enumerate(lines):
        if inside and line.startswith("> 来源："):
            lines[i] = line[2:]
        else:
            inside = line == SOURCE_HEADER


def body_start(lines):
    if lines and lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 1):
            if line.strip() in ("---", "..."):
                return i + 1
        raise ValueError("Unclosed Markdown front matter")
    return 0


def prose_lines(lines, first):
    """Yield unquoted Markdown outside comments and code blocks."""
    fence = None
    comment_end = None
    for i in range(first, len(lines)):
        line = lines[i]
        if fence:
            if re.fullmatch(r" {0,3}" + fence + r"\s*", line):
                fence = None
            continue
        if comment_end:
            if comment_end in line:
                comment_end = None
            continue
        opening = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if opening:
            marker = opening[1]
            fence = marker[0] + "{" + str(len(marker)) + ",}"
            continue
        if line.startswith(("    ", "\t")) or line.lstrip().startswith(">"):
            continue
        comment = re.search(r"<!--|%%", line)
        if comment:
            end = "-->" if comment[0] == "<!--" else "%%"
            line, _, rest = line.partition(comment[0])
            if end not in rest:
                comment_end = end
        yield i, line


def headings(lines, first):
    """Yield (zero-based line, level, title) for ATX headings outside examples."""
    for i, line in prose_lines(lines, first):
        match = re.match(r" {0,3}(#{1,6})[ \t]+(.+)", line)
        if match:
            yield i, len(match[1]), re.sub(r"[ \t]+#+$", "", match[2]).strip()


def bounded(rows, mode, total, limit):
    """Show complete source lines, accurate bounds and a strictly advancing cursor."""
    first = rows[0][0]
    flags = "--outline --from-line" if mode == "outline" else "--from-line"
    size = 0
    best = None
    for index, (number, value) in enumerate(rows):
        size += len(value) + 1
        if size > limit:
            break
        label = f"[{mode} L{first}–L{number} of {total}]"
        hint = ""
        if index + 1 < len(rows):
            hint = f"\n[More {mode}. Repeat with {flags} {rows[index+1][0]}]"
        if size + len(label) + len(hint) <= limit:
            best = index + 1, label, hint
    if not best:
        required = len(rows[0][1]) + 160
        return f"[Oversized {mode} line. Repeat with {flags} {first} --max-chars {required}]"
    count, label, hint = best
    return label + "\n" + "\n".join(value for _, value in rows[:count]) + hint


def excerpt(text, *, section=None, outline=False, from_line=None, max_chars=DEFAULT_LIMIT,
            auto_select=True):
    lines = text.removeprefix("\ufeff").splitlines()
    if max_chars < 160:
        raise ValueError("Use at least 160 characters for context and line references")
    if from_line is not None and not 1 <= from_line <= len(lines):
        raise ValueError("Requested line is outside the note")
    first = body_start(lines)
    if not any(line.strip() for line in lines[first:]):
        raise ValueError("No Markdown body")
    # A summary is optional. Keep original line numbers and all explicit navigation.
    if not (section or outline or from_line):
        boundary = next((i for i, _ in prose_lines(lines, first)
                         if lines[i].strip() == "<!-- more -->"), None)
        if boundary and any(row.strip() for row in lines[first:boundary]):
            return bounded(list(enumerate(lines[first:boundary], first + 1)), "summary", len(lines), max_chars)
    start = max(first, (from_line or 1) - 1)
    end = len(lines)
    titles = list(headings(lines, first))
    selected = None
    if section is not None:
        key = section.strip().casefold()
        matches = [h for h in titles if key and key in h[2].casefold()]
        matches = [h for h in matches if h[2].casefold() == key] or matches
        if from_line is not None:
            matches = [h for h in matches if h[0] <= start < section_end(h, titles, end)]
        if not matches:
            raise ValueError("No matching heading. Use --outline to inspect titles")
        if len(matches) != 1:
            raise ValueError("Found multiple headings. Specify --from-line with the desired heading line")
        selected = matches[0]
    elif auto_select and not outline and len("\n".join(lines[first:])) + 50 > max_chars:
        current = [h for h in titles if h[1] == 2 and CURRENT.match(h[2])]
        choices = current or [h for h in titles if h[1] == 2 and h[2].casefold() in OVERVIEW]
        if from_line is not None:
            # Continue the selected section without leaking into the next historical snapshot.
            selected = next((h for h in titles if h[0] == start), None)
            if len(choices) == 1 and choices[0][0] <= start < section_end(choices[0], titles, end):
                selected = choices[0]
        elif len(choices) == 1:
            selected = choices[0]
        else:
            outline = bool(titles)
    if outline:
        rows = [(i + 1, f"L{i+1} {'#' * level} {title}") for i, level, title in titles if i >= start]
        if not rows:
            return "[No headings here. Read a specific range with --from-line]"
        return bounded(rows, "outline", len(lines), max_chars)
    if selected:
        start = max(start, selected[0])
        end = section_end(selected, titles, end)
    rows = list(enumerate(lines[start:end], start + 1))
    return bounded(rows, "section" if selected else "note", len(lines), max_chars)


def section_end(heading, titles, end):
    return next((i for i, level, _ in titles if i > heading[0] and level <= heading[1]), end)


def project_key(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


class ProjectChoiceRequired(ValueError):
    """The caller needs to choose a project before reading an overview."""


def project_rows(text, folder="projects"):
    """Read only the first two cells of linked rows in a Markdown project table."""
    lines = text.splitlines()
    for i, line in prose_lines(lines, body_start(lines)):
        if not line.lstrip().startswith("|"):
            continue
        cells = re.split(r"(?<!\\)\|", line.strip()[1:], maxsplit=2)
        if not cells[0].strip().startswith("["):
            continue
        cell = cells[0].strip()
        link = re.fullmatch(r"\[([^\]]+)\]\(([^()\s]+)\)", cell)
        wiki = re.fullmatch(r"\[\[([^|\]\\]+)(?:\\\|([^|\]]+))?\]\]", cell)
        if len(cells) < 2 or not (link or wiki):
            raise ValueError(f"Invalid project link on line {i+1}. Escape wikilink pipes inside tables")
        if wiki:
            prefix, _, target = wiki[1].partition("/")
            if prefix != folder or not target or "#" in target or "^" in target:
                raise ValueError(f"Expected a whole-note wikilink starting with {folder}/ on line {i+1}")
            name = wiki[2] or Path(target).stem
            url = target if target.lower().endswith(".md") else target + ".md"
        else:
            name, url = link.groups()
            url = unquote(url, errors="strict")
        if not name.strip():
            raise ValueError(f"Missing project name on line {i+1}")
        aliases = re.split(r"[,，、;；]", cells[1])
        names = {project_key(s) for s in [name, *aliases]} - {"", "-", "—"}
        yield name.strip(), names, url


def project_menu(index, text):
    """List labels by top-level folder without opening any overview."""
    groups = {}
    for name, _, relative in project_rows(text, index.parent.name):
        parts = Path(relative).parts
        group = parts[0] if len(parts) > 1 else index.parent.name
        groups.setdefault(group, []).append(name)
    if not groups:
        return "[No registered projects]"
    lines = ["[Choose a project]"]
    number = 0
    for group, names in groups.items():
        lines.append(group)
        for name in names:
            number += 1
            lines.append(f"{number}. {name}")
    return "\n".join(lines)


def project_targets(index, text, query=None):
    """Validate paths and aliases before opening any linked overview."""
    root = index.resolve().parent
    rows = list(project_rows(text, root.name))
    if not rows:
        if query is None and EMPTY_INDEX in text.splitlines():
            return {}, set()
        raise ValueError("No Markdown project entries found")
    if query is not None:
        rows = [row for row in rows if project_key(query) in row[1]]
        if not rows:
            raise ProjectChoiceRequired(f"Unknown project {query!r}. Read the index for exact names and aliases")
    seen = set()
    targets = {}
    for name, names, relative in rows:
        if seen & names:
            raise ProjectChoiceRequired(f"Ambiguous project name or alias: {sorted(seen & names)}")
        seen.update(names)
        path = Path(relative)
        if (path.is_absolute() or ".." in path.parts or re.search(r"[:\\?#\x00-\x1f]", relative)
                or path.suffix.lower() != ".md"):
            raise ValueError(f"Expected a relative Markdown file inside the index folder for {name}")
        resolved = (root / path).resolve()
        if root not in resolved.parents or not resolved.is_file():
            raise ValueError(f"Missing or external overview for {name}: {relative}")
        if resolved in targets:
            raise ValueError(f"Duplicate overview for {name}. Put alternate names in the alias column")
        targets[resolved] = name
    return targets, seen


def select_project(index, text, query):
    """Resolve an exact name or check all links in the table."""
    targets, seen = project_targets(index, text, query)
    if query is None:
        return f"OK · {len(targets)} projects · {len(seen)} names and aliases"
    path, name = next(iter(targets.items()))
    return path, f"# {name} · {path.relative_to(index.resolve().parent).as_posix()}\n"


def project_log_folder(folder, targets):
    """Resolve a single registered owner and its existing or default daily log folder."""
    matches = [note for note in targets if note.parent == folder]
    if len(matches) != 1:
        raise ValueError(f"Expected one registered project in {folder}")
    overview = matches[0]
    owner = targets[overview]
    choices = [p for p in folder.iterdir() if p.name.casefold() in {"日志", "log", "logs"}]
    if len(choices) > 1 or (choices and (not choices[0].is_dir() or choices[0].resolve() != choices[0])):
        raise ValueError("Expected one unlinked project log folder")
    default = "日志" if re.search(r"[\u3400-\u9fff]", owner + overview.stem) else "logs"
    return (choices[0] if choices else folder / default), owner


def workspace_roots(note, *, target=None):
    """Read only the optional top-level list of paths, never project body text."""
    with note.open(encoding="utf-8-sig") as stream:
        if stream.readline().strip() != "---":
            return []
        values = None
        in_list = False
        for line in stream:
            if line.strip() in ("---", "..."):
                break
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if line.startswith("workspaces:"):
                if values is not None:
                    raise ValueError(f"Duplicate workspaces property in {note}")
                raw = line.partition(":")[2].strip()
                in_list = not raw
                values = [] if in_list else json.loads(raw)
                if not isinstance(values, list):
                    raise ValueError(f"Expected workspaces as a list in {note}")
            elif in_list and line.lstrip().startswith("- "):
                item = line.lstrip()[2:].strip()
                if item.startswith('"'):
                    item = json.loads(item)
                elif item.startswith("'") and item.endswith("'"):
                    item = item[1:-1].replace("''", "'")
                values.append(item)
            elif in_list and line[:1].isspace():
                raise ValueError(f"Invalid workspaces entry in {note}")
            else:
                in_list = False
        else:
            raise ValueError(f"Unclosed Markdown front matter in {note}")
    roots = []
    for value in values or []:
        if not isinstance(value, str) or re.search(r"[\x00-\x1f]|^[/\\]{2}", value):
            raise ValueError(f"Expected a local workspace path in {note}")
        path = Path(value)
        if not path.is_absolute() or ".." in path.parts or not path.name:
            raise ValueError(f"Expected an absolute workspace directory in {note}")
        root = path.resolve()
        if root in (Path.home().resolve(), Path(root.anchor)):
            raise ValueError(f"Overly broad workspace in {note}: {path}")
        # A disconnected drive for another project should only affect a full check.
        if target is not None and not target.is_relative_to(root):
            continue
        if not root.is_dir():
            raise ValueError(f"Missing or overly broad workspace in {note}: {path}")
        roots.append(root)
    return roots


def workspace_map(index, text, *, target=None):
    targets, _ = project_targets(index, text)
    owners = {}
    for note, name in targets.items():
        for root in workspace_roots(note, target=target):
            if root in owners and owners[root] != name:
                raise ProjectChoiceRequired(f"Ambiguous workspace {root}: {owners[root]} and {name}")
            owners[root] = name
    return owners


def workspace_owner(index, text, target, *, include_notes=False):
    """A more specific directory wins. Never match a sibling by string prefix."""
    target = Path(target).resolve(strict=True)
    base = index.resolve().parent
    if include_notes and target.is_relative_to(base):
        targets, _ = project_targets(index, text)
        for folder in (target, *target.parents):
            if folder == base:
                break
            matches = [name for note, name in targets.items() if note.parent == folder]
            if len(matches) == 1:
                return matches[0]
            if matches:
                raise ProjectChoiceRequired("Multiple projects share this folder. Choose an exact name")
        raise ProjectChoiceRequired("Choose a project name or a registered project folder")
    owners = workspace_map(index, text, target=target)
    for path in (target, *target.parents):
        if path in owners:
            return owners[path]
    raise ProjectChoiceRequired("No registered workspace covers this path. Use the project index")


ENTRY_NOTE = re.compile(r"索引|速查|绘图要求|开发总览|查询|(?:index|guide|overview|readme|data|figures?)$", re.I)
ENTRY_DIRS = {"主题", "功能", "论文", "topics", "methods", "features", "figures", "tables", "structures"}


def short_purpose(text, size):
    """Keep a complete sentence and useful package names without importing progress."""
    parts = re.split(r"(?<=[。！？])|(?<=[.!?])\s+", text, maxsplit=2)
    purpose = parts[0]
    if len(parts) > 1 and len(purpose) < 30:
        second = ("" if purpose.endswith(("。", "！", "？")) else " ") + parts[1]
        if len(purpose + second) <= size:
            purpose += second
    return purpose if len(purpose) <= size else purpose[:size - 1].rstrip() + "…"


def connection(index, note, limit, *, primary, single):
    """Keep a short purpose and a few useful locations. Never read linked files."""
    root = index.resolve().parent
    with note.open(encoding="utf-8-sig") as stream:
        lines = stream.read(8192).splitlines()
    purpose = ""
    nearby = set()
    related = []
    sections = []
    for i, row in prose_lines(lines, body_start(lines)):
        if lines[i].strip() == "<!-- more -->":
            break
        if not purpose and re.match(r"^##\s+", row) and CURRENT.match(row[3:].strip()):
            break
        if row.startswith("## ") and re.search(r"方法|调用|导航|入口|methods|usage|resources", row, re.I):
            sections.append(row[3:].strip())
        intro = not purpose and row.strip() and not row.startswith(("#", "|", "-", "* ", "[["))
        if intro:
            purpose = re.sub(r"\[\[([^|\]]+)\|([^\]]+)\]\]", r"\2", row)
            purpose = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", purpose).strip()
            purpose = re.sub(r"^\*\*[^*]+\*\*\s+", "", purpose)
        for raw in re.findall(r"\[\[([^|#\]\\]+)", row):
            if not raw.startswith(root.name + "/"):
                continue
            target = raw.split("/", 1)[1]
            if not target.lower().endswith(".md"):
                target += ".md"
            path = root / target
            local = path.parent.parent == note.parent and ENTRY_NOTE.search(path.stem)
            external = single and (intro or path.stem == "绘图要求") and path.parent != note.parent
            if not (local or external):
                continue
            if (path in (index, note) or root not in path.parents or ".." in path.parts
                    or any(p.casefold() in {"日志", "log", "logs"} or p.startswith((".", "_"))
                           for p in path.relative_to(root).parts)
                    or path.resolve() != path or not path.is_file()):
                continue
            if local:
                nearby.add(path.relative_to(note.parent).as_posix())
            else:
                related.append(target)
    if note.parent != root:
        for path in note.parent.iterdir():
            if path == note or path.name.startswith((".", "_")):
                continue
            if path.suffix.lower() == ".md" and ENTRY_NOTE.search(path.stem):
                if path.is_file() and path.resolve() == path:
                    nearby.add(path.name)
            elif path.name.casefold() in ENTRY_DIRS and path.is_dir() and path.resolve() == path:
                nearby.add(path.name + "/")
    entries = sorted(nearby, key=lambda s: (s.endswith("/"), "索引" not in s and "index" not in s.lower(), s))
    entries = [s for s in entries if not s.endswith("/") or not any(t != s and t.startswith(s) for t in entries)]
    rows = [short_purpose(purpose, min(90, limit - 1))] if purpose else []
    if entries:
        choices = entries[:3 if primary else 2]
        while choices and len("Nearby · " + " · ".join(choices)) + len("".join(rows)) + 2 > limit:
            choices.pop()
        if choices:
            rows.append("Nearby · " + " · ".join(choices))
    elif sections:
        rows.append("Sections · " + " · ".join(sections[:2]))
    try:
        roots = workspace_roots(note)
        rows.extend(f"Workspace · {p.as_posix()}" for p in (roots if primary else roots[:1]))
    except (OSError, ValueError):
        rows.append("Workspace unavailable. Use the overview path.")
    if related:
        rows.append("Related · " + related[0])
    result = []
    for row in rows:
        if len(row) + 1 <= limit:
            result.append(row)
            limit -= len(row) + 1
    return "\n".join(result)


def connect_projects(index, text, queries, max_chars):
    """Resolve the whole group first. Aliases share one slot and paths stay intact."""
    selected = dict(select_project(index, text, name) for name in queries)
    remaining = min(max_chars, 800) - sum(map(len, selected.values()))
    if remaining < 12 * len(selected):
        raise ValueError("Project paths exceed the connection budget. Choose fewer projects")
    blocks = []
    for i, (note, header) in enumerate(selected.items()):
        share = remaining // (len(selected) - i)
        body = connection(index, note, share, primary=(i == 0), single=(len(selected) == 1))
        blocks.append(header.rstrip() + ("\n" + body if body else ""))
        remaining -= len(body) + 1
    return "\n".join(blocks)


def lookup(index, text, note, query, day, limit):
    """Find candidates in flat topic names and one day's visible task headings and sources."""
    folder = note.parent
    if folder == index.resolve().parent:
        raise ValueError("Lookup needs a project-specific directory")
    terms = project_key(query).split()
    def matches(value):
        normalized = project_key(value)
        return all(t in normalized for t in terms)

    rows = []
    if day:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("Use YYYY-MM-DD for the task date")
        targets, _ = project_targets(index, text)
        log_folder, _ = project_log_folder(folder, targets)
        log = log_folder / (day + ".md")
        if log.resolve() != log:
            raise ValueError("Refusing a redirected daily log")
        if log.is_file():
            lines = log.read_text(encoding="utf-8-sig").splitlines()
            unwrap_sources(lines)
            tasks = {}
            current = None
            for i, line in prose_lines(lines, body_start(lines)):
                if line.startswith("# "):
                    current = None
                elif line.startswith("## "):
                    current = i
                    tasks[i] = [line[3:]]
                elif current is not None and line.startswith(("### ", "来源：")):
                    tasks[current].append(line)
            for i, evidence in tasks.items():
                if matches("\n".join(evidence)):
                    rows.append(f"{log.relative_to(folder).as_posix()} L{i+1} · {evidence[0]}")
    for directory in folder.iterdir():
        if directory.name.casefold() not in {"主题", "topics"} or not directory.is_dir():
            continue
        if directory.resolve() != directory:
            raise ValueError("Refusing a redirected topics directory")
        for path in sorted(directory.iterdir()):
            if (path.suffix.casefold() == ".md" and not path.name.startswith((".", "_"))
                    and matches(path.stem) and path.resolve() == path and path.is_file()):
                rows.append(path.relative_to(folder).as_posix())
    if not rows:
        return "[No matches]"
    hint = "[Narrow the terms for more matches]"
    size = sum(len(row) + 1 for row in rows)
    if size - 1 > limit:
        while rows and size + len(hint) > limit:
            size -= len(rows.pop()) + 1
        rows.append(hint)
    return "\n".join(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("note", nargs="?", type=Path, help="Markdown note or folder containing README.md")
    parser.add_argument("--config", type=Path, help="Optional private TOML with notes_root and limits")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--project", action="append", help="Exact name or alias. Repeat with --connect")
    action.add_argument("--workspace", type=Path, help="Read the project matching a local file or directory")
    action.add_argument("--menu", action="store_true", help="With --connect, list choices from the index only")
    action.add_argument("--check", action="store_true", help="Check project aliases and overview paths")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--connect", action="store_true", help="Load only project purpose and navigation")
    mode.add_argument("--lookup", nargs="?", const="", help="Find topic files or task headings by literal terms")
    parser.add_argument("--date", help="Include one local daily log in --lookup (YYYY-MM-DD)")
    mode.add_argument("--outline", action="store_true", help="Show headings with line numbers")
    mode.add_argument("--section", help="Exact heading or a unique substring, ignoring case")
    parser.add_argument("--from-line", type=int, help="Start at this one-based source line")
    parser.add_argument("--max-chars", type=int, help="Override the context budget for this read")
    args = parser.parse_args()
    if args.connect and (args.check or args.from_line is not None):
        parser.error("--connect is a read-only project introduction, not a check or continuation")
    if args.menu and not args.connect:
        parser.error("--menu requires --connect")
    if args.date is not None and args.lookup is None:
        parser.error("--date requires --lookup")
    if args.lookup is not None and (not (args.project or args.workspace) or args.from_line is not None):
        parser.error("--lookup requires one project or workspace and does not use --from-line")
    if not args.connect and len(args.project or []) > 1:
        parser.error("Multiple projects require --connect")
    if args.connect and not args.menu and args.project is None and args.workspace is None:
        args.workspace = Path.cwd()
    if args.config:
        import tomllib
        try:
            config = tomllib.loads(args.config.read_text(encoding="utf-8-sig"))
            if args.note is None:
                args.note = args.config.resolve().parent / Path(config["paths"]["notes_root"]).expanduser()
            if args.max_chars is None:
                args.max_chars = config.get("limits", {}).get("context_chars")
        except (KeyError, OSError, ValueError) as error:
            parser.error(str(error))
    if args.note is None:
        parser.error("Supply a note, project folder or --config")
    if args.max_chars is None:
        args.max_chars = DEFAULT_LIMIT
    if type(args.max_chars) is not int or args.max_chars < 160:
        parser.error("context_chars must be an integer of at least 160")
    note = args.note / "README.md" if args.note.is_dir() else args.note
    if note.suffix.lower() != ".md":
        parser.error("Choose a Markdown (.md) file")
    try:
        text = note.read_text(encoding="utf-8-sig")
        if args.menu:
            print(project_menu(note, text))
            return
        if args.check:
            status = select_project(note, text, None)
            print(f"{status} · {len(workspace_map(note, text))} workspaces")
            return
        header = ""
        index = note
        try:
            if args.workspace is not None:
                args.project = [workspace_owner(note, text, args.workspace, include_notes=True)]
            if args.connect:
                print(connect_projects(index, text, args.project, args.max_chars))
                return
            if args.project is not None:
                note, header = select_project(index, text, args.project[0])
        except ProjectChoiceRequired as error:
            if not args.connect:
                raise
            # Keep stdout reserved for connected context on automatic lookup.
            parser.exit(2, f"{error}\n{project_menu(index, text)}\n")
        if args.lookup is not None:
            print(lookup(index, text, note, args.lookup, args.date, min(600, args.max_chars)))
            return
        if args.project is not None:
            text = note.read_text(encoding="utf-8-sig")
        # Keep the project table visible even when the index outgrows the first page.
        home = args.project is None and note.name.casefold() == "readme.md"
        if args.max_chars < len(header) + 160:
            parser.error(f"Use --max-chars {len(header) + 160} or more for this project path")
        print(header + excerpt(text, section=args.section, outline=args.outline, from_line=args.from_line,
                               auto_select=not home,
                               max_chars=args.max_chars - len(header)))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
