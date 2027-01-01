"""Deterministic speaker-name consistency checks (GPU-free, read-only).

Compare display names of speakers defined as Character(_("...")) against
how those names are actually written inside the translated text, and against
the canonical Ukrainian names from the glossary/lore.  No LLM, no Ren'Py.
"""
import json
import re
from pathlib import Path

import pipeline as P
from renpy_tl import canonical as cn

# Trailing parenthetical suffix: "Elder Paris (narrating)", "Ікла (пошепки)".
PAREN_SUFFIX_RE = re.compile(r"\s*\([^()]*\)\s*$")
# Cyrillic word tokens; apostrophes and hyphens belong to the word.
UK_WORD_RE = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ'’\-]+")
# Ukrainian case-ending letters: dropping the last one yields a name stem.
UK_CASE_ENDINGS = frozenset("аяіїиуюеєойь")
LATIN_LETTERS_RE = re.compile(r"[A-Za-z]")
# Flexible leading article for names like "The Brute".
ARTICLE_PATTERNS = {"The": r"[Tt]he", "A": r"[Aa]", "An": r"[Aa][Nn]"}


def _normalize(name):
    """Strip a trailing parenthetical suffix and surrounding whitespace."""
    return PAREN_SUFFIX_RE.sub("", str(name or "")).strip()


def _load_glossary(cfg):
    try:
        value = json.loads(P.read_text(cfg["glossary"]))
        return value if isinstance(value, dict) else {}
    except (KeyError, OSError, TypeError, ValueError):
        return {}


def _named_entries(cfg):
    """Canonical named/literal entries with usable English display names."""
    glossary = _load_glossary(cfg)
    game_dir = cn._game_dir(cfg)
    if game_dir is None or not Path(game_dir).is_dir():
        return glossary, {}
    canon = cn.scan_canonical(game_dir, glossary)
    entries = {}
    for code, entry in canon.items():
        if entry.get("kind") != "named" or entry.get("literal") is not True:
            continue
        name = _normalize(entry.get("name"))
        if not name or "[" in name or "{" in name:
            continue
        if not LATIN_LETTERS_RE.search(name) or len(name) < 3:
            continue
        entries[code] = entry
    return glossary, entries


def display_name_pairs(cfg):
    """Return {en_display_name: {uk_translation, ...}} for named speakers.

    The Ukrainian side comes from translated ``strings:`` blocks of all tl
    files (first occurrence wins).  Names without a translation, without
    letters, shorter than 3 characters or generic labels are skipped.
    """
    _glossary, entries = _named_entries(cfg)
    if not entries:
        return {}
    strings_map = {}
    try:
        for path, _rel in P.tl_files(cfg):
            for item in P.parse(P.read_text(path), P.get_tl_language(cfg))[1]:
                if (item.key.startswith("strings:")
                        and item.source not in strings_map):
                    strings_map[item.source] = item.current
    except (KeyError, OSError, ValueError, SystemExit):
        return {}
    pairs = {}
    for entry in entries.values():
        name = _normalize(entry.get("name"))
        uk = _normalize(strings_map.get(name, ""))
        if uk:
            pairs.setdefault(name, set()).add(uk)
    return pairs


def _name_pattern(name):
    """Regex body for one display name (article case-flexible)."""
    tokens = name.split()
    if not tokens:
        return None
    parts = []
    if len(tokens) > 1 and tokens[0] in ARTICLE_PATTERNS:
        parts.append(ARTICLE_PATTERNS[tokens[0]])
        tokens = tokens[1:]
    parts.extend(re.escape(token) for token in tokens)
    return r"\s+".join(parts)


def _compile_pairs(pairs):
    """One combined, longest-first regex over all display names."""
    names = sorted(pairs, key=lambda name: (-len(name), name))
    patterns = []
    for name in names:
        body = _name_pattern(name)
        if body:
            patterns.append("(?P<n%d>%s)" % (len(patterns), body))
    if not patterns:
        return None, {}
    regex = re.compile(r"(?<![\w'’])(?:%s)(?![\w'’])" % "|".join(patterns))
    group_to_name = {"n%d" % index: name
                     for index, name in enumerate(names)}
    return regex, group_to_name


