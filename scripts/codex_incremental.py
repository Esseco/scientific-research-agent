"""Preview and acknowledge complete Codex JSONL records without modifying them."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import tomllib
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if __package__:
    from . import obsidian_notes
    from .project_context import body_start, headings, project_log_folder, project_targets, prose_lines, section_end
else:
    import obsidian_notes
    from project_context import body_start, headings, project_log_folder, project_targets, prose_lines, section_end


ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "处理进度"
PROJECTS_ROOT = None
OBSIDIAN_VAULT = None
SESSION_ROOT = Path.home() / ".codex" / "sessions"
TIMEZONE = None
TRIVIAL_MESSAGES = frozenset({"好", "好的", "可以", "继续", "收到", "请记录", "谢谢", "谢谢了", "ok", "okay"})


def load_timezone(name):
    if name == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown or unavailable timezone {name!r}. Check the IANA name "
                         "and system timezone data or install tzdata in this Python environment.") from exc


def configure(config_path):
    """Configure all private paths outside the reusable package."""
    global STATE, PROJECTS_ROOT, OBSIDIAN_VAULT, SESSION_ROOT, TIMEZONE
    path = Path(config_path).expanduser().resolve()
    config = tomllib.loads(path.read_text(encoding="utf-8-sig"))

    def local_path(value):
        result = Path(value).expanduser()
        return (result if result.is_absolute() else path.parent / result).resolve()

    paths = config["paths"]
    PROJECTS_ROOT = local_path(paths["notes_root"])
    OBSIDIAN_VAULT = local_path(paths["vault_root"]) if "vault_root" in paths else None
    STATE = local_path(paths["state_dir"])
    SESSION_ROOT = local_path(paths["codex_sessions"])
    TIMEZONE = load_timezone(config["settings"]["timezone"])
    if not PROJECTS_ROOT.is_dir() or not any(root.is_dir() for root in session_roots()):
        raise ValueError("Configured notes_root and codex_sessions must exist")
    return config.get("limits", {})


def session_roots():
    """Only the standard Codex layout has an implicit archive sibling."""
    if SESSION_ROOT.name == "sessions":
        return SESSION_ROOT, SESSION_ROOT.with_name("archived_sessions")
    return (SESSION_ROOT,)


def check_identity(source, session):
    with source.open("rb") as stream:
        meta = json.loads(stream.readline())
    if meta.get("type") != "session_meta" or (meta.get("payload") or {}).get("id") != session:
        raise ValueError("Session identity does not match the requested UUID")


def source_for(session):
    session = str(uuid.UUID(session))
    matches = [p for root in session_roots() for p in root.rglob(f"*{session}*.jsonl")]
    if len(matches) != 1:
        raise ValueError(f"Expected one uncompressed session, found {len(matches)}")
    source = matches[0]
    if source.resolve() != source or not source.is_file():
        raise ValueError("Expected an unlinked local session file")
    if SESSION_ROOT not in source.parents:
        check_identity(source, session)
    return session, source


def state_file(session, track):
    return STATE / (f"{session}.json" if track == "live" else f"{session}.backfill.json")


def pending_file(session, track):
    return state_file(session, track).with_suffix(".pending")


def pending_plan(session, track, state=None):
    path = pending_file(session, track)
    if not path.exists():
        return None
    plan = json.loads(path.read_bytes())
    if state is not None:
        # A crash after checkpoint replacement can leave an already completed plan.
        if (state["offset"], state["prefix_sha256"]) == (plan["end"], plan["sha256"]):
            return None
        if state["offset"] != plan["start"]:
            raise ValueError("Progress conflicts with pending archive")
    return plan


def load_state(session, source, start=0, track="live"):
    path = state_file(session, track)
    if not path.exists():
        plan = pending_plan(session, track)
        if plan:
            if start and start != plan["start"]:
                raise ValueError("Start differs from pending archive")
            start = plan["start"]
        if start < 0:
            raise ValueError("Start must be nonnegative")
        if start:
            with source.open("rb") as stream:
                stream.seek(start - 1)
                if stream.read(1) != b"\n":
                    raise ValueError("Start must be a complete line boundary")
                try:
                    first = json.loads(stream.readline())
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ValueError("Start must identify the start of a turn") from exc
                if first.get("type") != "event_msg" or (first.get("payload") or {}).get("type") != "task_started":
                    raise ValueError("Start must identify the start of a turn")
        return {"offset": start, "coverage_start": start,
                "prefix_sha256": digest_prefix(source, start)}
    state = json.loads(path.read_text(encoding="utf-8"))
    if start and start != state["coverage_start"]:
        raise ValueError("Start differs from stored coverage")
    previous = Path(state["source"])
    if previous != source:
        roots = session_roots()
        moved = (len(roots) == 2 and previous.name == source.name and not previous.exists()
                 and any(a in previous.parents and b in source.parents
                         for a, b in (roots, roots[::-1])))
        if not moved:
            raise ValueError("Session path changed; inspect before continuing")
        check_identity(source, session)
        if digest_prefix(source, state["offset"]) != state["prefix_sha256"]:
            raise ValueError("Previously processed session bytes changed after relocation")
        # Keep the saved path until a verified archive commits this track.
    return state


def prefix_hasher(source, end):
    if end < 0:
        raise ValueError("Invalid prefix length")
    digest = hashlib.sha256()
    remaining = end
    with source.open("rb") as stream:
        while remaining:
            data = stream.read(min(1024 * 1024, remaining))
            if not data:
                raise ValueError("Session was truncated")
            digest.update(data)
            remaining -= len(data)
    return digest


def digest_prefix(source, end):
    return prefix_hasher(source, end).hexdigest()


def _read_batch(session, source, state, max_chars=12000, *, track="live", max_turns=None, stop_at=None):
    if max_chars < 1 or (max_turns is not None and max_turns < 1):
        raise ValueError("Preview budgets must be positive")
    start = state["offset"]
    plan = pending_plan(session, track, state)
    if plan:
        if stop_at is not None and stop_at != plan["end"]:
            raise ValueError("Draft differs from pending archive")
        stop_at = plan["end"]
    boundary = None
    if track == "backfill" and state_file(session, "live").exists():
        live = load_state(session, source)
        boundary = live["coverage_start"]
        if not 0 <= boundary <= live["offset"] <= source.stat().st_size:
            raise ValueError("Invalid live coverage or truncated session")
        if start > boundary or (stop_at is not None and stop_at > boundary):
            raise ValueError("Backfill overlaps live coverage")
    size = source.stat().st_size
    limit = min(size, boundary if boundary is not None else size)
    if stop_at is not None:
        limit = min(limit, stop_at)
    digest = prefix_hasher(source, start)
    checksum = digest.hexdigest()
    if checksum != state["prefix_sha256"]:
        raise ValueError("Previously processed session bytes changed; inspect manually")
    messages = []
    end = start
    pending = []
    pending_chars = 0
    active = False
    count = 0
    turns = 0
    with source.open("rb") as stream:
        stream.seek(start)
        while stream.tell() < limit and (max_turns is None or turns < max_turns):
            position = stream.tell()
            raw = stream.readline(limit - position)
            if not raw or not raw.endswith(b"\n"):
                if limit == boundary:
                    raise ValueError("Live boundary splits a JSONL record")
                break
            digest.update(raw)
            try:
                event = json.loads(raw)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"Invalid complete JSONL record at byte {position}") from exc
            payload = event.get("payload") or {}
            if event.get("type") == "event_msg" and payload.get("type") == "task_started":
                if active:
                    raise ValueError("Nested task boundaries; inspect session")
                active = True
                pending = []
                pending_chars = 0
                continue
            if event.get("type") == "event_msg" and payload.get("type") in ("task_complete", "turn_aborted"):
                if not active:
                    raise ValueError("Encountered end without a matching turn boundary; inspect stored progress")
                if messages and count + pending_chars > max_chars:
                    stream.seek(position)
                    break
                for message in pending:
                    message["turn_status"] = "interrupted" if payload["type"] == "turn_aborted" else "completed"
                    message["turn"] = turns + 1
                messages.extend(pending)
                count += pending_chars
                pending = []
                active = False
                end = stream.tell()
                checksum = digest.hexdigest()
                turns += 1
                if count >= max_chars:
                    break
                continue
            if active and event.get("type") == "response_item" and payload.get("type") == "message":
                role = payload.get("role")
                # Older text replies may lack a phase. Never drop them as acknowledgements.
                phase = payload.get("phase")
                if role == "user" or (role == "assistant" and phase in (None, "final_answer")):
                    parts = [p.get("text", "") for p in payload.get("content", [])
                             if isinstance(p, dict) and p.get("type") in ("input_text", "output_text")]
                    content = "\n".join(part for part in parts if part)
                    # Harness-injected instruction and environment records are not research messages.
                    injected = content.lstrip().startswith(("# AGENTS.md instructions", "<environment_context>"))
                    if content and not (role == "user" and injected):
                        pending.append({"id": payload.get("id"), "time": event.get("timestamp"),
                                        "role": role, "text": content})
                        if role == "assistant" and phase is None:
                            pending[-1]["phase"] = "unspecified"
                        pending_chars += len(content)
        # Legacy live checkpoints may begin at the first user message after turn metadata.
        at_boundary = stream.tell() == boundary
        if at_boundary and active and pending:
            raise ValueError("Live boundary splits substantive messages within a turn")
    if plan and (end, checksum) != (plan["end"], plan["sha256"]):
        raise ValueError("Cannot reproduce pending archive with current source or preview budget")
    result = {"session": session, "source": str(source), "start": start, "end": end,
              "sha256": checksum, "messages": messages, "turns": turns,
              "content_chars": count, "oversized_turn": count > max_chars,
              "remaining_bytes": (boundary if boundary is not None else size) - end}
    if boundary is not None:
        result["backfill_complete"] = at_boundary
        if at_boundary:
            result["remaining_bytes"] = 0
    if plan:
        result["pending_targets"] = plan["targets"]
    return result


PREVIEW_CHARS = 4000
SIGNAL = re.compile(r"更正|纠正|改为|取消|不要|放弃|决定|结论|异常|失败|否决|撤回|"
                    r"\b(?:correction|instead|cancelled|decision|failed|rejected|do not)\b", re.I)


def message_limits(batch, max_chars):
    """Keep short instructions intact and share the remaining display space."""
    remaining = min(PREVIEW_CHARS, max_chars)
    sizes = [len(m["text"]) for m in batch["messages"]]
    for n, i in enumerate(sorted(range(len(sizes)), key=sizes.__getitem__)):
        sizes[i] = min(sizes[i], remaining // (len(sizes) - n))
        remaining -= sizes[i]
    return sizes


def message_parts(text, budget):
    """Fold code and exact repetitions first. All omitted ranges remain addressable."""
    spans = []
    marker = previous = None
    pos = 0
    for line in text.splitlines(keepends=True):
        show = line != previous
        fence = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if marker:
            show = line.strip().startswith(marker) and not line.strip().strip(marker[0])
            if show:
                marker = None
        elif fence:
            marker = fence[1]
        if show:
            if spans and spans[-1][1] == pos:
                spans[-1][1] += len(line)
            else:
                spans.append([pos, pos + len(line)])
                if len(spans) > 8:
                    break
        previous = line
        pos += len(line)

    sampled = marker or len(spans) > 8 or sum(b - a for a, b in spans) > budget
    if sampled:
        # Cues help locate a change, but never stand in for reviewing omitted prose.
        edge = budget // 4
        spans = [[0, edge], [len(text) - edge, len(text)]]
        middle = len(text) // 2
        for left, right in ((edge, middle), (middle, len(text) - edge)):
            hit = SIGNAL.search(text, left, right)
            center = hit.start() if hit else (left + right) // 2
            start = max(left, min(center - edge // 2, right - edge))
            spans.append([start, start + edge])
        if not edge:
            spans = [[0, budget]]
    shown, omitted = [], []
    pos = 0
    for start, end in sorted(spans):
        if start > pos:
            omitted.append([pos, start])
        if end > start:
            shown.append([start, end, text[start:end]])
        pos = end
    if pos < len(text):
        omitted.append([pos, len(text)])
    return dict(chars=len(text), mode="sampled" if sampled else "folded", spans=shown, omitted=omitted)


def preview(session, source, state, max_chars=12000, *, track="live", max_turns=None,
            stop_at=None, excerpt=None):
    batch = _read_batch(session, source, state, max_chars, track=track, max_turns=max_turns, stop_at=stop_at)
    if excerpt:
        key, first, last = excerpt
        first, last = int(first), int(last)
        matches = [m for m in batch["messages"] if m["id"] == key]
        if len(matches) != 1 or not 0 <= first < last <= len(matches[0]["text"]) or last - first > PREVIEW_CHARS:
            raise ValueError("Use one preview message ID and a valid range of up to 4000 characters")
        return {"session": session, "sha256": batch["sha256"], "id": key,
                "range": [first, last], "text": matches[0]["text"][first:last]}
    clipped = []
    for m, limit in zip(batch["messages"], message_limits(batch, max_chars)):
        if len(m["text"]) > limit:
            clipped.append(m["id"])
            m.update(message_parts(m.pop("text"), limit))
    if clipped:
        batch["review_required"] = clipped
    return batch


def atomic_write(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def save_json(path, value):
    atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


@contextmanager
def archive_lock(state_dir=None):
    """Serialize short write sections across chats that share daily notes."""
    state = STATE if state_dir is None else state_dir
    state.mkdir(parents=True, exist_ok=True)
    with (state / ".archive.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield  # Closing the handle releases the OS lock even on failure.


def commit(session, source, state, end, expected, track="live"):
    if end <= state["offset"]:
        raise ValueError("End must advance the stored offset")
    with source.open("rb") as stream:
        stream.seek(end - 1)
        if stream.read(1) != b"\n":
            raise ValueError("End must be a complete line boundary")
    if digest_prefix(source, end) != expected:
        raise ValueError("Preview hash changed; preview again")
    entry = {"source": str(source), "coverage_start": state["coverage_start"],
             "offset": end, "prefix_sha256": expected}
    save_json(state_file(session, track), entry)
    return entry


def recorded_tasks(text, session):
    """Associate each source with its own task, even when several tasks have the same title."""
    lines = text.removeprefix("\ufeff").splitlines()
    obsidian_notes.unwrap_sources(lines)
    tasks = {}
    start = parent = summary = None
    for i, row in prose_lines(lines, body_start(lines)):
        if row.startswith(("# ", "## ")):
            start = parent = i if row.startswith("## ") else None
            summary = None
        elif parent is not None and row.startswith("### ") and (summary is not None or start != parent):
            start = i
            summary = None
        folded = i > 0 and lines[i - 1] == obsidian_notes.SOURCE_HEADER
        if summary is None and (row.startswith(("来源：Codex ", "来源：本地文件 ")) or (folded and row.startswith("来源："))):
            if start is not None:
                summary = "\n".join(lines[start:i - 1 if folded else i]).strip()
                if start != parent:
                    summary = lines[parent] + "\n" + summary
            elif folded:
                # A detached generated source must not pass as a legacy inline citation.
                summary = ""
        for part in row.split("来源：Codex ")[1:]:
            line = part.partition("。")[0]
            match = re.match(r'(?:会话|聊天(?:“[^”]*”(?:，聊天)?)?)\s*`([^`]+)`', line)
            if match and match[1] == session:
                for token in re.finditer(r"`([^`]+)`", line[match.end():]):
                    if token[1].startswith("msg_") or token.string.startswith("（", token.end()):
                        source = token[1]
                        if source in tasks and tasks[source] != summary:
                            raise ValueError(f"Source {source} is ambiguous across task summaries")
                        tasks[source] = summary
    return tasks


def recorded_ids(text, session):
    return set(recorded_tasks(text, session))


def read_note(path):
    if path.is_symlink():
        raise ValueError("Refusing to replace a linked daily note")
    return path.read_bytes() if path.exists() else None


def legacy_section(existing, session, title):
    """Find a manual task whose only Codex provenance is the note's sources list."""
    ref = f"agent:codex/{session}"
    if not existing or ref.encode() not in existing:
        return None
    lines = existing.decode("utf-8-sig").splitlines()
    first = body_start(lines)
    in_sources = False
    for row in lines[1:first]:
        if row and not row[0].isspace() and not row.startswith("- "):
            in_sources = row.rstrip() == "sources:"
        if in_sources and row.strip() in (f'- "{ref}"', f"- '{ref}'", f"- {ref}"):
            break
    else:
        return None
    titles = list(headings(lines, first))
    matches = [h for h in titles if h[1:] == (2, title)]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("Ambiguous legacy task heading")
    start = matches[0][0] + 1
    end = section_end(matches[0], titles, len(lines))
    body = "\n".join(lines[start:end]).strip()
    obsidian_notes.unwrap_sources(lines)
    visible = "\n".join(row for _, row in prose_lines(lines[:end], start))
    if re.search(r"^来源：(Codex |本地文件 )", visible, re.M):
        return None
    return body, visible


