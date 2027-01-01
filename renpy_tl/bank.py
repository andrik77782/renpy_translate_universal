"""Shared translation bank: exact en->uk reuse and few-shot style examples.

The bank is a game-independent JSONL of minimal rows {"en", "uk", "gender"}.
Top-level imports are stdlib only; package helpers (llm/common/parser/validator)
are imported lazily inside the functions that need them, mirroring the
draft_gate_errors -> qa.qa_scan pattern in llm.py (llm.py imports this module
at the top level).
"""
import json
import re
from pathlib import Path


# ---------- 1. paths and keys ----------
def bank_path(cfg):
    """Return the configured bank Path, or None when the bank is disabled."""
    configured = cfg.get("translation_bank") if isinstance(cfg, dict) else None
    if not configured or isinstance(configured, bool):
        return None
    return Path(configured)


_WS_RE = re.compile(r"\s+")


def bank_key(text):
    """Normalize text for exact matching: collapse whitespace, strip ends.

    A literal two-character backslash-n sequence (as Ren'Py stores it) is kept
    as is; the case is not changed.
    """
    return _WS_RE.sub(" ", text or "").strip()


# ---------- 2. proper-name heuristic ----------
_STRIP_MARKUP_RE = re.compile(r"\{[^{}]*\}|\[[^\[\]]*\]|\*")
_SENTENCE_SPLIT_RE = re.compile(r"[.!?\u2026]+")
_TOKEN_RE = re.compile(r"[A-Za-z\u0410-\u042f\u0430-\u044f\u0406\u0407\u0404\u0491"
                        r"\u0456\u0457\u0454\u0490'\u2019-]+")
_PROPER_NAME_WHITELIST = frozenset({"\u044f", "i", "i'm", "i've", "i'll", "i'd"})
_UPPER_LETTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "\u0410\u0411\u0412\u0413\u0414\u0401\u0416\u0417\u0418\u0419\u041a\u041b"
    "\u041c\u041d\u041e\u041f\u0420\u0421\u0422\u0423\u0424\u0425\u0426\u0427"
    "\u0428\u0429\u042a\u042b\u042c\u042d\u042e\u042f"
    "\u0404\u0406\u0407\u0490")


def _starts_upper(token):
    return bool(token) and token[0] in _UPPER_LETTERS


def has_proper_name(text):
    """Heuristic proper-name detection without a glossary.

    Tags {...}, placeholders [...] and asterisks are removed; the text is split
    into sentences on [.!?...] and tokenized. A token that starts with a
    capital letter, is not the first token of its sentence and whose casefold
    is not a pronoun whitelist counts as a proper name. A first-token capital
    followed by a dash ("\u0417\u0435\u0442\u0430 \u2014 \u043c\u0456\u0441\u0442\u043e.") is a
    defined term and also counts.
    """
    cleaned = _STRIP_MARKUP_RE.sub(" ", text or "")
    for sentence in _SENTENCE_SPLIT_RE.split(cleaned):
        tokens = list(_TOKEN_RE.finditer(sentence))
        for pos, match in enumerate(tokens):
            token = match.group(0)
            if not _starts_upper(token):
                continue
            if token.casefold() in _PROPER_NAME_WHITELIST:
                continue
            if pos > 0:
                return True
            rest = sentence[match.end():].lstrip()
            if rest[:1] in ("\u2014", "\u2013", "-"):
                return True
    return False


# ---------- 3. load/index ----------
def load_bank(path):
    """Return valid bank rows; broken JSON/UTF-8 lines and non-dicts are skipped."""
    path = Path(path)
    rows = []
    if not path.exists():
        return rows
    try:
        raw_lines = path.read_bytes().splitlines()
    except OSError:
        return rows
    for raw in raw_lines:
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        en, uk = data.get("en"), data.get("uk")
        if (not isinstance(en, str) or not isinstance(uk, str)
                or not en.strip() or not uk.strip()):
            continue
        gender = data.get("gender")
        if not isinstance(gender, str) or gender not in ("m", "f"):
            gender = ""
        rows.append({"en": en, "uk": uk, "gender": gender})
    return rows


def exact_index(rows):
    """Return {bank_key(en): row}; on duplicates the last row wins."""
    index = {}
    for row in rows:
        index[bank_key(row.get("en", ""))] = row
    return index


# ---------- 4. word-count/opener filter ----------
WORD_RE = re.compile(r"[A-Za-z]+")

DEFAULT_BANK_OPENERS = (
    "now", "oh", "ooh", "ah", "eh", "hm", "hmm", "mm", "mmm",
    "okay", "ok", "sure", "well", "hey", "hi", "hello", "wait",
    "look", "listen", "come", "take", "give", "let", "lets",
    "please", "sorry", "thanks", "thank", "yes", "yeah", "bye",
    "goodbye", "damn", "fuck", "shit", "god",
)

