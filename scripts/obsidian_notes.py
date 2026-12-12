"""Obsidian daily-note formatting. No model, chat history or desktop app required."""

from datetime import date
import json
import re


if __package__:
    from .project_context import SOURCE_HEADER, body_start, headings, prose_lines, section_end, unwrap_sources
else:
    from project_context import SOURCE_HEADER, body_start, headings, prose_lines, section_end, unwrap_sources


def new_log(day, project=None):
    """Return a UTF-8 note header. Existing notes never get their properties rewritten."""
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("Use a YYYY-MM-DD date")
    if project and len(project.splitlines()) != 1:
        raise ValueError("Use one line for the project name")
    label = f"{project} · {day}" if project else day
    title = f"{label} 科研日志"
    properties = ""
    if project:
        properties = (f"project: {json.dumps(project, ensure_ascii=False)}\n"
                      f"aliases:\n  - {json.dumps(label, ensure_ascii=False)}\n")
    return (f"---\ntitle: {json.dumps(title, ensure_ascii=False)}\ndate: {day}\n"
            f"{properties}tags:\n  - projects/log\n---\n\n"
            f"# {title}\n").encode()


def task_text(title, body, *, append_to=None):
    """Use the same title and body for both Markdown rendering and replay checks."""
    if not title.strip() or not body.strip():
        raise ValueError("Empty task")
    title = title.replace("\n", " ").replace("\r", " ")
    body = body.strip().replace("\r\n", "\n")
    if append_to is None:
        return f"## {title}\n\n{body}"
    if not isinstance(append_to, str) or not append_to.strip() or len(append_to.splitlines()) != 1:
        raise ValueError("Use one exact parent task heading")
    return f"## {append_to}\n### {title}\n\n{body}"


def task_section(existing, parent, source):
    """Isolate one visible, sourced task without rewriting bytes outside it."""
    lines = existing.decode("utf-8-sig").splitlines()
    first = body_start(lines)
    titles = list(headings(lines, first))
    matches = [h for h in titles if h[1] == 2 and lines[h[0]] == f"## {parent}"]
    if len(matches) != 1:
        raise ValueError("Append requires one exact task heading in this daily note")
    start = matches[0][0]
    end = section_end(matches[0], titles, len(lines))
    unwrap_sources(lines)
    first_step = next((i for i, level, _ in titles if start < i < end and level == 3), end)
    sources = [(i, line) for i, line in prose_lines(lines[:end], start + 1)
               if line.startswith(("来源：本地文件 ", "来源：Codex "))]
    if not any(i < first_step for i, _ in sources):
        raise ValueError("Append requires a task with visible evidence")
    run_pattern = re.compile(r"^来源：本地文件 .*，批次 `([^`]+)`$")
    run = run_pattern.match(source)
    if run and any(m[1] != run[1] for _, line in sources if (m := run_pattern.match(line))):
        raise ValueError("A different run needs a separate task")
    raw = existing.decode("utf8").splitlines(keepends=True)
    return tuple("".join(part).encode() for part in (raw[:start], raw[start:end], raw[end:]))


def append_task(existing, title, body, source, *, reuse=False, append_to=None):
    """Return the proposed note bytes and prior source block of an explicitly reused task."""
    if not source.startswith("来源：") or len(source.splitlines()) != 1 or source.endswith(("\n", "\r")):
        raise ValueError("Use one source line per task")
    heading = task_text(title, body, append_to=append_to)
    leading = trailing = b""
    if append_to is not None:
        leading, existing, trailing = task_section(existing, append_to, source)
        heading = heading.split("\n", 1)[1]
    if reuse is None:
        # A current file may corroborate an earlier chat. History always opts in explicitly.
        reuse = f"\n{heading}\n\n".encode() in existing.replace(b"\r\n", b"\n")
    if append_to is not None:
        same = existing.decode("utf-8-sig").splitlines().count(heading.split("\n", 1)[0])
        if same != int(reuse):
            raise ValueError("Expected a unique existing step for reuse or a new step title")
    newline = "\r\n" if b"\r\n" in existing else "\n"
    if not reuse:
        summary = f"\n{heading}\n\n".replace("\n", newline).encode()
        header = (SOURCE_HEADER + newline).encode()
        line = (source + newline).encode()
        content = existing + summary + header + b"> " + line
        return leading + content + (newline.encode() if trailing else b"") + trailing, ""

    # Resolve mixed CRLF/LF notes without normalizing any user-written bytes.
    pattern = rb"\r?\n".join(re.escape(row.encode()) for row in ("", *heading.split("\n"), "", ""))
    found = list(re.finditer(pattern, existing))
    if len(found) != 1:
        raise ValueError("Cannot reuse a missing or ambiguous summary")
    before, tail = existing[:found[0].end()], existing[found[0].end():]
    header = re.match(re.escape(SOURCE_HEADER.encode()) + rb"\r?\n", tail)
    folded = header is not None
    prefix = b"> " if folded else b""
    offset = header.end() if folded else 0
    line = (source + newline).encode()
    # Legacy logs keep their original plain provenance layout.
    start = offset
    for row in tail[start:].splitlines(keepends=True):
        if folded:
            if not row.startswith(b"> " + "来源：".encode()):
                break
        elif not (row.startswith("来源：本地文件 ".encode()) or
                  re.match(r"来源：Codex 会话 `[^`]+`，消息 `[^`]+`（", row.decode())):
            break
        offset += len(row)
    if offset == start:
        raise ValueError("Cannot reuse a section without generated source lines")
    evidence = tail[:offset]
    if not evidence.endswith(b"\n"):
        evidence += newline.encode()
    content = before + evidence + prefix + line + tail[offset:]
    return leading + content + trailing, evidence.decode()