def check_legacy_coverage(section, entry, allowed):
    """Acknowledge a reviewed manual log without rewriting it or inventing IDs."""
    proof = entry.get("covered_by")
    if (section is None or entry.get("append_to") is not None or entry.get("reuse_existing")
            or not isinstance(proof, dict) or not proof
            or section[0] != entry["body"].replace("\r\n", "\n").strip()):
        raise ValueError("Verify the exact legacy task and supply covered_by for each reply")
    messages = [allowed[key] for key in entry["sources"]]
    replies = [m for m in messages if m["role"] == "assistant"]
    if (set(proof) != {m["id"] for m in replies}
            or {m["turn"] for m in messages} != {m["turn"] for m in replies}
            or any(m["turn_status"] != "completed" for m in messages)):
        raise ValueError("covered_by needs one verified answer for every included turn")

    def shared(value, answer):
        if not isinstance(value, str) or not value.strip() or len(value.splitlines()) != 1:
            return False
        # A partial run ID or count (e.g. 12 inside 112) is not matching evidence.
        literal = re.compile(r"(?<![a-zA-Z0-9_])" + re.escape(value) + r"(?![a-zA-Z0-9_])")
        return literal.search(section[1]) and literal.search(answer)

    for reply in replies:
        pair = proof[reply["id"]]
        if (not isinstance(pair, list) or len(pair) != 2
                or not all(shared(s, reply["text"]) for s in pair)
                or pair[0] in pair[1] or pair[1] in pair[0]):
            raise ValueError("covered_by requires a shared run or artifact and a separate result")


