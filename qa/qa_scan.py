"""Deterministic, read-only QA scanner for generated Ren'Py translations.

The scanner deliberately does not call an LLM, Ren'Py, or any server.  It uses
pipeline's parser/config helpers and writes only the requested JSON reports.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

import pipeline as P


RUSSIAN_LETTERS = frozenset("ыъэёЫЪЭЁ")
# Only words which are unambiguously Russian for this audit.  In particular,
# words shared with Ukrainian (моя, твоя, так, ...) are intentionally absent.
RUSSIAN_WORDS = frozenset("""
бы пожалуйста спасибо что это этот эта эти тебя меня сейчас только очень
ещё еще хочешь знаешь понимаешь извини привет вообще почему потому когда тогда
куда откуда чего ничего который которая которые твой свой друзья ребята девушка
парень мальчик девочка хорошо плохо большой новый старый первый
последний ночь вечер дом работа время год месяц неделя жизнь человек женщина
мужчина ребенок дети бабушка дедушка дочь любит любишь хочет могу можешь должен
должна должны будешь будет будут был была были было или как
здесь можно нельзя надо конечно
следует нужно тоже также всегда какой какая какое какие такой такая такое такие
самый самая самое самые подожди посмотри нет мне его она они
нещо
должно себя
придурок придурку придурка придурком придурків придурками придуркам
недурний недурна недурне недурні недурну недурного недурної недурному недурній недурним недурними недурних
""".split())

TOKEN_RE = re.compile(r"\{[^{}]*\}|\[[^\[\]]*\]")
CYRILLIC_WORD_RE = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ'’]+")
SPEAKER_TOKEN_RE = re.compile(r"[А-Яа-яІіЇїЄєҐґ’'\-]+")
SPEAKER_CLAUSE_RE = re.compile(r"[.!?…;:,—–()\[\]\"«»\n]")
SPEAKER_ADVERBS = frozenset({
    "вже", "б", "би", "тут", "теж", "також", "ще", "не", "й", "і",
    "навіть", "швидко", "завжди", "ніколи", "раніше", "тоді", "тільки",
    "лише", "просто", "все", "зовсім", "справді", "досі", "тепер", "зараз",
    "знов",
})
FEM_EXTRA = frozenset({
    "сама", "рада", "готова", "впевнена", "здивована", "повинна",
    "зобов'язана", "змушена",
})
MASC_NOUNS = frozenset({"кров", "любов", "морква"})
MASC_SUFFIX_RE = re.compile(r".+(?:в|вся)$")
# Adjectives without the suffix used by the deterministic masculine rule.
MASC_EXTRA = frozenset({"радий"})
LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")
NUMBER_RE = re.compile(r"\d+")
SENTENCE_PUNCTUATION = frozenset(".!?…")
# Ren'Py uses both {/else} in text tags and {/if} in some scripts.
IF_BLOCK_RE = re.compile(
    r"\{if=[^{}]*\}(.*?)(?:\{else\}(.*?))?\{/(?:else|if)\}",
    re.DOTALL | re.IGNORECASE,
)
IMPLICIT_BLOCK_RE = re.compile(
    r"^(.*?)\{else\}(.*?)(?:\{/(?:else|if)\})?\s*$",
    re.DOTALL | re.IGNORECASE,
)


def strip_tokens(text):
    """Remove simple Ren'Py text tags and interpolations before heuristics."""
    return TOKEN_RE.sub("", text or "")


def russianism_letter(uk):
    """Return a detail for Russian-only letters in the raw UK string."""
    found = []
    for char in uk or "":
        if char in RUSSIAN_LETTERS and char not in found:
            found.append(char)
    if not found:
        return []
    return ["росіянізм-літери: " + ", ".join(found)]


def russianism_word(uk):
    """Return a detail for explicit Russian words, ignoring Ren'Py tokens."""
    plain = strip_tokens(uk)
    found = []
    for word in CYRILLIC_WORD_RE.findall(plain):
        lowered = word.casefold()
        if lowered in RUSSIAN_WORDS and lowered not in found:
            found.append(lowered)
    if not found:
        return []
    return ["росіянізм-слово: " + ", ".join(found)]


