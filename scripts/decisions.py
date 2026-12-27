"""Read explicitly versioned decisions in Obsidian callouts. No inference or writes."""

from dataclasses import dataclass
from datetime import date
import re

if __package__:
    from . import project_context as context
else:
    import project_context as context


STATES = {"hypothesis", "preliminary", "verified", "unresolved", "rejected", "superseded"}
RETIRED = {"rejected", "superseded"}
MARKER = re.compile(r"^ {0,3}>[ \t]*\[!decision\]", re.I)
HEADER = re.compile(r"([\w][\w.-]{0,63})\s+v([1-9]\d*)\s+(\d{4}-\d{2}-\d{2})\s+([a-z]+)")
FIELDS = ("scope|范围", "claim|判断", "evidence|依据")


@dataclass(frozen=True)
class Decision:
    key: str
    revision: int
    day: date
    state: str
    scope: str
    claim: str
    evidence: str
    file: str
    number: int
    title: str
    section: int

    @property
    def stamp(self):
        return f"{self.key} v{self.revision} · {self.day} · {self.state}"

    @property
    def location(self):
        return f"{self.file} L{self.number}"


def parse(lines, i, marker, file, title, section):
    location = f"{file} L{i+1}"
    header = HEADER.fullmatch(lines[i][marker.end():].strip())
    if not header or header[4] not in STATES:
        raise ValueError(f"{location}: expected a decision ID, vN, YYYY-MM-DD and a known state")
    try:
        day = date.fromisoformat(header[3])
    except ValueError as exc:
        raise ValueError(f"{location}: invalid decision date") from exc
    values = []
    for n, name in enumerate(FIELDS, 1):
        raw = lines[i+n] if i+n < len(lines) else ""
        field = re.fullmatch(rf" {{0,3}}>\s*(?:{name})\s*[:：]\s*(.+)", raw, re.I)
        if not field or field[1].strip().casefold() in {"", "-", "—", "?", "tbd", "todo", "待补"}:
            raise ValueError(f"{location}: expected a nonempty {name} field on line {i+n+1}")
        values.append(field[1].strip())
    if i+4 < len(lines) and re.match(r"^ {0,3}>\s*\S", lines[i+4]) and not MARKER.match(lines[i+4]):
        raise ValueError(f"{location}: unexpected continuation, keep each decision field on one line")
    return Decision(context.project_key(header[1]), int(header[2]), day, header[4],
                    *values, file, i+1, title, section)


def collect(timelines, file, lines):
    """One ID, one section and one scope. Append revisions in order, even on the same day."""
    managed = set()
    if not any(MARKER.match(line) for line in lines):
        return managed
    first = context.body_start(lines)
    if context.inactive(lines, first):
        return managed
    for i, line, title, section in context.current_rows(lines, first, include_quotes=True):
        marker = MARKER.match(line)
        if not marker:
            continue
        entry = parse(lines, i, marker, file, title, section)
        revisions = timelines.setdefault(entry.key, [])
        if entry.revision != len(revisions) + 1:
            raise ValueError(f"{entry.location}: {entry.key} expected v{len(revisions)+1}, check for gaps or conflicts")
        if revisions:
            prior = revisions[-1]
            if ((prior.file, prior.section, prior.scope) != (entry.file, entry.section, entry.scope)
                    or entry.day < prior.day):
                raise ValueError(f"{entry.location}: {entry.key} changed scope, section or date order")
        revisions.append(entry)
        managed.add(section)
    return managed


def summary(text, file):
    """Mask historical versions in a routine overview, preserving source line numbers."""
    lines = text.splitlines()
    timelines = {}
    managed = collect(timelines, file, lines)
    if not managed:
        return text
    view = lines.copy()
    for i, _, _, section in context.current_rows(lines, context.body_start(lines), include_quotes=True):
        if section in managed:
            view[i] = ""
    for revisions in timelines.values():
        entry = revisions[-1]
        start = entry.number - 1
        view[start] = f"[{entry.stamp}] --decision {entry.key}"
        if entry.state not in RETIRED:
            view[start+1:start+4] = lines[start+1:start+4]
    return "\n".join(view)


def history(overview, key, limit):
    timelines = {}
    for path in context.answer_files(overview):
        collect(timelines, path.relative_to(overview.parent).as_posix(),
                path.read_text(encoding="utf-8-sig").splitlines())
    if not timelines:
        return "[No explicit decisions in current notes]"
    if key:
        if context.project_key(key) not in timelines:
            raise ValueError("Unknown decision ID. Use --decision without an ID to list decisions")
        revisions = timelines[context.project_key(key)]
        rows = [f"[{len(revisions)} revisions · newest first · recorded states, check evidence]"]
        for entry in reversed(revisions):
            role = "latest" if entry is revisions[-1] else "history"
            rows.append(f"[{role}] {entry.stamp} · {entry.location}\nScope: {entry.scope}\n"
                        f"Claim: {entry.claim}\nEvidence: {entry.evidence}")
    else:
        rows = [f"[{len(timelines)} decisions · use --decision ID for history]"]
        for versions in timelines.values():
            entry = versions[-1]
            rows.append(f"{entry.stamp} · {entry.location} · {entry.scope}")
    result = "\n".join(rows)
    if len(result) <= limit:
        return result
    hint = "\n[More · use --max-chars " + str(len(result)) + "]"
    shown = rows[0]
    for row in rows[1:]:
        if len(shown) + len(row) + 1 + len(hint) > limit:
            break
        shown += "\n" + row
    return shown + hint