def render_entry(existing, entry, session, allowed, present):
    """Append a task, or explicitly attach new evidence to one identical task."""
    reuse = entry.get("reuse_existing", False)
    if not isinstance(reuse, bool):
        raise ValueError("reuse_existing must be a boolean")
    missing = [item for item in entry["sources"] if item not in present]
    if present and missing and not reuse:
        raise ValueError(f"Partially overlapping source IDs. Missing {missing}. "
                         "Use reuse_existing only for the same task.")
    if not missing and not reuse:
        return existing

    sources = "、".join(
        f"`{item}`（{allowed[item]['time']}，{allowed[item]['turn_status']}）"
        for item in missing
    )
    updated, evidence = obsidian_notes.append_task(
        existing, entry["title"], entry["body"],
        f"来源：Codex 会话 `{session}`，消息 {sources}。", reuse=reuse, append_to=entry.get("append_to"))
    if present and not present <= recorded_ids(evidence, session):
        raise ValueError("Cannot reuse a different section for an existing source")
    return updated if missing else existing


def prepare_notes(batch, draft, log_dir):
    """Validate every destination and message before creating any file."""
    session = batch["session"]
    local_zone = TIMEZONE or load_timezone("Asia/Shanghai")
    allowed = {message["id"]: message for message in batch["messages"]}
    if None in allowed or len(allowed) != len(batch["messages"]):
        raise ValueError("Missing or duplicated source message IDs")
    entries = draft["entries"]
    ignored = list(draft["ignored"])
    if len(ignored) != len(set(ignored)):
        raise ValueError("Duplicate ignored message ID")
    for item in ignored:
        if item not in allowed:
            raise ValueError("Ignored message ID is unknown")
        text = allowed[item]["text"].strip().rstrip("。.!！,， \t\r\n").lower()
        if text not in TRIVIAL_MESSAGES:
            raise ValueError("Cannot ignore substantive message; account for it or stop before advancing")
    writes = {}
    originals = {}
    recorded = {}
    base = (PROJECTS_ROOT if PROJECTS_ROOT is not None else ROOT.parent / "projects").resolve()
    registered = None
    if OBSIDIAN_VAULT is not None:
        if not (OBSIDIAN_VAULT / ".obsidian").is_dir() or OBSIDIAN_VAULT not in base.parents:
            raise ValueError("The configured Obsidian vault must contain the projects directory")
        if base.relative_to(OBSIDIAN_VAULT).parts[0].startswith("."):
            raise ValueError("Cannot write notes to a hidden vault directory")
        if entries:
            index = base / "README.md"
            if not index.is_file() or index.resolve() != index:
                raise ValueError("Expected a local project index in the bound vault")
            registered, _ = project_targets(index, index.read_text(encoding="utf-8-sig"))

    def destination_for(value):
        if not value:
            raise ValueError("Each entry needs a log directory")
        requested = Path(value)
        destination = requested.resolve()
        if base not in destination.parents:
            raise ValueError("Log directory must be inside the projects directory")
        if registered is not None:
            if requested != destination or destination.parent == base:
                raise ValueError("Use the absolute, unlinked log directory of a registered project")
            expected, owner = project_log_folder(destination.parent, registered)
            if destination != expected:
                raise ValueError(f"Expected {expected} for {owner}")
            return expected, owner
        # Legacy configurations without a vault retain explicit log directory routing.
        owner = None
        if destination.name.casefold() in {"日志", "log", "logs"} and destination.parent != base:
            owner = destination.parent.name
        return destination, owner

    if log_dir:
        destination_for(log_dir)
    claimed = set()
    claimed_by_path = {}
    covered = {}
    tasks = []
    for entry in entries:
        ids = entry["sources"]
        if not ids or any(item not in allowed for item in ids):
            raise ValueError("Entry has unknown or missing source message")
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate source message in entry")
        destination, project = destination_for(entry.get("log_dir", log_dir))
        date = entry["date"]
        if datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d") != date:
            raise ValueError("Invalid date")
        if not any(datetime.fromisoformat(allowed[item]["time"].replace("Z", "+00:00"))
                   .astimezone(local_zone).date().isoformat() == date for item in ids):
            raise ValueError("Entry date is not supported by its source messages")
        if not entry["title"].strip() or not entry["body"].strip():
            raise ValueError("Empty entry")
        if any(not isinstance(item, str) or not item or re.search(r"[`\r\n]", item) for item in ids):
            raise ValueError("Invalid source ID")
        path = destination / (date + ".md")
        if claimed_by_path.setdefault(path, set()).intersection(ids):
            raise ValueError("Source message repeated within the same daily note")
        claimed_by_path[path].update(ids)
        claimed.update(ids)
        expected = obsidian_notes.task_text(entry["title"], entry["body"], append_to=entry.get("append_to"))
        mode = entry["covered_by"] if "covered_by" in entry else entry.get("reuse_existing", False)
        tasks.append((str(path), sorted(ids), expected, mode))
        if path not in originals:
            originals[path] = read_note(path)
            recorded[path] = recorded_tasks((originals[path] or b"").decode("utf-8-sig"), session)
        present = set(ids).intersection(recorded[path])
        legacy = None
        if not present and entry.get("append_to") is None:
            legacy = legacy_section(originals[path], session, entry["title"])
        if legacy is not None or "covered_by" in entry:
            check_legacy_coverage(legacy, entry, allowed)
            covered.setdefault(path, set()).update(ids)
            continue
        if present:
            for item in present:
                prior = recorded[path][item]
                # Old inline citations may have no structured task to compare.
                if prior is not None and prior != expected:
                    raise ValueError(f"Source {item} already has a different summary in {path}. "
                                     "Reconcile the existing task before retrying.")
        existing = writes.get(path, originals[path])
        if not existing:
            existing = obsidian_notes.new_log(date, project)
        updated = render_entry(existing, entry, session, allowed, present)
        if updated != existing:
            writes[path] = updated
    if claimed.intersection(ignored) or claimed.union(ignored) != set(allowed):
        raise ValueError("Every source message must be accounted for, not both ignored and recorded")
    for path, contents in writes.items():
        if not claimed_by_path[path] <= recorded_ids(contents.decode(), session) | covered.get(path, set()):
            raise ValueError("Source lines must be visible in the daily note body before archiving")
    plan = {key: batch[key] for key in ("start", "end", "sha256")}
    plan["targets"] = {str(path): sorted(ids) for path, ids in claimed_by_path.items()}
    plan["tasks_sha256"] = hashlib.sha256(json.dumps(sorted(tasks), sort_keys=True).encode()).hexdigest()
    return originals, writes, plan