SOURCE_MOAN_RE = re.compile(r"[A-Za-z]+")
# Letters an English moan/interjection token can be built from (Ngh, Nh, Mh,
# Gkh...); k covers source spellings like "Gkh" for «Гх».
SOURCE_MOAN_LETTERS = frozenset("nmghaurk")
# A uk word built only from these consonants (any case) is a candidate
# letter-by-letter transliteration; whole words, not substrings, are checked.
UK_MOAN_LETTERS = frozenset("нґгхм")
# Hyphenated moans add ф («Мф-мф...»); each hyphen part is checked alone.
UK_MOAN_HYPHEN_LETTERS = UK_MOAN_LETTERS | frozenset("ф")
# A token of Cyrillic words (with apostrophes) joined by hyphens, e.g.
# «Н-н», «Мм-м», «Мф-мф», «Гм-м».  Ordinary hyphenated words (пів-Європи,
# будь-що) contain other letters and are skipped by the letter checks.
UK_HYPHEN_TOKEN_RE = re.compile(
    r"[А-Яа-яЁёІіЇїЄєҐґ'’]+(?:-[А-Яа-яЁёІіЇїЄєҐґ'’]+)+")
# Normal Ukrainian interjections that look like transliterations.
UK_MOAN_EXEMPT = frozenset({"хм", "мм", "ммм"})


def interjection_transliteration(source, uk):
    """Flag letter-by-letter transliterations of English moans/interjections.

    A uk word built only from the consonants н/г/х/м/ґ (2-5 letters, e.g.
    «Нгх», «Нг», «Мх», «Хн», «Мнґх») is a violation only when the source
    contains an English interjection token made of n/m/g/h/a/u/r/k letters
    («Ngh», «Nh», «Hn», «Mh», «Mgh», «Mnngh», «Gkh»...). Hyphenated tokens
    («Н-н», «Мм-м», «Мф-мф», «Н-м», «М-ф»...) are checked per part (letters
    н/г/х/м/ґ/ф, any case); a token whose parts are all a single «м»
    («М-м», «М-м-м») is a natural Ukrainian moan, everything else is a
    violation («Мм-м» -> «ммм» and «Ммм-м» -> «мммм» are letter-by-letter
    transliterations).  Normal Ukrainian interjections («Хм», «мм»), ordinary
    words (ніг, сміх, мхи, пів-Європи, будь-що) and lines whose source has
    no interjection token at all are not violations.
    """
    if not any(len(tok) >= 2 and all(c.lower() in SOURCE_MOAN_LETTERS
                                     for c in tok)
               for tok in SOURCE_MOAN_RE.findall(source or "")):
        return []
    details = []
    for word in CYRILLIC_WORD_RE.findall(strip_tokens(uk or "")):
        lowered = word.lower()
        if (2 <= len(lowered) <= 5 and all(c in UK_MOAN_LETTERS for c in lowered)
                and lowered not in UK_MOAN_EXEMPT and lowered not in details):
            details.append("транслітерація вигуку: " + lowered)
    for token in UK_HYPHEN_TOKEN_RE.findall(strip_tokens(uk or "")):
        parts = [p.strip("'’").lower() for p in token.split("-")]
        if not all(parts) or not all(
                all(c in UK_MOAN_HYPHEN_LETTERS for c in p) for p in parts):
            continue
        if all(p == "м" for p in parts):
            continue  # «М-м», «М-м-м» — природні українські стогони.
        lowered = token.lower()
        if lowered not in details:
            details.append("транслітерація вигуку: " + lowered)
    return details


def quote_unbalanced(uk):
    """Check paired guillemets/curly quotes and odd raw ASCII quotes."""
    plain = strip_tokens(uk)
    pairs = (("«", "»"), ("„", "“"), ("“", "”"))
    counts = ["%s%s=%d/%d" % (left, right, plain.count(left), plain.count(right))
              for left, right in pairs]
    ascii_count = plain.count('"')
    counts.append('ASCII="%d' % ascii_count)
    # A single character “ can close „ or open “…”.  A stack avoids
    # counting it as an unmatched opening quote in the valid „…“ form.
    stack = []
    bad = False
    for char in plain:
        if char in ("«", "„"):
            stack.append(char)
        elif char == "“":
            if stack and stack[-1] == "„":
                stack.pop()
            else:
                stack.append(char)
        elif char == "»":
            if stack and stack[-1] == "«":
                stack.pop()
            else:
                bad = True
        elif char == "”":
            if stack and stack[-1] == "“":
                stack.pop()
            else:
                bad = True
    if stack or ascii_count % 2:
        bad = True
    if not bad:
        return []
    return ["непарні лапки: " + "; ".join(counts)]


