"""Literal, non-recursive query expansion for an optional user-owned glossary."""

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib
import unicodedata


def normalize(text):
    value = unicodedata.normalize("NFKC", text).casefold()
    # Letter-to-letter separators only. Keep signs, Miller indices and numeric suffixes.
    value = re.sub(r"(?<=[a-z])[-‐‑–](?=[a-z])", " ", value)
    return " ".join(value.split())


def load(path):
    raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    terms = raw.get("terms")
    if not isinstance(terms, dict) or not terms or raw.keys() != {"terms"}:
        raise ValueError("Expected [terms.<name>] in the terminology file")
    glossary = {}
    for name, entry in terms.items():
        if (not isinstance(entry, dict) or "canonical" not in entry
                or entry.keys() - {"canonical", "aliases", "related"}
                or not all(isinstance(entry.get(k, []), list) for k in ("aliases", "related"))):
            raise ValueError(f"Invalid terminology entry: {name}")
        related = entry.get("related", [])
        forms = [entry["canonical"], *entry.get("aliases", [])]
        if not all(isinstance(s, str) and normalize(s) for s in forms + related):
            raise ValueError(f"Empty or non-text term: {name}")
        variants = tuple(dict.fromkeys(map(normalize, forms)))
        for key in variants:
            if key in glossary:
                raise ValueError(f"Ambiguous terminology alias: {key}")
            glossary[key] = (variants, tuple(map(normalize, related)))
    return glossary


def for_config(config):
    if config is None:
        return {}
    path = config.resolve().with_name("terminology.toml")
    if not path.exists():
        return {}
    if path.resolve() != path or not path.is_file():
        raise ValueError("Expected a local terminology.toml file")
    return load(path)


def pattern(value):
    # ASCII boundaries still allow Chinese prose adjoining an abbreviation.
    prefix = r"(?<![a-z0-9])" if re.match("[a-z0-9]", value) else ""
    suffix = r"(?![a-z0-9])" if re.search("[a-z0-9]$", value) else ""
    if value == "md":
        prefix += r"(?<!\.)"  # A Markdown extension is not molecular dynamics.
    if value[0].isdigit():
        prefix += r"(?<!\d\.)"
        if "." in value:
            prefix += r"(?<![−+-])"
    if value[-1].isdigit():
        suffix += r"(?!\.\d)"
    return re.compile(prefix + re.escape(value) + suffix)


@dataclass(frozen=True)
class Term:
    literal: re.Pattern
    aliases: tuple
    related: tuple

    def find(self, text):
        for level, forms in enumerate(((self.literal,), self.aliases, self.related)):
            for form in forms:
                if match := form.search(text):
                    return level, match
        return 3, None


def compile_query(query, glossary, *, related=False):
    """Longest known phrase wins. All remaining whitespace-separated keys are required."""
    words = normalize(query).split()
    if not words:
        raise ValueError("Supply a non-empty retrieval key")
    width = max((len(key.split()) for key in glossary), default=1)
    result = []
    while words:
        for size in range(min(width, len(words)), 0, -1):
            key = " ".join(words[:size])
            if key in glossary or size == 1:
                break
        if (size == 1 and len(words) > 1 and words[1].isdecimal()
                and re.fullmatch(r"[^\W\d_]+", key)):
            size = 2
            key += " " + words[1]
        variants, nearby = glossary.get(key, ((), ()))
        result.append(Term(pattern(key), tuple(pattern(v) for v in variants if v != key),
                           tuple(pattern(v) for v in nearby) if related else ()))
        del words[:size]
    return result