def archive(session, source, state, draft_path, log_dir, max_chars, track="live", *,
            max_turns=None, dry_run=False):
    draft = json.loads(Path(draft_path).read_text(encoding="utf-8-sig"))
    batch = _read_batch(session, source, state, max_chars, track=track,
                        max_turns=max_turns, stop_at=draft["end"])
    if any(draft[key] != batch[key] for key in ("start", "end", "sha256")):
        raise ValueError("Preview changed. Prepare a new draft")
    if batch["end"] == batch["start"]:
        raise ValueError("No completed turn to archive")
    clipped = {m["id"] for m, cap in zip(batch["messages"], message_limits(batch, max_chars))
               if len(m["text"]) > cap}
    reviewed = draft.get("reviewed", [])
    if not isinstance(reviewed, list) or set(reviewed) != clipped or len(reviewed) != len(clipped):
        raise ValueError("Inspect omitted ranges, then list the reviewed message IDs in the draft")
    originals, writes, plan = prepare_notes(batch, draft, log_dir)
    result = {"end": batch["end"], "unchanged": [str(p) for p in originals if p not in writes]}
    if dry_run:
        result.update(dry_run=True, start=batch["start"],
                      would_create=[str(p) for p in writes if originals[p] is None],
                      would_update=[str(p) for p in writes if originals[p] is not None])
    else:
        result["archived"] = [str(path) for path in writes]
    if digest_prefix(source, batch["end"]) != batch["sha256"]:
        raise ValueError("Session changed while preparing archive")
    # A dry run is a snapshot. Even acquiring the write lock would create state.
    with nullcontext() if dry_run else archive_lock():
        if state_file(session, track).exists():
            current = load_state(session, source, track=track)
            if current != state:
                if not writes and (current["offset"], current["prefix_sha256"]) == (batch["end"], batch["sha256"]):
                    return result
                raise ValueError("Stored progress changed. Preview again")
        elif "source" in state:
            raise ValueError("Stored progress disappeared. Preview again")
        other = "live" if track == "backfill" else "backfill"
        opposite = load_state(session, source, track=other) if state_file(session, other).exists() else None
        if pending_plan(session, other, opposite):
            raise ValueError(f"Finish the pending {other} archive first")
        if opposite:
            if track == "backfill" and batch["end"] > opposite["coverage_start"]:
                raise ValueError("Backfill overlaps live coverage")
            if track == "live" and state["coverage_start"] < opposite["offset"]:
                raise ValueError("Live start overlaps backfill coverage")
        pending = pending_plan(session, track, state)
        if pending:
            # Older manifests pinned paths and IDs but did not include a task digest.
            expected = {"tasks_sha256": plan["tasks_sha256"], **pending}
            if expected != plan:
                raise ValueError("Restore the pending archive targets, source IDs and summaries before retrying")
        if any(read_note(path) != old for path, old in originals.items()):
            raise ValueError("A daily note changed during preparation. Retry the draft")
        if dry_run:
            return result
        if writes and not pending:
            save_json(pending_file(session, track), plan)
        for path, contents in writes.items():
            if read_note(path) != originals[path]:
                raise ValueError("A daily note changed before replacement. Retry the draft")
            atomic_write(path, contents)
        if any(read_note(path) != writes.get(path, old) for path, old in originals.items()):
            raise ValueError("Could not verify all daily notes. Retry the draft")
        commit(session, source, state, batch["end"], batch["sha256"], track)
        pending_file(session, track).unlink(missing_ok=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("preview", "archive"))
    parser.add_argument("--config", required=True, help="Path to private TOML configuration")
    parser.add_argument("--session", required=True)
    parser.add_argument("--start", type=int, default=0,
                        help="Initial byte boundary; earlier history remains unprocessed")
    parser.add_argument("--max-chars", type=int, help="Override the history character budget")
    parser.add_argument("--max-turns", type=int, help="Maximum number of whole turns per batch")
    parser.add_argument("--excerpt", nargs=3, metavar=("ID", "START", "END"),
                        help="Preview one zero-based [start,end) character range from a message")
    parser.add_argument("--track", choices=("live", "backfill"), default="live")
    parser.add_argument("--draft", help="Agent-authored JSON draft")
    parser.add_argument("--dry-run", action="store_true",
                        help="Validate an archive draft and list daily note changes without writing")
    parser.add_argument("--log-dir", help="Target project log directory")
    args = parser.parse_args()
    if args.dry_run and args.action != "archive":
        parser.error("--dry-run is only for archive. Preview is already read-only")
    if args.excerpt and args.action != "preview":
        parser.error("--excerpt is read-only and requires preview")
    try:
        run_command(args, parser)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))


def run_command(args, parser):
    limits = configure(args.config)
    if args.max_chars is None:
        args.max_chars = limits.get("history_chars", 12000)
    if args.max_turns is None:
        args.max_turns = limits.get("history_turns")
    if any(type(x) is not int or x < 1 for x in (args.max_turns, args.max_chars) if x is not None):
        parser.error("History budgets must be positive integers")
    session, source = source_for(args.session)
    state = load_state(session, source, args.start, args.track)
    if args.action == "preview":
        result = preview(session, source, state, args.max_chars, track=args.track,
                         max_turns=args.max_turns, excerpt=args.excerpt)
    else:
        if not args.draft:
            parser.error("archive requires --draft")
        result = archive(session, source, state, args.draft, args.log_dir, args.max_chars, args.track,
                         max_turns=args.max_turns, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