# A opener token must be followed by the end of the line, whitespace or one
# of these characters ("Oh...", "Oh,", "Now you...", "Sure — ...").
_OPENER_FOLLOW_RE = re.compile(r"^(?:\s|[.,!?…'\-])")


def en_word_count(text):
    """Number of latin tokens ([A-Za-z]+) in a source line.

    Placeholder innards count as tokens too: "[persistent.da]" contributes
    "persistent" and "da" (measured against the real bank).
    """
    return len(WORD_RE.findall(text or ""))


def starts_with_opener(text, openers):
    """True when the first latin token equals one of `openers` (lowercase).

    The token must be a whole word followed by the end of the line,
    whitespace or one of .,!?…'- — so "Oh..." matches while "Ohh" and
    "Nowhere" do not.
    """
    match = WORD_RE.search(text or "")
    if not match:
        return False
    if match.group(0).lower() not in set(openers):
        return False
    rest = text[match.end():]
    return not rest or bool(_OPENER_FOLLOW_RE.match(rest))


def bank_filter_settings(cfg):
    """Return the translation_bank_filter settings dict, or None (disabled).

    Missing/non-dict/empty/{enabled: false} → None (legacy behaviour).
    Invalid numbers fall back to the defaults; `openers` defaults to
    DEFAULT_BANK_OPENERS, a string/list is normalized to lowercase tokens,
    an explicit empty list disables the opener rule.
    """
    raw = cfg.get("translation_bank_filter") if isinstance(cfg, dict) else None
    if not isinstance(raw, dict) or not raw:
        return None
    if not raw.get("enabled"):
        return None
    settings = {
        "enabled": True,
        "max_words": _cfg_int(raw, "max_words", 8),
        "opener_max_words": _cfg_int(raw, "opener_max_words", 14),
    }
    openers_raw = raw.get("openers")
    if openers_raw is None:
        settings["openers"] = DEFAULT_BANK_OPENERS
    elif isinstance(openers_raw, str):
        settings["openers"] = tuple(
            token.lower() for token in re.split(r"[,\s]+", openers_raw)
            if token)
    elif isinstance(openers_raw, (list, tuple)):
        settings["openers"] = tuple(
            str(token).strip().lower() for token in openers_raw
            if str(token).strip())
    else:
        settings["openers"] = DEFAULT_BANK_OPENERS
    return settings


def official_bank_keys(target):
    """Read renpy_ui_bank_keys.txt next to the bank file.

    A missing (or unreadable) file simply yields an empty set — the filter
    then works without official exemptions instead of failing.
    """
    path = Path(target).with_name("renpy_ui_bank_keys.txt")
    if not path.is_file():
        return frozenset()
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return frozenset()
    return frozenset(line.strip() for line in raw.splitlines()
                     if line.strip())


def bank_row_allowed(en, settings, official_keys=frozenset()):
    """True when a bank row passes the word-count/opener filter.

    1) bank_key(en) in official_keys → always kept;
    2) at most max_words latin tokens → kept (short conversational rows);
    3) starts with an opener and at most opener_max_words tokens → kept;
    4) otherwise filtered out.
    """
    if bank_key(en) in official_keys:
        return True
    count = en_word_count(en)
    if count <= settings["max_words"]:
        return True
    openers = settings.get("openers") or ()
    if (openers and count <= settings["opener_max_words"]
            and starts_with_opener(en, openers)):
        return True
    return False


# ---------- 5. few-shot retrieval ----------
_STOP_TOKENS = frozenset({
    "the", "and", "you", "that", "this", "with", "have", "will", "just",
    "what", "them", "they", "your", "from", "are", "was", "were", "been",
    "being", "has", "had", "did", "does", "can", "could", "would", "should",
    "not", "but", "all", "out", "into", "like", "about", "over", "after",
    "before", "when", "where", "while",
})
_WORD_RE = re.compile(r"[a-z']{4,}")


def _source_tokens(text):
    return [token for token in _WORD_RE.findall((text or "").lower())
            if token not in _STOP_TOKENS]


def build_token_index(rows):
    """Inverted index {token: set(row ids)} over en texts (ids = row indices)."""
    index = {}
    for row_id, row in enumerate(rows):
        for token in _source_tokens(row.get("en", "")):
            index.setdefault(token, set()).add(row_id)
    return index


