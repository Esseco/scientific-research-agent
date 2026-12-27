"""Rank current passages while keeping each candidate tied to a single project and line."""

from collections import Counter
from dataclasses import dataclass
import re

if __package__:
    from . import decisions, project_context as context, terminology
else:
    import decisions
    import project_context as context
    import terminology


# These phrases flag passages for review. They never assign a scientific state.
REVIEW = re.compile(r"待核实|待验证|尚未验证|未验证|待复核|工作假设|暂定|初步结论|旧版|不再适用|已被替代|"
                    r"\b(?:hypothesis|preliminary|unresolved|unverified|superseded|under review)\b", re.I)
LESSON = re.compile(r"注意|不能|避免|限制|过滤|排除|异常|失败|仅适用|先查|默认|阈值|规则|判据|适用范围|"
                    r"公式|策略|检查|约束|要求|先核对|需核对|不得|强制|误差|上限|失效|警告|"
                    r"\b(?:avoid|must|only if|failed|warning|limit|default|check|exclude|pitfall|threshold)\b", re.I)


@dataclass(frozen=True)
class Hit:
    project: str
    file: str
    title: str
    number: int
    line: str
    quality: int
    rank: tuple
    focus: int
    decision: decisions.Decision | None = None
    notice: str = ""

    @property
    def location(self):
        if self.decision:
            return f"{self.decision.location} · {self.decision.stamp}"
        return f"{self.file} L{self.number}" + (f" · {self.title}" if self.title else "")

    @property
    def reason(self):
        return ("literal", "alias", "related")[self.quality]

    def snippet(self, size):
        if self.decision:
            entry = self.decision
            pointer = f"--decision {entry.key}"
            if self.notice:
                text = f"[{self.notice}] {pointer}"
            else:
                text = f"[{entry.scope}] {entry.claim} · {entry.evidence}"
            # A clipped condition or negation could reverse a recorded judgment.
            if len(text) > size:
                text = pointer
            return text if len(text) <= size else "…"
        if self.notice:
            prefix = f"[{self.notice}] "
            if size < len(prefix)+3:
                return "…"
            return prefix + self.excerpt(size-len(prefix))
        return self.excerpt(size)

    def excerpt(self, size):
        if len(self.line) <= size:
            return self.line
        if self.focus < size // 2:
            return self.line[:size - 1] + "…"
        start = min(self.focus - size // 3, len(self.line) - size + 1)
        if start + size - 1 == len(self.line):
            return "…" + self.line[start:]
        return "…" + self.line[start:start + size - 2] + "…"


def decision_hit(project, versions, keys):
    """Match an old phrase only as a pointer to the latest revision."""
    latest = versions[-1]
    for entry in reversed(versions):
        text = terminology.normalize(" ".join((entry.key, entry.title, entry.scope, entry.claim)))
        quality = max(key.find(text)[0] for key in keys)
        if quality == 3:
            continue
        notice = ""
        if latest.state in decisions.RETIRED:
            notice = "retired"
        elif entry != latest:
            notice = "previous wording"
        return Hit(project, latest.file, latest.title, latest.number, latest.claim if not notice else "",
                   quality, (quality, -1), 0, latest, notice)


def candidates(note, project, query, keys, *, basic=False):
    timelines = {}
    for path in context.answer_files(note):
        file = path.relative_to(note.parent).as_posix()
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        managed = decisions.collect(timelines, file, lines)
        flagged = any(re.match(r"""^(?:status|lifecycle):\s*["']?(?:planned|hypothesis|preliminary|unresolved)\b""",
                               line, re.I) for line in lines[:context.body_start(lines)])
        filename = terminology.normalize(path.stem)
        first = True
        for title, number, line, _, opening in context.current_lines(path, lines=lines, managed=managed):
            # Strip links before both matching and cropping, keeping the original line number.
            line = " ".join(context.without_links(line, "…").split())
            body = terminology.normalize(line)
            if opening:
                heading = terminology.normalize(context.without_links(title, "…"))
                headings = [key.find(heading)[0] for key in keys]
                labels = [min(h, key.find(filename)[0]) for h, key in zip(headings, keys)]
            body_hits = [key.find(body) for key in keys]
            matches = [min(a, b) for a, (b, _) in zip(labels, body_hits)]
            quality = max(matches)
            first_line, first = first, False
            if quality == 3:
                continue
            evidence = [match for level, match in body_hits if level <= quality]
            # A filename alone is a lead once per file, a heading once per section.
            if not evidence and not (opening and (basic or first_line or min(headings) <= quality)):
                continue
            named = opening and max(labels) <= quality
            in_heading = opening and max(headings) <= quality
            if opening and heading == query:
                tier = 0
            elif named and (basic or in_heading or len(evidence) == len(keys)):
                tier = 1
            elif evidence:
                tier = 2
            else:
                tier = 3
            focus = min((m.start() for m in evidence), default=0)
            # An abbreviation repeated in filenames is weak evidence for a method.
            prose = [m for m in evidence if body[m.start()-1:m.start()] != "_" and body[m.end():m.end()+1] != "_"]
            repeated = any(m.re.search(body, m.end()) for m in prose)
            # Prefer a complete answer over a passing mention or a list of many topics.
            rank = (quality, tier, len(prose) != len(keys), not in_heading, sum(matches),
                    not opening, not repeated, len(heading) if in_heading else 0)
            notice = "review" if flagged or REVIEW.search(title + " " + line) else ""
            yield Hit(project, file, title, number, line, quality, rank, focus, notice=notice)
    for versions in timelines.values():
        if hit := decision_hit(project, versions, keys):
            yield hit


def best(hits):
    """Preserve ambiguity for single-project questions, including multiple lines in one section."""
    def priority(hit):
        return hit.rank[:2]
    ordered = sorted(hits, key=priority)
    return [hit for hit in ordered[:3] if priority(hit) == priority(ordered[0])]


def recall(note, query, glossary, limit):
    keys = terminology.compile_query(query, glossary)
    hits = best(candidates(note, "", terminology.normalize(query), keys))
    if not hits:
        return "[No current match]"
    reason = f"[{hits[0].reason}]\n" if hits[0].quality else ""
    if len(hits) > 1:
        result = "[Multiple matches · narrow the terms]\n" + "\n".join(h.location for h in hits)
    else:
        prefix = hits[0].location + "\n"
        result = prefix + hits[0].snippet(max(3, limit - len(reason) - len(prefix)))
    text = reason + result
    return text if len(text) <= limit else text[:limit-1] + "…"


def search(targets, query, glossary, *, top_k=5, related=False, strategy="discover"):
    """Rank across projects. Reserve overflow from any one project for unfilled slots."""
    keys = terminology.compile_query(query, glossary, related=related)
    rows = []
    for note, name in targets.items():
        hits = candidates(note, name, terminology.normalize(query), keys, basic=strategy == "terms")
        rows.extend(best(hits) if strategy == "terms" else hits)
    if strategy != "terms":
        rows.sort(key=lambda h: h.rank)
    first, second, extra = [], [], []
    seen = set()
    counts = Counter()
    for hit in rows:
        section = (hit.project, hit.file, hit.title, hit.decision.key if hit.decision else None)
        if section in seen:
            continue
        seen.add(section)
        slot = min(2, counts[hit.project]) if strategy == "discover" else 0
        (first, second, extra)[slot].append(hit)
        counts[hit.project] += 1
    # Related concepts never displace literal/alias evidence even from a prolific project.
    return sorted(first + second + extra, key=lambda h: h.quality == 2)[:top_k]


def experience(targets, focus, query, glossary, limit):
    """Keep one local lead and up to two peers, or three peers when planning a new study."""
    keys = terminology.compile_query(query, glossary)
    normalized = terminology.normalize(query)
    leads = []
    for note, name in targets.items():
        options = []
        for hit in candidates(note, name, normalized, keys):
            if hit.decision:
                priority = 0 if hit.decision.state == "verified" or hit.notice else 1
            else:
                # A matching filename or navigation list alone is not reusable experience.
                prose = re.sub(r"`[^`]*`", "", hit.title + " " + hit.line)
                if hit.rank[1] == 3 or not (hit.notice or LESSON.search(prose)):
                    continue
                if hit.line.startswith(("返回 …", "See …")):
                    continue
                priority = 2
            options.append(((hit.quality, priority, hit.rank), hit))
        if options:
            leads.append(min(options, key=lambda item: item[0]))
    leads.sort(key=lambda item: item[0])
    local = [h for _, h in leads if h.project == focus]
    peers = [h for _, h in leads if h.project != focus]
    chosen = local + peers[:2 if focus else 3]
    return render(chosen, len(targets), min(limit, 720), experience_for=focus or "")


def render(hits, count, limit, *, experience_for=None):
    unit = "project" if count == 1 else "projects"
    mode = "Current notes" if experience_for is None else "Leads only · verify scope"
    header = f"[{mode} · {count} {unit} · no logs · {len(hits)} selected]"
    if not hits:
        return header + ("\n[No current match]" if experience_for is None else "\n[No qualifying lead]")
    rows = [header]
    remaining = limit - len(header)
    for i, hit in enumerate(hits):
        label = f"{hit.project} · {hit.location} [{hit.reason}]"
        if experience_for is not None:
            label = ("[local] " if hit.project == experience_for else "[peer] ") + label
        share = remaining // (len(hits) - i)
        size = min(remaining, max(share, len(label) + 32)) - len(label) - 2
        if size < 3:
            hint = "[More results exceed budget]"
            if len(hint) + 1 <= remaining:
                rows.append(hint)
            break
        line = hit.snippet(size)
        rows.extend((label, line))
        remaining -= len(label) + len(line) + 2
    return "\n".join(rows)
