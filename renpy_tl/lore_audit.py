"""Deterministic, GPU-free audit of lore cards against canonical metadata."""
import json
import re
from pathlib import Path

from .canonical import apply_canonical_entry, load_canonical
from .common import read_text, write_atomic
from .llm import _character_codes, load_lore


ERROR_ISSUES = frozenset({
    "uk_mismatch", "uk_empty", "generic_rich_card", "duplicate_uk",
    "gender_missing", "gender_mismatch", "address_forbidden",
})
RICH_FIELDS = ("role", "relations", "address_to", "voice", "notes")
ADDRESS_FIELDS = ("uk", "title", "relations", "address_to", "notes")
GENDER_CONTEXT_FIELDS = ("notes", "relations", "voice", "address_to")
MASCULINE_RE = re.compile(r"\b(?:він|його|був|сказав)\b", re.IGNORECASE)
FEMININE_RE = re.compile(r"\b(?:вона|її|була|сказала)\b", re.IGNORECASE)
CYRILLIC_SIS_RE = re.compile(r"\bсис\b", re.IGNORECASE)
LATIN_SIS_RE = re.compile(r"\bsis\b", re.IGNORECASE)
PAPA_RE = re.compile(r"\bпап[аиу]\b", re.IGNORECASE)


def _string(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _load_glossary(cfg):
    path = cfg.get("glossary") if isinstance(cfg, dict) else None
    if not path or not Path(path).is_file():
        return {}
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _normalized_uk(value):
    return " ".join(_string(value).strip().casefold().split())


def _gender(value):
    return _string(value).strip().casefold()


def _canonical_entry(canonical, code):
    entry = canonical.get(code) if isinstance(canonical, dict) else None
    return entry if isinstance(entry, dict) else {}


def _address_matches(text):
    """Return suspicious address forms, ignoring explained Latin 'sis'."""
    text = _string(text)
    matches = [match.group(0) for match in CYRILLIC_SIS_RE.finditer(text)]
    if "англ" not in text.casefold():
        matches.extend(match.group(0) for match in LATIN_SIS_RE.finditer(text))
    matches.extend(match.group(0) for match in PAPA_RE.finditer(text))
    return list(dict.fromkeys(matches))


def audit_lore(cfg, lore=None, glossary=None, canonical=None):
    """Audit lore characters without calling an LLM.

    Optional arguments make the checks convenient to use with fixtures. When
    omitted, sources are loaded through the same profile helpers as ``lore``.
    """
    if lore is None:
        lore = load_lore(cfg) or {}
    if glossary is None:
        glossary = _load_glossary(cfg)
    if canonical is None:
        canonical = load_canonical(cfg, glossary)
    if not isinstance(lore, dict):
        lore = {}
    if not isinstance(glossary, dict):
        glossary = {}
    if not isinstance(canonical, dict):
        canonical = {}
    characters = lore.get("characters")
    if not isinstance(characters, dict):
        characters = {}
    glossary_characters = glossary.get("characters")
    if not isinstance(glossary_characters, dict):
        glossary_characters = {}

    rows = []
    counts = {}

    def add(key, code, issue, field, detail):
        rows.append({"key": key, "code": code, "issue": issue,
                     "field": field, "detail": detail})
        counts[issue] = counts.get(issue, 0) + 1

    # Use the first code in a grouped key for all canonical comparisons.
    for original_key in sorted(characters, key=str):
        key = str(original_key)
        raw_card = characters[original_key]
        card = raw_card if isinstance(raw_card, dict) else {}
        codes = _character_codes(key)
        code = codes[0] if codes else key
        canonical_entry = _canonical_entry(canonical, code)
        kind = _string(canonical_entry.get("kind")).strip().casefold()
        canonical_gender = _string(canonical_entry.get("gender")).strip().casefold()
        uk = _string(card.get("uk")).strip()

        if kind == "named":
            name_uk = _string(canonical_entry.get("name_uk")).strip()
            if not uk:
                add(key, code, "uk_empty", "uk", "named card has empty uk")
            elif name_uk and uk != name_uk:
                add(key, code, "uk_mismatch", "uk",
                    "canonical=%s; card=%s" % (name_uk, uk))

        if kind == "generic":
            # The canonical generic template contains explanatory role and notes;
            # it is not a biography. Only deviations from that template are rich.
            template = apply_canonical_entry(code, {}, canonical)
            rich_fields = []
            for field in RICH_FIELDS:
                value = _string(card.get(field)).strip()
                expected = _string(template.get(field)).strip()
                if value and value != expected:
                    rich_fields.append(field)
            if rich_fields:
                add(key, code, "generic_rich_card", ",".join(rich_fields),
                    "generic card has specific fields: %s" % ", ".join(rich_fields))

        card_gender = _gender(card.get("gender"))
        if canonical_gender in ("f", "m") and card_gender in ("", "за контекстом"):
            add(key, code, "gender_missing", "gender",
                "canonical gender=%s" % canonical_gender)
        expected_gender = {"f": "жіноча", "m": "чоловіча"}.get(canonical_gender, "")
        if expected_gender and card_gender in ("жіноча", "чоловіча") \
                and card_gender != expected_gender:
            add(key, code, "gender_mismatch", "gender",
                "canonical=%s; card=%s" % (canonical_gender, card_gender))
        if kind == "generic" and card_gender in ("жіноча", "чоловіча"):
            add(key, code, "generic_gender", "gender",
                "generic card has explicit gender: %s" % card_gender)

        for field in ADDRESS_FIELDS:
            matches = _address_matches(card.get(field))
            if matches:
                add(key, code, "address_forbidden", field,
                    "suspicious address forms: %s" % ", ".join(matches))

        if canonical_gender in ("f", "m"):
            combined = "\n".join(_string(card.get(field))
                                  for field in GENDER_CONTEXT_FIELDS)
            if MASCULINE_RE.search(combined) and FEMININE_RE.search(combined):
                add(key, code, "mixed_gender", ",".join(GENDER_CONTEXT_FIELDS),
                    "both masculine and feminine markers in context fields")

        if not any(item in canonical for item in codes) and key not in glossary_characters:
            add(key, code, "unknown_code", "code",
                "no canonical entry and no glossary.characters key")
        if card.get("manual") is not True:
            add(key, code, "manual_false", "manual", "manual is not true")

    # Report duplicate names once per participating card, excluding narrator,
    # empty and generic cards. The detail lists all other keys.
    names = {}
    for original_key in sorted(characters, key=str):
        key = str(original_key)
        raw_card = characters[original_key]
        card = raw_card if isinstance(raw_card, dict) else {}
        codes = _character_codes(key)
        code = codes[0] if codes else key
        entry = _canonical_entry(canonical, code)
        kind = _string(entry.get("kind")).strip().casefold()
        normalized = _normalized_uk(card.get("uk"))
        if not normalized or kind in ("narrator", "generic") \
                or code.casefold() in ("", "narrator"):
            continue
        names.setdefault(normalized, []).append(
            (key, code, _string(card.get("uk")).strip()))
    for normalized, items in sorted(names.items()):
        if len({item[0] for item in items}) < 2:
            continue
        for key, code, _uk in items:
            others = [item[0] for item in items if item[0] != key]
            add(key, code, "duplicate_uk", "uk",
                "normalized uk=%s; other keys=%s" % (normalized, ", ".join(others)))

    return {"rows": rows, "counts": counts}


def write_audit_tsv(path, rows):
    """Write the stable five-column audit report atomically as UTF-8."""
    lines = ["key\tcode\tissue\tfield\tdetail"]
    for row in rows:
        lines.append("\t".join(
            _string(row.get(column, "")).replace("\t", " ").replace("\r", " ").replace("\n", " ")
            for column in ("key", "code", "issue", "field", "detail")))
    write_atomic(Path(path), "\n".join(lines) + "\n")


def cmd_lore_audit(cfg, args):
    lore = load_lore(cfg) or {}
    result = audit_lore(cfg, lore=lore)
    characters = lore.get("characters", {}) if isinstance(lore, dict) else {}
    if not isinstance(characters, dict):
        characters = {}
    errors = sum(count for issue, count in result["counts"].items() if issue in ERROR_ISSUES)
    infos = sum(count for issue, count in result["counts"].items() if issue not in ERROR_ISSUES)
    output = Path(getattr(args, "out", None) or (Path(cfg.get("build_dir") or "build") / "lore_audit.tsv"))
    write_audit_tsv(output, result["rows"])
    print("lore-audit: карток %d, errors %d, infos %d → %s"
          % (len(characters), errors, infos, output))
    for issue, count in sorted(result["counts"].items(), key=lambda item: (-item[1], item[0]))[:5]:
        print("  %s: %d" % (issue, count))
    if getattr(args, "strict", False) and errors:
        raise SystemExit(1)
    return result