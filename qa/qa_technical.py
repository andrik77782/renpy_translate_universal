"""Read-only technical QA-01/QA-02/QA-03/QA-04/QA-05: Ren'Py syntax and text checks.

The file adapter deliberately delegates Ren'Py block parsing to pipeline.parse.
Only the requested JSON report is written by the CLI; scanning itself does not
modify translations, caches, configuration, or the glossary.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys
import unicodedata

import pipeline as P


CODE = "QA-01"
SEVERITY = "ERROR"
# These are pipeline.protect() placeholders, not raw Ren'Py interpolations.
_SERVICE_MARKER = re.compile(r"\[\[(?:VAR|TAG)_\d+\]\]")
_TAG = re.compile(r"\{[^{}]*\}")


def _read_interpolation(text, start):
    """Read one balanced [expression], returning (token, end, error)."""
    depth = 1
    i = start + 1
    while i < len(text):
        char = text[i]
        if char == "\\":
            # An escaped bracket does not change the nesting depth.  Two
            # backslashes are consumed as one escape, so \\[name] is still
            # a real interpolation.
            i += 2 if i + 1 < len(text) else 1
            continue
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return text[start:i + 1], i + 1, None
        i += 1
    return None, len(text), "незакрита інтерполяція: " + text[start:]


def interpolation_scan(text):
    """Return (raw interpolation tokens, syntax diagnostics).

    This is a small lexical scanner for the same Ren'Py constructs already
    handled by pipeline.TOKEN/protect: escaped characters, literal [[, text
    tags, and pipeline's [[VAR_n]]/[[TAG_n]] service markers.  Unlike a simple
    regular expression it also supports arbitrarily nested square brackets.
    """
    text = text or ""
    tokens, errors = [], []
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\":
            i += 2 if i + 1 < len(text) else 1
            continue
        if text.startswith("{{", i):
            i += 2
            continue
        if char == "{":
            match = _TAG.match(text, i)
            if match:
                i = match.end()
                continue
        if char == "[":
            marker = _SERVICE_MARKER.match(text, i)
            if marker:
                i = marker.end()
                continue
            if i + 1 < len(text) and text[i + 1] == "[":
                # Ren'Py's literal opening bracket.  In particular, [[ is
                # never reported as an interpolation by itself.
                i += 2
                continue
            token, end, error = _read_interpolation(text, i)
            if error:
                errors.append(error)
            else:
                tokens.append(token)
            i = end
            continue
        i += 1
    return tokens, errors


def interpolation_tokens(text):
    """Return raw interpolation expressions in their source order."""
    return interpolation_scan(text)[0]


def interpolation_multiset(text):
    """Return the normalized multiset used for EN/UK comparison."""
    return Counter(P.normalize_token(token) for token in interpolation_tokens(text))


def _format_difference(difference, source_counts, current_counts):
    entries = []
    for token in sorted(difference):
        entries.append("%s (EN=%d, UK=%d)" %
                       (token, source_counts[token], current_counts[token]))
    return ", ".join(entries)


TAG_CODE = "QA-02"
# These tags have a real opening/closing pair in Ren'Py.  Other tags are
# still compared as signatures, but deliberately do not participate in the
# nesting stack (ukg, conditionals and unknown/custom tags).
_PAIRED_TAGS = frozenset({
    "a", "alpha", "b", "cps", "color", "font", "i", "k", "outlinecolor",
    "plain", "rt", "rb", "s", "size", "u",
})
_SINGLE_TAGS = frozenset({"w", "p", "nw"})


def _read_tag(text, start):
    """Read one text tag, honoring backslash escapes inside it."""
    i = start + 1
    while i < len(text):
        char = text[i]
        if char == "\\":
            i += 2 if i + 1 < len(text) else 1
            continue
        if char == "}":
            return text[start:i + 1], i + 1, None
        i += 1
    return None, len(text), "незакритий текстовий тег: " + text[start:]


def _parse_tag(raw):
    """Return ((name, parameter, kind), raw) for a lexical tag."""
    inner = raw[1:-1]
    closing = inner.startswith("/")
    if closing:
        inner = inner[1:]
    name, separator, parameter = inner.partition("=")
    name = name.strip()
    parameter = parameter.strip() if separator else None
    if closing:
        kind = "close"
    elif not closing and parameter is None and name in _SINGLE_TAGS:
        kind = "single"
    else:
        kind = "open"
    return (name, parameter, kind), raw


def tag_scan(text):
    """Return (tag records, lexical errors) without using pipeline.restore.

    A record is (signature, raw), where signature is (name, parameter, kind).
    Interpolations are skipped as a whole, so braces in [expression{...}] are
    not text tags.  Service markers, escaped braces and Ren'Py's doubled
    literal braces are skipped as well.
    """
    text = text or ""
    tags, errors = [], []
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\":
            i += 2 if i + 1 < len(text) else 1
            continue
        if text.startswith("{{", i) or text.startswith("}}", i):
            i += 2
            continue
        if char == "[":
            marker = _SERVICE_MARKER.match(text, i)
            if marker:
                i = marker.end()
                continue
            if i + 1 < len(text) and text[i + 1] == "[":
                i += 2
                continue
            _token, end, _error = _read_interpolation(text, i)
            i = end
            continue
        if char == "{":
            raw, end, error = _read_tag(text, i)
            if error:
                errors.append(error)
            elif raw:
                parsed = _parse_tag(raw)
                if parsed[0][0] != "ukg":
                    tags.append(parsed)
            i = end
            continue
        i += 1
    return tags, errors


def tag_signatures(text):
    """Return full tag signatures in source order (useful to callers/tests)."""
    return [signature for signature, _raw in tag_scan(text)[0]]


def _tag_nesting_errors(tags):
    """Check paired-tag closing parity and stack nesting for one text."""
    stack, errors = [], []
    for (name, _parameter, kind), raw in tags:
        if name not in _PAIRED_TAGS or kind not in ("open", "close"):
            continue
        if kind == "open":
            stack.append((name, raw))
            continue
        if not stack:
            errors.append("зайвий закритий тег: " + raw)
        elif stack[-1][0] != name:
            errors.append("перетин/некоректна вкладеність: %s (очікувалося %s)" %
                          (raw, stack[-1][1]))
        else:
            stack.pop()
    for _name, raw in stack:
        errors.append("незакритий тег: " + raw)
    return errors


def _format_tag_signature(signature):
    name, parameter, kind = signature
    body = name + ("=" + parameter if parameter is not None else "")
    if kind == "close":
        return "{/" + body + "}"
    return "{" + body + "}"


def _format_tag_difference(difference, source_counts, current_counts):
    entries = []
    for signature in sorted(
            difference,
            key=lambda item: (item[0], item[2], "" if item[1] is None else item[1])):
        entries.append("%s (EN=%d, UK=%d)" % (
            _format_tag_signature(signature), source_counts[signature],
            current_counts[signature]))
    return ", ".join(entries)


def check_tags_pair(source, translation):
    """Return zero or one structured QA-02 issue for an EN/UK pair.

    Multiset comparison and syntax/nesting checks are intentionally independent:
    a bad original does not hide a bad translation (or vice versa).
    """
    source_tags, source_lexical_errors = tag_scan(source)
    current_tags, current_lexical_errors = tag_scan(translation)
    source_counts = Counter(signature for signature, _raw in source_tags)
    current_counts = Counter(signature for signature, _raw in current_tags)
    missing = source_counts - current_counts
    added = current_counts - source_counts
    source_errors = source_lexical_errors + _tag_nesting_errors(source_tags)
    current_errors = current_lexical_errors + _tag_nesting_errors(current_tags)
    if not missing and not added and not source_errors and not current_errors:
        return []
    details = []
    if source_errors:
        details.append("EN (оригінал): " + "; ".join(source_errors))
    if current_errors:
        details.append("UK: " + "; ".join(current_errors))
    if missing:
        details.append("EN → UK, втрачено або змінено: " +
                       _format_tag_difference(missing, source_counts, current_counts))
    if added:
        details.append("EN → UK, додатково або змінено: " +
                       _format_tag_difference(added, source_counts, current_counts))
    message = "Текстові теги Ren'Py не збігаються"
    if not missing and not added:
        message = "Некоректні текстові теги Ren'Py"
    message += ": " + "; ".join(details)
    return [{
        "code": TAG_CODE,
        "severity": "ERROR",
        "source": source,
        "translation": translation,
        "message": message,
    }]


def check_pair(source, translation):
    """Return zero or one structured QA-01 issue for an EN/UK pair."""
    source_tokens, source_errors = interpolation_scan(source)
    current_tokens, current_errors = interpolation_scan(translation)
    source_counts = Counter(P.normalize_token(token) for token in source_tokens)
    current_counts = Counter(P.normalize_token(token) for token in current_tokens)
    missing = source_counts - current_counts
    added = current_counts - source_counts
    if not missing and not added and not source_errors and not current_errors:
        return []
    details = []
    if missing:
        details.append("втрачено, перейменовано або дубльовано: " +
                       _format_difference(missing, source_counts, current_counts))
    if added:
        details.append("додатково або перейменовано: " +
                       _format_difference(added, source_counts, current_counts))
    if source_errors:
        details.append("EN: " + "; ".join(source_errors))
    if current_errors:
        details.append("UK: " + "; ".join(current_errors))
    message = "Мультимножини інтерполяцій не збігаються"
    if not missing and not added:
        message = "Некоректний синтаксис інтерполяцій"
    message += ": " + "; ".join(details)
    return [{
        "code": CODE,
        "severity": SEVERITY,
        "source": source,
        "translation": translation,
        "message": message,
    }]


# A descriptive alias for callers that prefer the QA name.
qa01 = check_pair


IDENTICAL_CODE = "QA-03"
IDENTICAL_SEVERITY = "WARNING"
_MIN_IDENTICAL_WORDS = 3
_MIN_IDENTICAL_LETTERS = 15
_APOSTROPHE_TRANSLATION = str.maketrans({
    "’": "'", "‘": "'", "ʼ": "'", "′": "'", "´": "'",
})
_WORD_TOKEN_RE = re.compile(r"[^\W_]+(?:'[^\W_]+)*", re.UNICODE)

# These are deliberately exact phrases.  A name at the beginning of a normal
# sentence must not suppress a useful identical-text warning.
_NAME_BRAND_PHRASES = frozenset({
    ("our", "life", "now", "forever"),
    ("our", "life", "now", "and", "forever"),
    ("deja", "vu", "sans"),
    ("acorn", "road"),
    ("montserrat",),
    ("opendyslexic",),
    ("ren", "py"),
    ("steam",),
})
_TECHNICAL_UI_PHRASES = frozenset({
    ("enter",), ("escape",), ("ctrl",), ("tab",),
    ("page", "up"), ("page", "down"), ("start", "guide"),
    ("deja", "vu", "sans"), ("opendyslexic",),
    ("text", "and", "language"),
    ("audio", "video", "settings"),
    ("main", "menu", "options"),
    ("return", "to", "main", "menu"),
})
_SHORT_EXCLAMATIONS = frozenset({
    ("ok",), ("yes",), ("no",), ("yeah",), ("yep",), ("nope",),
    ("wow",), ("hmm",), ("hey",), ("hello",), ("hi",), ("bye",),
    ("thanks",), ("thank", "you"), ("sorry",), ("great",),
    ("awesome",), ("amazing",), ("fantastic",), ("excellent",),
    ("wonderful",), ("oh", "my", "god"), ("oh", "my", "gosh"),
    ("oh", "no"), ("oh", "yeah"), ("oh", "wow"), ("no", "way"),
    ("of", "course"), ("come", "on"), ("shut", "up"),
    ("look", "out"), ("watch", "out"), ("well", "well", "well"),
    ("this", "is", "wonderful"),
})
_FILE_PATH_RE = re.compile(
    r"^(?:[A-Za-z]:)?[\w./\\-]+\.(?:png|jpe?g|webp|webm|ogg|opus|mp3|wav|ttf|otf|rpy)$",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"^(?:https?://|www\.)\S+$", re.IGNORECASE)


def _read_mask_tag(text, start):
    """Read a possibly nested text tag for the visible-text lexer."""
    depth = 1
    i = start + 1
    while i < len(text):
        char = text[i]
        if char == "\\":
            i += 2 if i + 1 < len(text) else 1
            continue
        if char == "[":
            _token, end, error = _read_interpolation(text, i)
            if error:
                return None, len(text), error
            i = end
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1], i + 1, None
        i += 1
    return None, len(text), "незакритий текстовий тег: " + text[start:]


def _mask_renpy_tokens(text):
    """Return visible text with Ren'Py constructs replaced by whitespace.

    The scanner is intentionally independent from pipeline.protect(): it
    handles nested square brackets, nested braces, service markers and escapes
    without turning adjacent visible words into one token.
    """
    text = text or ""
    output = []
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\":
            if i + 1 < len(text):
                escaped = text[i + 1]
                # Escaped quotes remain visible punctuation/apostrophes;
                # other escape sequences are whitespace, never word glue.
                output.append(escaped if escaped in ("'", '"') else " ")
                i += 2
            else:
                i += 1
            continue
        if text.startswith("{{", i) or text.startswith("}}", i):
            output.append(" ")
            i += 2
            continue
        if char == "{":
            _raw, end, error = _read_mask_tag(text, i)
            if not error:
                output.append(" ")
                i = end
                continue
            # Keep malformed input visible; QA-02 reports the lexical error.
        if char == "[":
            marker = _SERVICE_MARKER.match(text, i)
            if marker:
                output.append(" ")
                i = marker.end()
                continue
            if i + 1 < len(text) and text[i + 1] == "[":
                output.append(" ")
                i += 2
                continue
            _token, end, error = _read_interpolation(text, i)
            output.append(" ")
            i = end
            continue
        output.append(char)
        i += 1
    return "".join(output)


def _normalize_identical(text):
    masked = _mask_renpy_tokens(text)
    normalized = unicodedata.normalize("NFKC", masked).casefold()
    normalized = normalized.translate(_APOSTROPHE_TRANSLATION)
    chars = []
    for char in normalized:
        if char.isalnum() or char == "'" or char.isspace():
            chars.append(char)
        else:
            chars.append(" ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def _identical_parts(text):
    normalized = _normalize_identical(text)
    tokens = tuple(_WORD_TOKEN_RE.findall(normalized))
    letters = sum(char.isalpha() for char in normalized)
    return normalized, tokens, letters


def _is_technical_or_ui(source, tokens):
    if not tokens or tuple(tokens) in _TECHNICAL_UI_PHRASES:
        return True
    stripped = (source or "").strip()
    return bool(_FILE_PATH_RE.fullmatch(stripped) or _URL_RE.fullmatch(stripped))


def check_identical_pair(source, translation):
    """Return one conservative QA-03 warning for equivalent visible text."""
    if not source or not translation or not P.translatable(source):
        return []
    source_normalized, source_tokens, source_letters = _identical_parts(source)
    current_normalized, _current_tokens, _current_letters = _identical_parts(translation)
    if source_normalized != current_normalized:
        return []
    if len(source_tokens) < _MIN_IDENTICAL_WORDS or source_letters < _MIN_IDENTICAL_LETTERS:
        return []
    if _is_technical_or_ui(source, source_tokens):
        return []
    if source_tokens in _NAME_BRAND_PHRASES or source_tokens in _SHORT_EXCLAMATIONS:
        return []
    return [{
        "code": IDENTICAL_CODE,
        "severity": IDENTICAL_SEVERITY,
        "source": source,
        "translation": translation,
        "message": "Видимий текст EN і UK збігається після нормалізації; ймовірно неперекладено",
    }]


LENGTH_CODE = "QA-04"
LENGTH_SEVERITY = "WARNING"
_LENGTH_MIN_WORDS = 3
_LENGTH_MIN_LETTERS = 15
_LENGTH_RATIO_MIN = 0.5
_LENGTH_RATIO_MAX = 2.0


def _length_parts(text):
    """Return normalized visible text, tokens, letters and non-space length."""
    normalized, tokens, letters = _identical_parts(text)
    visible_length = sum(not char.isspace() for char in normalized)
    return normalized, tokens, letters, visible_length


def check_length_pair(source, translation):
    """Return at most one heuristic QA-04 warning for abnormal EN/UK length."""
    if not source or not translation or not P.translatable(source):
        return []
    source_normalized, source_tokens, source_letters, source_length = _length_parts(source)
    current_normalized, current_tokens, current_letters, current_length = _length_parts(translation)
    if not source_normalized or not current_normalized or not source_length or not current_length:
        return []
    if (len(source_tokens) < _LENGTH_MIN_WORDS or
            len(current_tokens) < _LENGTH_MIN_WORDS or
            source_letters < _LENGTH_MIN_LETTERS or
            current_letters < _LENGTH_MIN_LETTERS):
        return []
    if (_is_technical_or_ui(source, source_tokens) or
            _is_technical_or_ui(translation, current_tokens)):
        return []
    if (source_tokens in _NAME_BRAND_PHRASES or
            source_tokens in _SHORT_EXCLAMATIONS or
            current_tokens in _NAME_BRAND_PHRASES or
            current_tokens in _SHORT_EXCLAMATIONS):
        return []
    # Equal lengths (including identical visible text) are outside the range.
    ratio = current_length / source_length
    if _LENGTH_RATIO_MIN <= ratio <= _LENGTH_RATIO_MAX:
        return []
    return [{
        "code": LENGTH_CODE,
        "severity": LENGTH_SEVERITY,
        "source": source,
        "translation": translation,
        "message": ("Аномальна довжина видимого тексту: ratio UK/EN=%.3f "
                    "(EN=%d, UK=%d); евристичні пороги: ratio <0.5 або >2.0" %
                    (ratio, source_length, current_length)),
    }]


GLOSSARY_CODE = "QA-05"
GLOSSARY_SEVERITY = "WARNING"

# A glossary rule is deterministic only when both sides are single strings.
# In particular, characters and prose rules are deliberately not considered.
_GLOSSARY_ALTERNATIVE_RE = re.compile(
    r"(?:\||/|;|,)|\s+(?:or|або)\s+", re.IGNORECASE)

# Ukrainian case endings used only as a conservative, dependency-free
# inflection heuristic.  A form is accepted when its stem (after removing a
# recognized ending) equals the stem of the glossary form.  The actual word
# must have a recognized ending; a bare, possibly wrong root is not enough.
_UK_CASE_ENDINGS = tuple(sorted({
    "ами", "ями", "ими", "ому", "ему", "ого", "ої", "ою", "ею", "ії",
    "еві", "ові", "ий", "ій",
    "их", "їх", "ам", "ям", "ах", "ях", "ів", "ев", "им", "їм",
    "ом", "ем", "у", "ю", "а", "я", "и", "і", "е", "є", "о",
}, key=len, reverse=True))

# Glossary values are written for the LLM prompt and often carry an
# explanation in parentheses ("Господар (кличний: Господарю)").  Such notes
# are not part of the expected translation, so they are dropped before the
# rule is validated and tokenized.
_GLOSSARY_NOTE_RE = re.compile(r"\s*\([^()]*\)")


def _glossary_tokens(text):
    """Return normalized visible words; Ren'Py tokens become separators."""
    normalized = _normalize_identical(text)
    return tuple(_WORD_TOKEN_RE.findall(normalized))


def _contains_word_sequence(tokens, phrase):
    """Match a complete token sequence, never a substring of a word."""
    size = len(phrase)
    if not size or size > len(tokens):
        return False
    return any(tokens[start:start + size] == phrase
               for start in range(len(tokens) - size + 1))


def _strip_glossary_note(text):
    """Drop parenthetical prompt notes from a glossary rule string."""
    if not isinstance(text, str):
        return text
    previous = None
    current = text
    while previous != current:
        previous = current
        current = _GLOSSARY_NOTE_RE.sub("", current)
    return current.strip()


def _uk_stem(word):
    """Return (stem, had_recognized_ending) without external morphology."""
    for ending in _UK_CASE_ENDINGS:
        if len(word) > len(ending) and word.endswith(ending):
            stem = word[:-len(ending)]
            if len(stem) >= 3:
                return stem.rstrip("ь"), True
    return word.rstrip("ь"), False


def _glossary_uk_word_match(actual, expected):
    if actual == expected:
        return True
    actual_stem, actual_changed = _uk_stem(actual)
    expected_stem, _expected_changed = _uk_stem(expected)
    return actual_changed and actual_stem == expected_stem


def _glossary_uk_phrase_match(actual, expected):
    """Find a complete phrase, conservatively allowing case endings."""
    size = len(expected)
    if not size or size > len(actual):
        return False
    for start in range(len(actual) - size + 1):
        if all(_glossary_uk_word_match(got, wanted)
               for got, wanted in zip(actual[start:start + size], expected)):
            return True
    return False


def _glossary_rule_is_valid(source, target):
    if not isinstance(source, str) or not isinstance(target, str):
        return False
    source, target = source.strip(), target.strip()
    if not source or not target:
        return False
    # Pipes, slashes, semicolons, commas and explicit or/або are treated as
    # alternatives rather than guessed as one mandatory translation.
    return not _GLOSSARY_ALTERNATIVE_RE.search(source + " " + target)


def _prepare_glossary(glossary):
    """Return (valid rules, number of skipped term entries).

    Only glossary['terms'] is used.  Invalid, empty, non-string and
    alternative entries count as skipped once, independently of the scan.
    """
    if not isinstance(glossary, dict) or not isinstance(glossary.get("terms"), dict):
        return [], 0
    rules, skipped = [], 0
    for source, target in glossary["terms"].items():
        source = _strip_glossary_note(source)
        target = _strip_glossary_note(target)
        if not _glossary_rule_is_valid(source, target):
            skipped += 1
            continue
        source_tokens = _glossary_tokens(source)
        target_tokens = _glossary_tokens(target)
        if not source_tokens or not target_tokens:
            skipped += 1
            continue
        rules.append({
            "source": source.strip(),
            "translation": target.strip(),
            "source_tokens": source_tokens,
            "translation_tokens": target_tokens,
        })
    return rules, skipped


def _load_glossary(cfg):
    """Load the JSON file named by cfg['glossary'] (or accept a dict in tests)."""
    configured = cfg.get("glossary") if isinstance(cfg, dict) else None
    if isinstance(configured, dict):
        return configured
    if not configured:
        return {}
    path = Path(configured)
    if not path.is_absolute():
        path = P.ROOT / path
    try:
        value = json.loads(P.read_text(path))
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _check_glossary_with_rules(source, translation, rules):
    """Return (issues, indices of valid rules found in this source)."""
    if (not isinstance(source, str) or not isinstance(translation, str) or
            not source or not translation or not P.translatable(source)):
        return [], set()
    source_tokens = _glossary_tokens(source)
    current_tokens = _glossary_tokens(translation)
    if (not source_tokens or not current_tokens or
            _is_technical_or_ui(source, source_tokens) or
            _is_technical_or_ui(translation, current_tokens)):
        return [], set()
    defects, checked = [], set()
    for index, rule in enumerate(rules):
        if not _contains_word_sequence(source_tokens, rule["source_tokens"]):
            continue
        checked.add(index)
        if not _glossary_uk_phrase_match(current_tokens, rule["translation_tokens"]):
            defects.append("%s → %s" % (rule["source"], rule["translation"]))
    if not defects:
        return [], checked
    return [{
        "code": GLOSSARY_CODE,
        "severity": GLOSSARY_SEVERITY,
        "source": source,
        "translation": translation,
        "message": ("Глосарій: відсутній або замінено термін(и): " +
                    "; ".join(defects) +
                    "; допускаються консервативні українські відмінкові форми"),
    }], checked


def check_glossary_pair(source, translation, glossary):
    """Return at most one structured QA-05 warning for an EN/UK pair.

    The optional inflection heuristic accepts only words with a recognized
    Ukrainian case ending and an identical stem.  Rules whose English term is
    absent from source are not evaluated and cannot produce an issue.
    """
    rules, _skipped = _prepare_glossary(glossary)
    return _check_glossary_with_rules(source, translation, rules)[0]


def make_summary(rows, issues, qa03_checked=0, qa04_checked=0,
                 qa05_checked=0, qa05_terms_checked=0, qa05_terms_skipped=0):
    return {
        "files": len({row["file"] for row in rows}),
        "checked_pairs": len(rows),
        "issues_total": len(issues),
        "errors": sum(issue["severity"] == "ERROR" for issue in issues),
        "qa01_issues": sum(issue.get("code") == "QA-01" for issue in issues),
        "qa02_issues": sum(issue.get("code") == TAG_CODE for issue in issues),
        "qa03_issues": sum(issue.get("code") == IDENTICAL_CODE for issue in issues),
        "qa04_issues": sum(issue.get("code") == LENGTH_CODE for issue in issues),
        "qa05_issues": sum(issue.get("code") == GLOSSARY_CODE for issue in issues),
        "warnings": sum(issue["severity"] == "WARNING" for issue in issues),
        "qa03_checked": qa03_checked,
        "qa04_checked": qa04_checked,
        "qa05_checked": qa05_checked,
        # Unique-rule counters for the whole scan: checked rules occur in at
        # least one eligible source; skipped also includes invalid entries.
        "qa05_terms_checked": qa05_terms_checked,
        "qa05_terms_skipped": qa05_terms_skipped,
    }


def scan(cfg, only=None):
    """Read configured TL files and return (rows, technical issues, summary).

    QA-01 through QA-05 are independent for ordinary filled pairs. Empty and
    raw identical fallback rows remain outside ``rows`` (as in QA-01), but
    their original text is still checked for tag defects and a non-empty raw
    identical fallback is also checked by QA-03. QA-05 never runs for those
    fallback rows. Item.line is zero-based in pipeline.py; the adapter adds
    one for physical 1-based line numbers.

    qa05_checked counts ordinary filled pairs passed to QA-05. The two term
    counters are unique-rule counters for the whole scan: qa05_terms_checked
    counts valid rules found in at least one eligible source, while
    qa05_terms_skipped counts invalid/alternative entries plus valid rules
    never found in an eligible source. Non-term glossary fields are ignored.
    """
    rows, issues = [], []
    qa03_checked = 0
    qa04_checked = 0
    qa05_checked = 0
    qa05_terms_checked = set()
    glossary_rules, glossary_skipped = _prepare_glossary(_load_glossary(cfg))
    manual = (P.load_manual(P.manual_cache_path(cfg)) if cfg.get("cache") else {})
    for path, rel in P.tl_files(cfg, only):
        items = P.parse(P.read_text(path), P.get_tl_language(cfg))[1]
        for item in items:
            fallback = item.current in ("", item.source)
            if fallback:
                pair_issues = check_tags_pair(item.source, item.source)
                if item.current:
                    # A manual override is an explicit approval of an identical
                    # fallback. Other identical fallbacks remain cache-origin
                    # warnings and are still outside the rows collection.
                    if manual.get(item.key) != item.current:
                        qa03_checked += 1
                        identical_issues = check_identical_pair(item.source, item.current)
                        for issue in identical_issues:
                            issue["origin"] = "cache"
                        pair_issues += identical_issues
            else:
                row = {
                    "key": item.key,
                    "file": rel,
                    "line": item.line + 1,
                    "speaker": item.speaker,
                    "source": item.source,
                    "translation": item.current,
                }
                rows.append(row)
                pair_issues = (check_pair(item.source, item.current) +
                               check_tags_pair(item.source, item.current))
                qa03_checked += 1
                qa04_checked += 1
                qa05_checked += 1
                identical_issues = check_identical_pair(item.source, item.current)
                length_issues = check_length_pair(item.source, item.current)
                glossary_issues, checked_rules = _check_glossary_with_rules(
                    item.source, item.current, glossary_rules)
                qa05_terms_checked.update(checked_rules)
                origin = "manual" if manual.get(item.key) == item.current else "cache"
                warning_issues = identical_issues + length_issues + glossary_issues
                for issue in warning_issues:
                    issue["origin"] = origin
                pair_issues += warning_issues
            for issue in pair_issues:
                issue.update({
                    "file": rel,
                    "line": item.line + 1,
                    "key": item.key,
                    "speaker": item.speaker,
                })
                issues.append(issue)
    issues.sort(key=lambda issue: (issue["file"], issue["line"], issue["key"],
                                   issue.get("code", ""), issue["message"]))
    terms_skipped = glossary_skipped + len(glossary_rules) - len(qa05_terms_checked)
    return rows, issues, make_summary(
        rows, issues, qa03_checked, qa04_checked, qa05_checked,
        len(qa05_terms_checked), terms_skipped)


def write_report(path, issues, summary):
    report = {
        "schema_version": 1,
        "mode": "technical",
        "summary": summary,
        "issues": issues,
    }
    P.write_atomic(Path(path), json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", default=str(P.ROOT / "config.json"))
    parser.add_argument("--profile", help="назва профілю з profiles/<name>/config.json")
    parser.add_argument("--only", action="append", help="маска файлів у tl/ukrainian; можна кілька")
    parser.add_argument("--out", default="build/qa/technical_report.json")
    parser.add_argument("--dry-run", action="store_true", help="не записувати звіт")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    config_path = P.find_profile_config(args.profile) if args.profile else args.config
    cfg = P.load_config(config_path)
    rows, issues, summary = scan(cfg, args.only)
    if not args.dry_run:
        write_report(args.out, issues, summary)
    print("QA-01: перевірено пар: %d; помилок: %d" %
          (summary["checked_pairs"], summary["qa01_issues"]))
    if summary["qa02_issues"]:
        print("QA-02: помилок: %d" % summary["qa02_issues"])
    print("QA-03: попереджень: %d; перевірено: %d" %
          (summary["qa03_issues"], summary["qa03_checked"]))
    print("QA-04: попереджень: %d; перевірено: %d" %
          (summary["qa04_issues"], summary["qa04_checked"]))
    print("QA-05: попереджень: %d; перевірено пар: %d; термінів перевірено/пропущено: %d/%d" %
          (summary["qa05_issues"], summary["qa05_checked"],
           summary["qa05_terms_checked"], summary["qa05_terms_skipped"]))
    if not args.dry_run:
        print("Звіт: %s" % args.out)
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