def _if_blocks(text):
    """Extract simple if/else blocks; never let malformed nesting crash scan."""
    blocks = [(m.group(1), m.group(2)) for m in IF_BLOCK_RE.finditer(text or "")]
    if blocks:
        return blocks
    # Some callers/tests use the compact `Yes{else}No` representation.  It is
    # useful to compare it with an explicit UK if-block, while ordinary text
    # without {else} remains untouched.
    if "{else}" in (text or "").lower():
        match = IMPLICIT_BLOCK_RE.match(text or "")
        if match:
            return [(match.group(1), match.group(2))]
    return []


def _branch_text(value):
    if value is None:
        return ""
    # Unlike the general heuristics, branch emptiness must not discard the
    # visible contents of {ukg=...} or [variable] interpolations.
    formatting_tags = re.sub(r"\{(?!ukg=)[^{}]*\}", "", value, flags=re.IGNORECASE)
    return formatting_tags.strip()


def empty_branch(en, uk):
    """Return details for empty/missing translated if/else branches."""
    source_blocks = _if_blocks(en)
    current_blocks = _if_blocks(uk)
    if not source_blocks:
        return []
    details = []
    if len(current_blocks) < len(source_blocks):
        details.append("then: блоків if у UK менше, ніж у EN (%d/%d)" %
                       (len(current_blocks), len(source_blocks)))
    for index, (source_then, source_else) in enumerate(source_blocks):
        if index >= len(current_blocks):
            if _branch_text(source_then):
                details.append("then: відсутня гілка")
            if _branch_text(source_else):
                details.append("else: відсутня гілка")
            continue
        current_then, current_else = current_blocks[index]
        if _branch_text(source_then) and not _branch_text(current_then):
            details.append("then: порожня гілка")
        if source_else is not None and current_else is None:
            # The translated block lost the else branch even when the source
            # branch itself was empty.
            details.append("else: відсутня гілка")
        elif _branch_text(source_else) and not _branch_text(current_else):
            details.append("else: порожня гілка")
    return details


def truncation_short(en, uk):
    """Flag a very short UK relative to a long EN after token removal."""
    en_plain = strip_tokens(en)
    uk_plain = strip_tokens(uk)
    if len(en_plain) <= 40:
        return []
    ratio = len(uk_plain) / len(en_plain)
    if ratio >= 0.4:
        return []
    return ["EN=%d, UK=%d, ratio=%.2f" % (len(en_plain), len(uk_plain), ratio)]


def truncation_sentence(en, uk):
    """Flag loss of one or more sentence-ending marks."""
    en_count = len(re.findall(r"[.!?…]", strip_tokens(en)))
    uk_count = len(re.findall(r"[.!?…]", strip_tokens(uk)))
    if en_count >= 2 and uk_count <= 1:
        return ["речень EN=%d, UK=%d" % (en_count, uk_count)]
    return []


def _numbers(text):
    return list(dict.fromkeys(NUMBER_RE.findall(strip_tokens(text))))


def number_mismatch(en, uk):
    """Flag different numeric token sets when EN contains numbers."""
    en_numbers = _numbers(en)
    uk_numbers = _numbers(uk)
    if en_numbers and set(en_numbers) != set(uk_numbers):
        return ["цифри EN=%s; UK=%s" % (en_numbers, uk_numbers)]
    return []


def latin_leftover(uk):
    """Flag Latin words left in UK, excluding Ren'Py tokens."""
    words = LATIN_WORD_RE.findall(strip_tokens(uk))
    if not words:
        return []
    return ["латиниця: " + ", ".join(words[:5])]


def lost_question(en, uk):
    if "?" in strip_tokens(en) and "?" not in strip_tokens(uk):
        return ["у EN є ?, у UK відсутній"]
    return []


CLOSING_TRAILERS = "\"'»”’)]}"


def _terminal_char(text):
    """Last visible character, skipping closing quotes/brackets."""
    text = (text or "").strip()
    while text and text[-1] in CLOSING_TRAILERS:
        text = text[:-1].rstrip()
    return text[-1] if text else ""


def end_punctuation(en, uk):
    en_end = _terminal_char(strip_tokens(en))
    uk_end = _terminal_char(strip_tokens(uk))
    if not en_end or en_end not in SENTENCE_PUNCTUATION:
        return []
    if uk_end and uk_end in SENTENCE_PUNCTUATION:
        return []
    return ["EN закінчується на %r, UK — ні" % en_end]


def warning_allowlist(cfg):
    """Return verified exception keys from config, ignoring malformed values."""
    value = cfg.get("warning_allowlist", []) if isinstance(cfg, dict) else []
    if not isinstance(value, list):
        return set()
    return {item for item in value if isinstance(item, str)}