def retrieve(rows, index, source_lines, k=3, min_score=2):
    """Deterministic top-k few-shot rows for the batch source lines.

    score = number of unique shared tokens between the batch and a bank row's
    en; rows with score >= min_score are sorted by (-score, len(en), en, uk)
    and deduplicated by en.
    """
    if not rows or k <= 0:
        return []
    query = set()
    for line in source_lines or []:
        query.update(_source_tokens(line))
    if not query:
        return []
    counts = {}
    for token in query:
        for row_id in index.get(token, ()):
            counts[row_id] = counts.get(row_id, 0) + 1
    candidates = [(score, rows[row_id]) for row_id, score in counts.items()
                  if score >= min_score]
    candidates.sort(key=lambda pair: (
        -pair[0], len(pair[1].get("en", "")),
        pair[1].get("en", ""), pair[1].get("uk", "")))
    picked, seen = [], set()
    for _score, row in candidates:
        en = row.get("en", "")
        if en in seen:
            continue
        seen.add(en)
        picked.append(row)
        if len(picked) >= k:
            break
    return picked


_FEWSHOT_HEADER = (
    "\n\nStyle reference examples from previous games \u2014 follow the same "
    "Ukrainian tone, structure and punctuation, but do NOT copy names, "
    "titles or terms from them:")


def _cfg_int(cfg, key, default):
    try:
        return int(cfg.get(key, default))
    except (TypeError, ValueError):
        return default


def few_shot_block(cfg, rows, index, source_lines, k=None, min_score=None,
                   max_chars=None):
    """Return the few-shot prompt block ("" when disabled/empty/no matches).

    Examples are appended while max_chars allows; one that does not fit is
    skipped entirely. The (gender: X) line appears only for a non-empty gender.
    """
    if not rows:
        return ""
    if k is None:
        k = _cfg_int(cfg, "bank_few_shot", 3)
    if k <= 0:
        return ""
    if min_score is None:
        min_score = _cfg_int(cfg, "bank_few_shot_min_score", 2)
    if max_chars is None:
        max_chars = _cfg_int(cfg, "bank_few_shot_max_chars", 600)
    picked = retrieve(rows, index, source_lines, k=k, min_score=min_score)
    if not picked:
        return ""
    parts = [_FEWSHOT_HEADER]
    used = len(_FEWSHOT_HEADER)
    for row in picked:
        example = "\nEN: %s\nUK: %s" % (row.get("en", ""), row.get("uk", ""))
        gender = row.get("gender", "")
        if gender:
            example += "\n(gender: %s)" % gender
        if used + len(example) > max_chars:
            continue
        parts.append(example)
        used += len(example)
    if len(parts) == 1:
        return ""
    return "".join(parts)


# ---------- 6. sync from a profile ----------
def sync_bank(cfg, target, only=None):
    """Merge profile translations into the shared bank; return counters.

    Source A is manual.jsonl (wins over tl); source B is every done tl row.
    Pairs whose en or uk carries a proper name are skipped. The bank is
    rewritten atomically, sorted by (en, uk), UTF-8 without BOM, LF endings.
    """
    from .common import get_tl_language, read_text, write_atomic
    from .llm import load_manual, manual_cache_path, speaker_genders, tl_files
    from .parser import parse
    from .validator import line_hard_errors

    target = Path(target)
    glossary_file = Path(cfg["glossary"])
    glossary = read_text(glossary_file) if glossary_file.exists() else "{}"
    genders = speaker_genders(glossary)
    manual = load_manual(manual_cache_path(cfg)) if cfg.get("cache") else {}
    manual_pairs, tl_pairs = [], []
    for path, _rel in tl_files(cfg, only):
        for it in parse(read_text(path), get_tl_language(cfg))[1]:
            uk = manual.get(it.key)
            if uk is not None:
                if uk and not line_hard_errors(it.source, uk, cfg, it.speaker,
                                               manual=True):
                    manual_pairs.append((it.source, uk, it.speaker))
                continue
            if it.done and it.current and not line_hard_errors(
                    it.source, it.current, cfg, it.speaker):
                tl_pairs.append((it.source, it.current, it.speaker))
    merged = {}
    for row in load_bank(target):
        merged[bank_key(row.get("en", ""))] = dict(row)
    settings = bank_filter_settings(cfg)
    official = official_bank_keys(target) if settings is not None \
        else frozenset()
    stats = {"added": 0, "updated": 0, "unchanged": 0, "skipped": 0,
             "skipped_filter": 0}
    claimed = set()
    for en, uk, speaker in manual_pairs + tl_pairs:
        key = bank_key(en)
        if has_proper_name(en) or has_proper_name(uk):
            stats["skipped"] += 1
            continue
        if settings is not None and not bank_row_allowed(en, settings,
                                                         official):
            stats["skipped_filter"] += 1
            continue
        if key in claimed:
            # manual already claimed this key; a tl duplicate is ignored.
            continue
        gender = genders.get(speaker or "", "")
        existing = merged.get(key)
        if existing is not None:
            if existing.get("uk") == uk and existing.get("gender", "") == gender:
                stats["unchanged"] += 1
                # Claim as well: a later tl duplicate of the same bank key must
                # not flip the manual/kept variant back on the next sync run.
                claimed.add(key)
                continue
            stats["updated"] += 1
        else:
            stats["added"] += 1
        merged[key] = {"en": en, "uk": uk, "gender": gender}
        claimed.add(key)
    rows = sorted(merged.values(), key=lambda row: (row.get("en", ""),
                                                    row.get("uk", "")))
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    write_atomic(target, text)
    return stats