def _token_match(expected, actual):
    """Match one expected name token against one word of the translation."""
    expected = expected.replace("’", "'").casefold()
    actual = actual.replace("’", "'").casefold()
    if expected == actual:
        return True
    if actual.startswith(expected + "-"):
        return True  # Compound names like "Флай-Фа'оп-…".
    # Expected stem extended by a Ukrainian case ending («аня» -> «аню»,
    # «анею», «ані», «ікла» -> «іклами», «іклів»).  A soft sign in the
    # extension marks a different stem («анья» != «аня»).
    stem = expected[:-1] if (expected[-1] in UK_CASE_ENDINGS
                             and len(expected) > 2) else expected
    extension = actual[len(stem):]
    if (actual.startswith(stem) and 0 < len(extension) <= 4
            and "ь" not in extension):
        return True
    # Actual word truncated by a case ending («виродок» -> «виродка»).
    actual_stem = actual[:-1] if (actual[-1] in UK_CASE_ENDINGS
                                  and len(actual) > 2) else actual
    if (actual_stem != actual and expected.startswith(actual_stem)
            and 0 < len(actual) - len(actual_stem) <= 4):
        return True
    # Consonant alternation in the ending («виродок» -> «виродка»): a long
    # common prefix with short tails on both sides counts as the same name.
    common = 0
    limit = min(len(expected), len(actual))
    while common < limit and expected[common] == actual[common]:
        common += 1
    if common >= 4 and (len(expected) - common <= 3
                        and len(actual) - common <= 3):
        return True
    return False


def _phrase_matches(words, expected_tokens):
    """All tokens of the expected phrase must match consecutively."""
    count = len(expected_tokens)
    for start in range(len(words) - count + 1):
        if all(_token_match(expected_tokens[index], words[start + index])
               for index in range(count)):
            return True
    return False


def _text_conflicts(rows, pairs):
    """Rows whose EN mentions a display name absent in the Ukrainian text."""
    if not pairs:
        return []
    regex, group_to_name = _compile_pairs(pairs)
    from qa import qa_scan as _qa_scan
    results = []
    for row in rows:
        source = row.get("en") or ""
        uk = row.get("uk") or ""
        if not source or not uk:
            continue
        words = UK_WORD_RE.findall(_qa_scan.strip_tokens(uk))
        seen = set()
        for match in regex.finditer(source):
            name = group_to_name.get(match.lastgroup)
            if not name or name in seen:
                continue
            variants = pairs.get(name) or set()
            matched = False
            for variant in variants:
                expected_tokens = UK_WORD_RE.findall(variant)
                if expected_tokens and _phrase_matches(words, expected_tokens):
                    matched = True
                    break
            if matched:
                continue
            seen.add(name)
            results.append((row, "ім'я мовця: «%s» → очікується «%s»"
                            % (name, " / ".join(sorted(variants)))))
    return results


def _display_conflicts(rows, cfg):
    """Canonical name_uk disagreeing with the translated display name."""
    _glossary, entries = _named_entries(cfg)
    if not entries:
        return []
    strings_rows = {}
    for row in rows:
        if str(row.get("key", "")).startswith("strings:"):
            strings_rows.setdefault(row.get("en", ""), []).append(row)
    if not strings_rows:
        return []
    results = []
    seen = set()
    for entry in entries.values():
        name = _normalize(entry.get("name"))
        canonical_uk = _normalize(entry.get("name_uk"))
        if not canonical_uk:
            continue
        candidates = [row for en, group in strings_rows.items()
                      if en == name
                      or (en.startswith(name + " (") and en.endswith(")"))
                      for row in group]
        for row in candidates:
            game_uk = _normalize(row.get("uk"))
            if not game_uk or game_uk == canonical_uk:
                continue
            marker = (row.get("key"), name, canonical_uk)
            if marker in seen:
                continue
            seen.add(marker)
            results.append((row, "розбіжність назви мовця «%s»: у грі «%s», "
                                 "у canonical/lore «%s»"
                             % (name, game_uk, canonical_uk)))
    return results


def name_conflicts(rows, cfg):
    """Return [(row, detail)] for speaker-name inconsistencies.

    ``rows`` are filled rows of qa_scan.scan (same dicts); ``cfg`` is the
    loaded profile config.  Read-only, GPU-free, no LLM.
    """
    results = _text_conflicts(rows, display_name_pairs(cfg))
    results.extend(_display_conflicts(rows, cfg))
    return results