def _finding(row, category, severity, detail):
    return {
        "key": row.get("key", ""),
        "file": row.get("file", ""),
        "line": row.get("line", 0),
        "category": category,
        "severity": severity,
        "speaker": row.get("speaker", ""),
        "origin": row.get("origin", "cache"),
        "en": row.get("en", ""),
        "uk": row.get("uk", ""),
        "detail": detail,
    }


def duplicate_uk(rows):
    """Return one finding per exact UK group with multiple distinct EN sources."""
    groups = {}
    for row in rows:
        groups.setdefault(row.get("uk", "").strip(), []).append(row)
    findings = []
    for uk, group in groups.items():
        if len({row.get("en", "") for row in group}) < 2:
            continue
        ordered = sorted(group, key=lambda row: (
            row.get("file", ""), row.get("line", 0), row.get("en", ""), row.get("key", "")))
        first = ordered[0]
        duplicate_row = {
            "key": "", "file": "ALL", "line": 0, "speaker": "",
            "origin": first.get("origin", "cache"), "en": "", "uk": uk,
        }
        pairs = ["%s → %s:%s" % (row.get("en", ""), row.get("file", ""), row.get("line", 0))
                 for row in ordered[:3]]
        findings.append(_finding(duplicate_row, "duplicate_uk", "candidate",
                                 "; ".join(pairs)))
    return findings


def load_speaker_genders(cfg):
    """Read the glossary speaker-gender map, returning an empty map on errors."""
    try:
        data = json.loads(Path(cfg["glossary"]).read_text(encoding="utf-8-sig"))
        speaker_gender = data["speaker_gender"]
        if not isinstance(speaker_gender, dict):
            return {}
        genders = {}
        for gender in ("m", "f"):
            codes = speaker_gender.get(gender, [])
            if not isinstance(codes, list):
                return {}
            for code in codes:
                if isinstance(code, str):
                    genders[code] = gender
        return genders
    except (KeyError, OSError, TypeError, ValueError):
        return {}


def speaker_gender_details(row, genders):
    """Return clause-bounded gender disagreements for one translation row."""
    speaker = row.get("speaker")
    gender = genders.get(speaker)
    if not gender:
        return []
    details = []
    plain = strip_tokens(row["uk"])
    for clause in SPEAKER_CLAUSE_RE.split(plain):
        tokens = SPEAKER_TOKEN_RE.findall(clause)
        for index, token in enumerate(tokens):
            if token.casefold() != "я":
                continue
            skipped = 0
            candidate_index = index + 1
            while (candidate_index < len(tokens) and skipped < 2
                   and tokens[candidate_index].casefold() in SPEAKER_ADVERBS):
                skipped += 1
                candidate_index += 1
            if candidate_index >= len(tokens):
                continue
            candidate = tokens[candidate_index]
            lowered = candidate.casefold()
            feminine = (lowered.endswith(("ла", "лась", "лася"))
                        or lowered in FEM_EXTRA)
            masculine = not feminine and (
                (MASC_SUFFIX_RE.search(lowered)
                 and not lowered.endswith(("ів", "їв"))
                 and lowered not in MASC_NOUNS)
                or lowered in MASC_EXTRA
            )
            if ((gender == "m" and feminine)
                    or (gender == "f" and masculine)):
                details.append("рід мовця %s (%s): форма «%s»" %
                               (speaker, gender, candidate))
    return details


def unknown_word_details(row, cfg):
    """Unknown Ukrainian words via the optional hunspell spellcheck gate."""
    try:
        from renpy_tl.spellcheck import unknown_word_details as _details
    except Exception:
        return []
    return _details(row.get("uk", ""), cfg)


def row_findings(row, cfg, genders=None):
    """Run all row-level detectors for one filled translation."""
    findings = []
    detectors = (
        ("russianism_letter", "hard", lambda: russianism_letter(row["uk"])),
        ("russianism_word", "candidate", lambda: russianism_word(row["uk"])),
        ("quote_unbalanced", "hard", lambda: quote_unbalanced(row["uk"])),
        ("empty_branch", "hard", lambda: empty_branch(row["en"], row["uk"])),
        ("truncation_short", "hard", lambda: truncation_short(row["en"], row["uk"])),
        ("truncation_sentence", "candidate", lambda: truncation_sentence(row["en"], row["uk"])),
        ("number_mismatch", "candidate", lambda: number_mismatch(row["en"], row["uk"])),
        ("latin_leftover", "candidate", lambda: latin_leftover(row["uk"])),
        ("lost_question", "candidate", lambda: lost_question(row["en"], row["uk"])),
        ("end_punctuation", "candidate", lambda: end_punctuation(row["en"], row["uk"])),
        ("speaker_gender", "warning", lambda: speaker_gender_details(row, genders or {})),
        ("unknown_word", "warning", lambda: unknown_word_details(row, cfg)),
    )
    allowlist = warning_allowlist(cfg)
    for category, severity, detector in detectors:
        if severity == "warning" and row.get("key") in allowlist:
            continue
        for detail in detector():
            findings.append(_finding(row, category, severity, detail))
    if row.get("origin") == "manual":
        for error in P.line_errors(row["en"], row["uk"], cfg, row.get("speaker"), manual=False):
            findings.append(_finding(row, "heuristic_manual", "candidate", error))
    return findings