# ---------- 7. prune and CLI ----------
def _tsv_cell(text):
    """Make a string safe for a TSV cell (tabs and real newlines escaped)."""
    return (text or "").replace("\t", " ").replace("\r\n", "\\n") \
        .replace("\n", "\\n").replace("\r", "\\n")


def prune_bank(cfg, target, report=None):
    """Drop bank rows that fail the word-count/opener filter; return counters.

    Requires an enabled translation_bank_filter (otherwise die). Official
    keys (renpy_ui_bank_keys.txt next to the bank) are always kept, as are
    short rows and conversational openers within opener_max_words. The bank
    is rewritten atomically exactly like sync_bank (sorted by (en, uk),
    UTF-8 without BOM, LF); repeated runs are idempotent (removed == 0).
    """
    from .common import die, write_atomic

    settings = bank_filter_settings(cfg)
    if settings is None:
        die("bank: --prune вимагає увімкненого translation_bank_filter "
            "у конфігу")
    target = Path(target)
    official = official_bank_keys(target)
    openers = settings.get("openers") or ()
    kept_rows, removed = [], []
    counts = {"official": 0, "short": 0, "opener": 0}
    for row in load_bank(target):
        en = row.get("en", "")
        if bank_key(en) in official:
            counts["official"] += 1
            kept_rows.append(row)
            continue
        count = en_word_count(en)
        if count <= settings["max_words"]:
            counts["short"] += 1
            kept_rows.append(row)
            continue
        if (openers and count <= settings["opener_max_words"]
                and starts_with_opener(en, openers)):
            counts["opener"] += 1
            kept_rows.append(row)
            continue
        removed.append(row)
    kept_rows.sort(key=lambda row: (row.get("en", ""), row.get("uk", "")))
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n"
                   for row in kept_rows)
    write_atomic(target, text)
    if report:
        lines = ["en\tuk\tgender\twords\treason"]
        for row in removed:
            en = row.get("en", "")
            if openers and starts_with_opener(en, openers):
                reason = ("opener-рядок: > %d слів"
                          % settings["opener_max_words"])
            else:
                reason = "довгий рядок: > %d слів" % settings["max_words"]
            lines.append("\t".join([
                _tsv_cell(en), _tsv_cell(row.get("uk", "")),
                row.get("gender", ""), str(en_word_count(en)), reason]))
        write_atomic(Path(report), "\n".join(lines) + "\n")
    return {"kept": len(kept_rows), "removed": len(removed),
            "kept_official": counts["official"],
            "kept_short": counts["short"], "kept_opener": counts["opener"]}


def cmd_bank(cfg, args):
    """bank command: statistics, optional --update sync/--prune, --out path."""
    from .common import die

    target = Path(args.out) if getattr(args, "out", None) else bank_path(cfg)
    if target is None:
        die("bank: translation_bank не задано; вкажіть --out або поле конфігу")
    if getattr(args, "update", False):
        stats = sync_bank(cfg, target)
        line = ("bank: додано %d, оновлено %d, без змін %d, "
                "пропущено (власні назви) %d"
                % (stats["added"], stats["updated"], stats["unchanged"],
                   stats["skipped"]))
        if bank_filter_settings(cfg) is not None:
            line += ", фільтр %d" % stats.get("skipped_filter", 0)
        print(line, flush=True)
    if getattr(args, "prune", False):
        stats = prune_bank(cfg, target,
                           report=getattr(args, "report", None))
        print("bank: prune: залишено %d (офіційних %d, коротких %d, "
              "opener %d), видалено %d"
              % (stats["kept"], stats["kept_official"], stats["kept_short"],
                 stats["kept_opener"], stats["removed"]), flush=True)
    if not target.exists():
        print("bank: файл відсутній", flush=True)
        return 0
    rows = load_bank(target)
    males = sum(1 for row in rows if row["gender"] == "m")
    females = sum(1 for row in rows if row["gender"] == "f")
    print("bank: %s, записів %d (m: %d, f: %d, без роду: %d)"
          % (target, len(rows), males, females, len(rows) - males - females),
          flush=True)
    return 0