def _finding_sort_key(finding):
    return (finding["file"], finding["line"], finding["category"],
            finding["key"], finding["detail"], finding["uk"])


def make_summary(rows, findings):
    ordered = sorted(findings, key=_finding_sort_key)
    examples = {}
    for finding in ordered:
        category = finding["category"]
        examples.setdefault(category, [])
        if len(examples[category]) < 5:
            examples[category].append(finding)
    return {
        "total_filled": len(rows),
        "findings_total": len(ordered),
        "by_category": dict(sorted(Counter(f["category"] for f in ordered).items())),
        "by_severity": dict(sorted(Counter(f["severity"] for f in ordered).items())),
        "by_origin": dict(sorted(Counter(f["origin"] for f in ordered).items())),
        "examples": examples,
    }


def scan(cfg, only=None):
    """Read configured TL files and return (filled rows, findings, summary)."""
    manual = (P.load_manual(P.manual_cache_path(cfg)) if cfg.get("cache") else {})
    rows = []
    for path, rel in P.tl_files(cfg, only):
        items = P.parse(P.read_text(path), P.get_tl_language(cfg))[1]
        for item in items:
            if item.current in ("", item.source):
                continue
            origin = "manual" if manual.get(item.key) == item.current else "cache"
            rows.append({
                "key": item.key, "file": rel, "line": item.line + 1,
                "speaker": item.speaker, "origin": origin,
                "en": item.source, "uk": item.current,
            })
    genders = load_speaker_genders(cfg)
    findings = []
    for row in rows:
        findings.extend(row_findings(row, cfg, genders))
    from qa import qa_speaker_names
    allowlist = warning_allowlist(cfg)
    for row, detail in qa_speaker_names.name_conflicts(rows, cfg):
        if row.get("key") in allowlist:
            continue
        findings.append(_finding(row, "speaker_name", "warning", detail))
    findings.extend(duplicate_uk(rows))
    findings.sort(key=_finding_sort_key)
    return rows, findings, make_summary(rows, findings)


def write_reports(out_path, summary_path, findings, summary):
    jsonl = "".join(json.dumps(finding, ensure_ascii=False) + "\n" for finding in findings)
    P.write_atomic(Path(out_path), jsonl)
    P.write_atomic(Path(summary_path), json.dumps(summary, ensure_ascii=False, indent=2) + "\n")


def print_report(summary, out_path, summary_path):
    print("QA-сканер: лише читання джерел")
    print("Заповнених рядків: %d" % summary["total_filled"])
    print("Знахідок: %d" % summary["findings_total"])
    for title, key in (("Категорія", "by_category"), ("Severity", "by_severity"),
                       ("Origin", "by_origin")):
        print(title + " | кількість")
        counts = summary[key]
        if not counts:
            print("  (немає)")
        for name, count in counts.items():
            print("  %s | %d" % (name, count))
    print("JSONL: %s" % out_path)
    print("Підсумок: %s" % summary_path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", default=str(P.ROOT / "config.json"))
    parser.add_argument("--profile", help="назва профілю з profiles/<name>/config.json")
    parser.add_argument("--only", action="append", help="маска файлів у tl/ukrainian; можна кілька")
    parser.add_argument("--out", default=None,
                        help="JSONL-звіт (дефолт: <build_dir профілю>/qa_findings.jsonl)")
    parser.add_argument("--summary", default=None,
                        help="JSON-підсумок (дефолт: <build_dir профілю>/qa_summary.json)")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    config_path = P.find_profile_config(args.profile) if args.profile else args.config
    cfg = P.load_config(config_path)
    build = Path(cfg.get("build_dir", "build"))
    out_path = args.out or build / "qa_findings.jsonl"
    summary_path = args.summary or build / "qa_summary.json"
    rows, findings, summary = scan(cfg, args.only)
    write_reports(out_path, summary_path, findings, summary)
    print_report(summary, out_path, summary_path)
    return summary


if __name__ == "__main__":
    main()