"""Translation cache, LLM requests, batch translation, and review commands."""
import csv
import fnmatch
import functools
import hashlib
import http.client
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .bank import (bank_key, bank_path, build_token_index, exact_index,
                   few_shot_block, load_bank)
from .common import (RATE_LIMIT_WAIT, ROOT, _last_request, die, get_tl_language,
                     read_text, tl_dir, write_atomic)
from .manifest import changed_sources
from .parser import (COND, expression_literals, get_generated_files, gender_enabled,
                     malformed_lines, parse, protect, replaceable, replaceable_tokens,
                     replace_expression_literals, restore, translatable)


def line_errors(source, current, cfg=None, speaker=None, manual=False):
    """Delegate validation lazily to avoid a parser/validator import cycle."""
    from .validator import line_errors as _line_errors
    return _line_errors(source, current, cfg, speaker, manual)


def line_hard_errors(source, current, cfg=None, speaker=None, manual=False):
    """Delegate hard-error validation lazily to avoid an import cycle."""
    from .validator import line_hard_errors as _line_hard_errors
    return _line_hard_errors(source, current, cfg, speaker, manual)


# ---------- 4. translation ----------
def load_cache(path, stats=None):
    """Load cached rows; pass a dict as ``stats`` to receive ``skipped`` count."""
    cache = {}
    skipped = 0
    if path.exists():
        for raw_line in path.read_bytes().splitlines():
            if not raw_line.strip():
                continue
            try:
                row = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                skipped += 1  # invalid UTF-8 or a line cut off by a crash
                continue
            if (isinstance(row, dict)
                    and all(isinstance(row.get(field), str) for field in ("fp", "key", "uk"))):
                cache[(row["fp"], row["key"])] = row["uk"]
            else:
                skipped += 1
    if stats is not None:
        stats["skipped"] = skipped
    return cache


def manual_cache_path(cfg):
    return Path(cfg["cache"]).parent / "manual.jsonl"


def load_manual(path):
    """Load key-based manual overrides; the last valid JSONL row wins."""
    manual = {}
    path = Path(path)
    if not path.exists():
        return manual
    for raw_line in path.read_bytes().splitlines():
        try:
            row = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if (isinstance(row, dict)
                and all(isinstance(row.get(field), str) for field in ("key", "uk"))):
            manual[row["key"]] = row["uk"]
    return manual


def append_manual(path, rows):
    """Append manual overrides without rewriting existing review history."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        f.seek(0, os.SEEK_END)
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.seek(0, os.SEEK_END)
                f.write(b"\n")
        for row in rows:
            data = {"key": row["key"], "uk": row["uk"]}
            f.write((json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())


def save_cache(path, rows, fingerprint, sync=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        f.seek(0, os.SEEK_END)
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.seek(0, os.SEEK_END)
                f.write(b"\n")
        for key, uk in rows:
            row = {"key": key, "uk": uk, "fp": fingerprint}
            f.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
        f.flush()
        if sync:
            os.fsync(f.fileno())


def sync_cache(path):
    """fsync the cache once after batches saved with sync=False."""
    if path.exists():
        with open(path, "ab") as f:
            os.fsync(f.fileno())


def translation_memory_path(cfg):
    """Return the JSONL path of the speaker+source translation memory."""
    configured = cfg.get("translation_memory")
    if configured and not isinstance(configured, bool):
        return Path(configured)
    return Path(cfg["cache"]).parent / "translation_memory.jsonl"


def tm_key(speaker, source):
    return (speaker or "", source)


def load_translation_memory(path):
    """Load persisted speaker+original pairs; the last valid row wins."""
    memory = {}
    path = Path(path)
    if not path.exists():
        return memory
    for raw_line in path.read_bytes().splitlines():
        try:
            row = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        if not all(isinstance(row.get(field), str)
                   for field in ("speaker", "en", "uk")):
            continue
        if not row["en"] or not row["uk"]:
            continue
        memory[(row["speaker"], row["en"])] = {
            "uk": row["uk"], "key": row.get("key", ""), "file": row.get("file", "")}
    return memory


def build_translation_memory(cfg, manual=None, only=None):
    """Index old translations by (speaker, original), independent of the key.

    Ren'Py translation keys include the block, position and source hash, so a
    shifted dialogue line gets a new key.  The speaker+original pair survives
    such shifts and lets translate propose the previous translation for review.
    """
    memory = load_translation_memory(translation_memory_path(cfg))
    if manual is None:
        manual = (load_manual(manual_cache_path(cfg)) if cfg.get("cache") else {})
    for path, rel in tl_files(cfg, only):
        for it in parse(read_text(path), get_tl_language(cfg))[1]:
            uk = manual.get(it.key)
            if uk is None:
                if not it.done:
                    continue
                uk = it.current
            if not uk or uk == it.source:
                continue
            if line_hard_errors(it.source, uk, cfg, it.speaker, manual=True):
                continue
            memory[tm_key(it.speaker, it.source)] = {
                "uk": uk, "key": it.key, "file": rel}
    return memory


def save_translation_memory(path, rows, existing=None):
    """Append new/changed speaker+original records as UTF-8 JSONL."""
    path = Path(path)
    existing = existing or {}
    fresh = []
    seen = set()
    for row in rows:
        speaker = row.get("speaker") or ""
        source = row.get("en") or ""
        uk = row.get("uk") or ""
        if not source or not uk:
            continue
        marker = (speaker, source)
        if marker in seen:
            continue
        seen.add(marker)
        current = existing.get(marker)
        if current is not None and current.get("uk") == uk:
            continue
        fresh.append({"speaker": speaker, "en": source, "uk": uk,
                      "key": row.get("key", ""), "file": row.get("file", "")})
    if not fresh:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell():
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                stream.seek(0, os.SEEK_END)
                stream.write(b"\n")
        for row in fresh:
            stream.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
    return len(fresh)


TM_REVIEW_FIELDS = ("key", "file", "line", "speaker", "en", "uk",
                    "matched_key", "matched_file", "status")


def write_tm_review(cfg, rows):
    """Write speaker+original suggestions marked for human review."""
    build_dir = Path(cfg.get("build_dir", "build"))
    target = build_dir / "tm_review.tsv"
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(TM_REVIEW_FIELDS),
                            delimiter="\t", lineterminator="\n",
                            extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({field: row.get(field, "") for field in TM_REVIEW_FIELDS})
    write_atomic(target, buffer.getvalue())
    return target


FAILURE_TSV_FIELDS = ("file", "key", "line", "speaker", "en", "reason")


def translation_failures_paths(cfg):
    build_dir = Path(cfg.get("build_dir")
                     or Path(cfg.get("workspace", ROOT)) / "build")
    return build_dir / "translation_failures.tsv", build_dir / "translation_failures_keys.txt"


def write_translation_failures(cfg, failures):
    """Persist failed rows as a TSV report plus a keys file for --keys reruns.

    failures is a list of (rel, item, reason). Always writes both files
    (empty failures -> header-only TSV and empty keys file) so stale artifacts
    from a previous run do not survive.
    """
    tsv_path, keys_path = translation_failures_paths(cfg)
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(FAILURE_TSV_FIELDS),
                            delimiter="\t", lineterminator="\n",
                            extrasaction="ignore")
    writer.writeheader()
    keys, seen = [], set()
    for rel, it, reason in failures:
        writer.writerow({"file": rel, "key": it.key, "line": it.line + 1,
                         "speaker": it.speaker or "", "en": it.source,
                         "reason": reason})
        if it.key not in seen:
            seen.add(it.key)
            keys.append(it.key)
    write_atomic(tsv_path, buffer.getvalue())
    write_atomic(keys_path, "".join("%s\n" % key for key in keys))
    return tsv_path, keys_path


SYSTEM = """You translate the script of a Ren'Py visual novel from English into natural, idiomatic Ukrainian.
Rules:
- Translate every item in "lines" and return one translation per item, in the same order as "lines". "context" is for reference only, do not return it.
- The "translations" object MUST contain exactly the ids of "lines" as keys ("0", "1", ...), each mapped to its translation; never skip, merge, split or shift a line.
- "context_after" shows the next lines after this batch for reference only: never translate them, they are not part of your answer.
- Copy every [[TAG_n]] and [[VAR_n]] placeholder exactly once, placed where it belongs in the Ukrainian sentence.
- VAR placeholders are runtime values; "vars" shows their code names. Phrase sentences so grammar works for any value.
- Placeholders like [persistent.da], [persistent.mom] and [persistent.dad] expand to a Ukrainian noun in the nominative case («дочка», «мати», «батько»): keep them uninflected, never put a declined pronoun/adjective or a preposition right before them, and never use them as the object of a verb (e.g. «залишаючи [persistent.da]» or «відвідати [persistent.da]» are wrong). Rewrite the sentence so the placeholder is the nominative subject of its clause (e.g. «[persistent.da] залишається…», «а [persistent.da] — у своїй камері»).
- Placeholders listed in "optional" stand for English pronouns, verbs or gendered words. Leave them out and write proper Ukrainian instead.
- "conditions" shows placeholders that switch text on and off. Every combination of branches must read as a correct sentence, with spaces and punctuation in the right places.
- Never write gender alternatives with a slash like "йшов/йшла/йшло" or a parenthesised ending like "йшов(-ла)"; choose the single form that fits the speaker and context.
- Follow the glossary for address forms (ти/ви), names, gender and relations between characters.
- For "conditions": every branch combination must read as a grammatical Ukrainian sentence. If a branch is an English article (a/an/the) or has no natural Ukrainian equivalent, leave that branch empty or restructure the sentence; never leave a stray single letter like "а" in a branch.
- Some lines include a "note" saying why the previous translation was rejected; fix that exact problem and return the full line again.
- If a line has a "previous_uk" field, it is the rejected previous translation: do not reuse its wording, rephrase the line differently and fix the problem named in "note".
- Apart from source placeholders and Ren'Py tags, do not add square brackets, curly braces or backslashes. Use «» for quotations.
- Write natural Ukrainian without English calques or English word order; "was with his bike" → "приїхав зі своїм велосипедом", not "був із велосипедом".
- Follow Ukrainian spelling of adverbs (нерідко, поступово, щодня) and agree gender and number.
- Transliterate proper names consistently according to the Glossary.
- Render English interjections, moans and non-verbal sounds (ngh, hnghr, mm, mmm, ah, oh, ugh, hnn, sigh) as natural Ukrainian interjections or a brief action description (Ох…, Ах…, Ух…, М-м…, Кхм…, Хм…; e.g. "... — він важко видихнув"), never as letter-by-letter Cyrillic transliterations like «нгх», «нґх», «хнгх».
- Translate action sounds in asterisks (*slurp*, *gulp*, *sniff*, *cough*, *slurping*) as natural Ukrainian sounds, never as transliterations; *slurp* must be *хлюп* (or *хлюпає* / *хлюпання* according to the sentence), never «сльоп», «сльопання», «шльоп» or «шльопання»; preserve asterisks and {i}…{/i} tags exactly.
- Translate explicit sexual vocabulary directly and concretely, keeping the original register: deepthroat/deepthroating -> заковтувати (член), глибоко брати в рот (never «глибоко приймати»); blow/suck -> смоктати, відсмоктувати; cum -> кінчати, сперма; cock/dick/shaft -> член; pussy/cunt -> кицька, піхва. Do not replace a concrete action with a vague or softened phrase («приймати тебе», «заклик», «зірватися», «вага» instead of «порція/залп»).
- Follow the glossary for names, gender and ти/ви.
Answer with JSON only: {"translations": {"0": "translation 1", "1": "translation 2"}}
Glossary:
"""

GENDER_SYSTEM = """- The player chooses their own pronouns at the start of the game, so a gendered word about the player must work for he/him, she/her and they/them. Write such a word as the tag {ukg=FORM_M|FORM_F|FORM_N} with three COMPLETE Ukrainian word forms of that same word in the order masculine|feminine|neuter, e.g. "Ти {ukg=пішов|пішла|пішло} додому.", "{ukg=міг|могла|могло}", "{ukg=впевнений|впевнена|впевнене}", "{ukg=збирався|збиралася|збиралося}". Put the tag exactly where that word stands; never wrap a whole phrase or a sentence.
- Never write English gender placeholders (masculine/feminine/neutral) inside {ukg=...}, slashes like "пішов/пішла/пішло", suffix stubs like {ukg=ла|ла|ло} or parenthesised endings like "пішов(-ла)". Every form inside {ukg=...} is a real Ukrainian word of at least 3 letters.
- Use {ukg=...} only for words about the player character, never for other characters: персонажі, співрозмовники, батьки та інші лишаються при своєму роді.
- Never dodge gendered forms about the player by switching to «ви» or plural; for the player use {ukg=FORM_M|FORM_F|FORM_N} with three real Ukrainian word forms.
- Never leave a slash alternative like "йшов/йшла/йшло", a parenthesised ending like "йшов(-ла)" or a suffix stub like {ukg=ла|ла|ло} instead of a full {ukg=...} tag.
- Prefer neutral phrasing when the sentence reads naturally without gender (present tense, infinitive, "тобі було страшно"), but never change the meaning to dodge a gendered word.
- All three forms must be the same word in the same grammatical person and tense.
"""


def system_prompt(cfg):
    extra = (cfg.get("system_extra") or "").strip()
    prompt = SYSTEM + (GENDER_SYSTEM if gender_enabled(cfg) else "")
    return prompt + ("\n" + extra if extra else "")


CACHE_FORMAT = 3  # Bump when the translation payload or validation contract changes.
PROMPT_SELECTION_VERSION = 5  # Bump when selective lore/glossary injection changes.
# v2: interpolation placeholder rules and the deterministic batch gate were added.
# v3: previous_uk retry rule added to SYSTEM.
# v4: context_after look-ahead rule added to SYSTEM.
# v5: shared translation bank: few-shot examples and exact-match reuse.
LORE_FILENAME = "lore.json"
NARRATION_SPEAKERS = frozenset({"narrator", ""})
CONTEXT_MARKER = "\nCurrent script file: "


def lore_path(cfg):
    """Return the lore.json path: cfg.lore, else lore.json next to glossary."""
    if not isinstance(cfg, dict):
        return None
    if cfg.get("lore"):
        return Path(cfg["lore"])
    glossary = cfg.get("glossary")
    if glossary:
        return Path(glossary).parent / LORE_FILENAME
    return None


def read_lore_text(cfg):
    """Return raw lore.json text, or None when the profile has no lore file."""
    path = lore_path(cfg)
    if path is None or not Path(path).is_file():
        return None
    return read_text(path)


def parse_lore(text, source="lore.json"):
    """Parse lore JSON, failing early on invalid content."""
    try:
        data = json.loads(text)
    except ValueError as e:
        die("%s: некоректний JSON (%s)" % (source, e))
    if not isinstance(data, dict):
        die("%s: очікується JSON-об'єкт" % source)
    return data


def load_lore(cfg):
    """Return the parsed lore dict or None (no lore file configured)."""
    text = read_lore_text(cfg)
    if text is None:
        return None
    return parse_lore(text, str(lore_path(cfg)))


FINGERPRINT_LABELS = {
    "format": "формат кешу",
    "system": "системний промпт",
    "glossary": "глосарій",
    "gender": "налаштування роду",
    "replaceable": "замінні слова (replaceable)",
    "llm": "LLM",
    "lore": "lore.json",
    "prompt_selection": "версія відбору контексту (prompt_selection)",
    "bank": "банк перекладів",
}


_BANK_DIGESTS = {}


def _bank_digest(cfg):
    """sha256[:16] of the bank file bytes; "" when the bank is absent/empty.

    Cached module-level by (path, mtime_ns, size) so repeated fingerprint
    computations (per file, per cache-status run) do not re-read the bank.
    """
    path = bank_path(cfg)
    if path is None:
        return ""
    try:
        stat = path.stat()
    except OSError:
        return ""
    marker = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _BANK_DIGESTS.get(marker)
    if cached is None:
        try:
            data = path.read_bytes()
        except OSError:
            return ""
        cached = hashlib.sha256(data).hexdigest()[:16] if data else ""
        _BANK_DIGESTS.clear()
        _BANK_DIGESTS[marker] = cached
    return cached


def fingerprint_inputs(cfg, glossary, lore=None):
    llm = cfg["llm"]
    inputs = {
        "format": CACHE_FORMAT,
        "system": system_prompt(cfg),
        "glossary": glossary,
        "gender": cfg.get("gender", {}),
        "replaceable": sorted(replaceable_tokens(cfg)),
        "llm": {
            "base_url": llm["base_url"].rstrip("/"),
            "model": llm["model"],
            "temperature": llm.get("temperature", 0.3),
            "json_schema": llm.get("json_schema", True),
            "extra_body": llm.get("extra_body", {}),
            **({"fallback_models": llm.get("fallback_models")
                or llm.get("fallback") or llm.get("models")}
               if (llm.get("fallback_models") or llm.get("fallback")
                   or llm.get("models")) else {}),
        },
    }
    inputs["bank"] = _bank_digest(cfg)
    if lore is not None:
        # Only selective-lore profiles get these extra inputs, so projects
        # without lore.json keep their existing cache fingerprints intact.
        inputs["lore"] = lore
        inputs["prompt_selection"] = PROMPT_SELECTION_VERSION
    return inputs


def cache_fingerprint(cfg, glossary, lore=None):
    inputs = fingerprint_inputs(cfg, glossary, lore)
    encoded = json.dumps(inputs, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def fingerprints_meta_path(cfg):
    """Return the sidecar with compact fingerprint inputs for cache diagnostics."""
    return Path(cfg["cache"]).parent / "fingerprints.json"


def _digest(text):
    data = text.encode("utf-8")
    return {"sha256": hashlib.sha256(data).hexdigest(), "len": len(data)}


def fingerprint_snapshot(inputs):
    """Compact JSON-safe copy of fingerprint inputs (no raw prompt/glossary/lore)."""
    snapshot = {}
    for key, value in inputs.items():
        if key in ("system", "glossary", "lore") and isinstance(value, str):
            snapshot[key] = _digest(value)
        else:
            snapshot[key] = value
    return snapshot


def load_fingerprints_meta(cfg):
    """Return {"fps": {fp: {...}}}; a missing or broken sidecar is empty."""
    path = fingerprints_meta_path(cfg)
    if not path.is_file():
        return {"fps": {}}
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        return {"fps": {}}
    if not isinstance(data, dict) or not isinstance(data.get("fps"), dict):
        return {"fps": {}}
    fps = {fp: row for fp, row in data["fps"].items()
           if isinstance(fp, str) and isinstance(row, dict)}
    return {"fps": fps}


def save_fingerprints_meta(cfg, meta):
    write_atomic(fingerprints_meta_path(cfg),
                 json.dumps(meta, ensure_ascii=False, sort_keys=True, indent=1) + "\n")


def remember_fingerprint(meta, fingerprint, inputs, rel):
    meta.setdefault("fps", {})[fingerprint] = {
        "file": rel,
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "inputs": fingerprint_snapshot(inputs),
    }


def _short_value(value):
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text if len(text) <= 40 else text[:39] + "…"


def describe_fingerprint_changes(old_inputs, new_inputs):
    """Return human-readable reasons why two fingerprint inputs differ."""
    old = fingerprint_snapshot(old_inputs)
    new = fingerprint_snapshot(new_inputs)
    reasons = []
    for key in sorted(set(old) | set(new)):
        label = FINGERPRINT_LABELS.get(key, key)
        if key not in old:
            reasons.append("%s: додано" % label)
            continue
        if key not in new:
            reasons.append("%s: прибрано" % label)
            continue
        before, after = old[key], new[key]
        if before == after:
            continue
        if key == "llm" and isinstance(before, dict) and isinstance(after, dict):
            for sub in sorted(set(before) | set(after)):
                if sub not in before:
                    reasons.append("llm.%s: додано" % sub)
                elif sub not in after:
                    reasons.append("llm.%s: прибрано" % sub)
                elif before[sub] != after[sub]:
                    reasons.append("llm.%s: %s → %s" % (
                        sub, _short_value(before[sub]), _short_value(after[sub])))
            continue
        if key in ("system", "glossary", "lore"):
            old_len = before.get("len") if isinstance(before, dict) else "?"
            new_len = after.get("len") if isinstance(after, dict) else "?"
            reasons.append("%s (%s → %s байт)" % (label, old_len, new_len))
        elif key in ("format", "prompt_selection") or not isinstance(before, (dict, list)):
            reasons.append("%s: %s → %s" % (label, _short_value(before), _short_value(after)))
        else:
            reasons.append(label)
    return reasons


def current_fingerprints(cfg, only=None):
    """Return [(rel, fingerprint, inputs)] for the tl files translate would process."""
    glossary = read_text(cfg["glossary"]) if Path(cfg["glossary"]).exists() else "{}"
    json.loads(glossary)  # fail early on a typo, like translate
    lore_text = read_lore_text(cfg)
    rows = []
    for _path, rel in tl_files(cfg, only):
        file_glossary = glossary + CONTEXT_MARKER + rel
        inputs = fingerprint_inputs(cfg, file_glossary, lore_text)
        rows.append((rel, cache_fingerprint(cfg, file_glossary, lore_text), inputs))
    return rows


def _reason_order(reasons):
    counts = {}
    for reason in reasons:
        counts[reason] = counts.get(reason, 0) + 1
    return sorted(counts, key=lambda reason: (-counts[reason], reason))


def cache_status(cfg, only=None):
    """Summarize cache validity and the reasons why cached rows no longer match."""
    cache_stats = {}
    cache = load_cache(cfg["cache"], cache_stats)
    meta = load_fingerprints_meta(cfg)["fps"]
    all_current = current_fingerprints(cfg)
    current_by_rel = {rel: (fp, inputs) for rel, fp, inputs in all_current}
    current_fps = {fp for _rel, fp, _inputs in all_current}
    counts = {}
    for fp, _key in cache:
        counts[fp] = counts.get(fp, 0) + 1
    masks = list(only or [])

    def in_scope(rel):
        return not masks or any(fnmatch.fnmatch(rel, g) for g in masks)

    def stale_reasons(fp, rel):
        row = meta.get(fp)
        if not isinstance(row, dict) or not isinstance(row.get("inputs"), dict):
            return ["немає метаданих fp (запис створено до збереження відбитків)"]
        if rel in current_by_rel:
            reasons = describe_fingerprint_changes(row["inputs"], current_by_rel[rel][1])
            if reasons:
                return reasons
        return ["файл відсутній у tl (видалено або перейменовано)"]

    entries = len(cache)
    current = stale = 0
    files = {}
    stale_fps = []
    all_reasons = []
    for fp in sorted(counts, key=lambda f: (-counts[f], f)):
        keys = counts[fp]
        row = meta.get(fp)
        rel = (row.get("file") if isinstance(row, dict) else None) or "?"
        if fp in current_fps:
            if in_scope(rel):
                current += keys
            continue
        if masks and (rel == "?" or not in_scope(rel)):
            continue
        if rel == "?":
            reasons = ["невідомий файл (немає метаданих)"]
        else:
            reasons = stale_reasons(fp, rel)
        stale += keys
        all_reasons.extend(reasons)
        entry = files.setdefault(rel, {"rel": rel, "keys": 0, "fps": 0, "reasons": []})
        entry["keys"] += keys
        entry["fps"] += 1
        for reason in reasons:
            if reason not in entry["reasons"]:
                entry["reasons"].append(reason)
        stale_fps.append({"file": rel, "fp": fp, "keys": keys,
                          "reason": "; ".join(reasons)})
    return {
        "entries": entries,
        "current": current,
        "stale": stale,
        "skipped": cache_stats.get("skipped", 0),
        "reasons": _reason_order(all_reasons),
        "files": [files[rel] for rel in sorted(files)],
        "stale_fps": sorted(stale_fps, key=lambda row: (row["file"], row["fp"])),
    }


def cmd_cache_status(cfg, args):
    status = cache_status(cfg, only=getattr(args, "only", None))
    if status["entries"] == 0:
        print("кеш: порожній")
    else:
        print("кеш: записів %d, поточних %d, застарілих %d"
              % (status["entries"], status["current"], status["stale"]))
        if status["stale"] and status["reasons"]:
            print("причина інвалідації: %s" % "; ".join(status["reasons"]))
    if status["skipped"]:
        print("кеш: пропущено пошкоджених рядків %d (JSON/UTF-8)" % status["skipped"])
    for row in status["files"]:
        suffix = ": %s" % "; ".join(row["reasons"]) if row["reasons"] else ""
        print("  %s: застарілих %d (fp %d)%s"
              % (row["rel"], row["keys"], row["fps"], suffix))
    if status["stale"] == 0:
        print("cache-status: застарілих немає")
    out = getattr(args, "out", None)
    if out:
        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
        writer.writerow(["file", "fp", "keys", "reason"])
        for row in status["stale_fps"]:
            writer.writerow([row["file"], row["fp"], row["keys"], row["reason"]])
        write_atomic(Path(out), buffer.getvalue())
        print("cache-status: застарілих записів %d (fp %d) → %s"
              % (status["stale"], len(status["stale_fps"]), out))


def _split_glossary_context(text):
    """Split appended "Current script file: rel" from the glossary JSON text."""
    if isinstance(text, str) and CONTEXT_MARKER in text:
        raw, rel = text.split(CONTEXT_MARKER, 1)
        return raw, rel.strip()
    return (text if isinstance(text, str) else ""), ""


def _glossary_json(text):
    raw, rel = _split_glossary_context(text)
    try:
        data = json.loads(raw)
    except Exception:
        data = {}
    return (data if isinstance(data, dict) else {}), rel


def _character_codes(key):
    return [part.strip() for part in str(key).split(",") if part.strip()]


def _text_has_phrase(text, phrase):
    if not phrase:
        return False
    pattern = r"(?<![\w])%s(?![\w])" % re.escape(phrase)
    return re.search(pattern, text, re.IGNORECASE) is not None


def _clean_field(value):
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _render_character(key, entry):
    if isinstance(entry, str):
        text = _clean_field(entry)
        return "- %s — %s" % (key, text) if text else None
    if not isinstance(entry, dict):
        return None
    name = _clean_field(entry.get("uk") or entry.get("name") or "")
    title = _clean_field(entry.get("title") or "")
    head = str(key)
    if name:
        head += " = " + name + ((" «%s»" % title) if title else "")
    fields = []
    for label, field in (("gender", "gender"), ("role", "role"),
                         ("relations", "relations"), ("address", "address_to"),
                         ("voice", "voice"), ("notes", "notes")):
        value = _clean_field(entry.get(field) or "")
        if value:
            fields.append("%s: %s" % (label, value))
    line = "- " + head
    if fields:
        line += " (" + "; ".join(fields) + ")"
    return line


def select_context(glossary_text, lore, payload):
    """Deterministically pick lore/glossary blocks relevant to one request payload."""
    glossary, rel = _glossary_json(glossary_text)
    lore = lore if isinstance(lore, dict) else {}
    payload = payload if isinstance(payload, dict) else {}
    rows = [row for row in (payload.get("lines") or []) if isinstance(row, dict)]
    context = [row for row in (payload.get("context") or []) if isinstance(row, dict)]
    speakers, texts, line_speakers = set(), [], []
    for row in rows + context:
        speaker = row.get("speaker")
        if isinstance(speaker, str) and speaker:
            speakers.add(speaker)
        en = row.get("en")
        if isinstance(en, str):
            texts.append(en)
    for row in rows:
        speaker = row.get("speaker")
        if not isinstance(speaker, str):
            speaker = ""
        line_speakers.append(speaker)
    joined = "\n".join(texts)

    characters = {}
    lore_chars = lore.get("characters")
    glossary_chars = glossary.get("characters")
    for source in (lore_chars if isinstance(lore_chars, dict) else {},
                   glossary_chars if isinstance(glossary_chars, dict) else {}):
        for key in sorted(source):
            if key in characters:
                continue
            if any(code in speakers for code in _character_codes(key)):
                characters[key] = source[key]

    terms = {}
    glossary_terms = glossary.get("terms")
    if isinstance(glossary_terms, dict):
        for key in sorted(glossary_terms):
            alternatives = [part for part in (p.strip() for p in str(key).split("/")) if part]
            if any(_text_has_phrase(joined, alt) for alt in alternatives):
                value = glossary_terms[key]
                if isinstance(value, str) and value.strip():
                    terms[key] = value.strip()

    need_narration = any(speaker in NARRATION_SPEAKERS for speaker in line_speakers)
    narration = lore.get("narration") or glossary.get("narration")
    story = lore.get("story") or glossary.get("story")
    files = lore.get("files")
    summary = ""
    if rel and isinstance(files, dict):
        entry = files.get(rel)
        if isinstance(entry, dict):
            summary = _clean_field(entry.get("summary") or "")
        elif isinstance(entry, str):
            summary = _clean_field(entry)
    player = glossary.get("player")
    if isinstance(player, dict):
        player = player.get("rule")
    style = glossary.get("style")
    address = glossary.get("address")
    context = {
        "rel": rel,
        "style": _clean_field(style) if isinstance(style, str) else "",
        "address": _clean_field(address) if isinstance(address, str) else "",
        "player": _clean_field(player) if isinstance(player, str) else "",
        "story": _clean_field(story) if isinstance(story, str) else "",
        "narration": (_clean_field(narration)
                      if isinstance(narration, str) and need_narration else ""),
        "summary": summary,
        "characters": characters,
        "terms": terms,
    }
    meta = {
        "rel": rel,
        "speakers": sorted(speakers),
        "characters": sorted(characters),
        "terms": sorted(terms),
        "narration": bool(context["narration"]),
        "summary": bool(summary),
    }
    return context, meta


def build_context_prompt(glossary_text, lore, payload):
    """Render the selected lore/glossary blocks as the prompt context text."""
    data, meta = select_context(glossary_text, lore, payload)
    parts = []
    for label, field in (("Style", "style"), ("Address", "address"),
                         ("Player", "player"), ("Story", "story")):
        if data[field]:
            parts.append("%s: %s" % (label, data[field]))
    if data["narration"]:
        parts.append("Narration rules: %s" % data["narration"])
    if data["summary"]:
        parts.append("Summary of %s: %s" % (data["rel"], data["summary"]))
    char_lines = [line for line in (_render_character(key, data["characters"][key])
                                    for key in sorted(data["characters"])) if line]
    if char_lines:
        parts.append("Characters in this batch:\n" + "\n".join(char_lines))
    term_lines = ["- %s → %s" % (key, " ".join(data["terms"][key].split()))
                  for key in sorted(data["terms"])]
    if term_lines:
        parts.append("Terms in this batch:\n" + "\n".join(term_lines))
    text = "\n".join(parts)
    if data["rel"]:
        text = (text + "\n" if text else "") + "Current script file: " + data["rel"]
    return text


def glossary_prompt(cfg, glossary, payload):
    """Return the glossary/lore context text; full glossary when no lore.json exists."""
    lore = load_lore(cfg)
    if lore is None:
        return glossary
    return build_context_prompt(glossary, lore, payload)


@functools.lru_cache(maxsize=128)
def speaker_genders(glossary):
    """Return {code: "m"|"f"} from speaker_gender in glossary JSON; otherwise {}."""
    try:
        json_part = glossary.split("\nCurrent script file:", 1)[0]
        data = json.loads(json_part)
        raw = data["speaker_gender"]
        if not isinstance(raw, dict):
            return {}
        genders = {}
        for gender in ("m", "f"):
            codes = raw.get(gender, [])
            if not isinstance(codes, list):
                return {}
            for code in codes:
                if not isinstance(code, str):
                    return {}
                genders[code] = gender
        return genders
    except Exception:
        return {}


SPEAKER_GENDER_RULE = (
    '\n\nSpeaker gender: each line has "gender": "m" (male) or "f" (female). '
    "First-person past tense, participles and predicate adjectives in the translation must match the speaker's gender "
    "(m: -в, був, сам, готовий; f: -ла, була, сама, готова). Other characters in the context do not override it."
)

INTERPOLATION_PREPOSITIONS = frozenset("""
    з із зі від до для без про на у в між поруч біля коло через після перед над під за при
    щодо завдяки всупереч попри серед близько навколо довкола
""".split())

# Declined pronoun/adjective forms that must not stand directly before an
# interpolation placeholder: they force case agreement with a variable noun.
INTERPOLATION_DECLENSIONS = frozenset("""
    твоєю своєю моєю нашою твою свою мою нашу власну твоїй своїй моїй нашій твоїм своїм
    моїм нашим твого свого мого нашого твоєї своєї моєї нашої твоїх своїх моїх наших
    твоїми своїми моїми нашими твоєму своєму моєму нашому
""".split())

# Nominative/plural forms that still force agreement and are always unsafe.
INTERPOLATION_EXTRA_DECLENSIONS = frozenset("мої твої свої наші ваші ці ті".split())

# Short declined pronoun/adjective forms (explicit set): they stay rejected
# even though the single-letter suffix rule below no longer covers «у/ю/і/ї»
# (that rule also hit verbs/nouns like «дякую», «бачу»).
INTERPOLATION_SHORT_DECLENSIONS = frozenset(
    "цю ця ці ту яку таку одну кожну іншу нашу вашу мою твою свою".split())

# Words that are safe directly before a [code] placeholder (adverbs,
# conjunctions, particles) even when they end in a declined-looking suffix.
INTERPOLATION_SAFE_WORDS = frozenset("""
    як це ось то і й та а але чи що хто коли поки мов наче немов ніби теж
    також навіть саме просто знову тут там зараз тепер вже ще дуже трохи
    зовсім добре погано так ні не
""".split())

# Case endings that mark a declined form before [code] (suffix rule, v2).
# Single/short endings («у», «ю», «і», «ї», «ам», «ям», «ові», «еві», «єві»)
# were dropped: they also hit verbs/nouns («дякую», «бачу»); the genuinely
# declined short forms live in INTERPOLATION_SHORT_DECLENSIONS instead.
INTERPOLATION_DANGEROUS_SUFFIXES = (
    "ою", "єю", "єю", "ої", "еї", "єї", "ого", "ього", "ому", "ьому",
    "им", "ім", "их", "іх", "ими", "іми", "ами", "ями",
    "шу", "жу", "чу",
)

# How many word tokens before a [code] placeholder the window scan covers;
# separators (dashes, commas, brackets, colons) between them are ignored and
# {…} tags are cut away, so «старшу — [persistent.da]» is caught as well.
INTERPOLATION_WINDOW_TOKENS = 3

# Declined relative pronouns right after a [code] placeholder (comma or any
# separator): they force case agreement with the placeholder's nominative.
INTERPOLATION_RELATIVE_AFTER = frozenset("""
    яку який якого якій якою яких
""".split())


def _interpolation_map(glossary):
    """Return the glossary "interpolations" dict; {} when absent or malformed."""
    data, _rel = _glossary_json(glossary)
    raw = data.get("interpolations")
    return raw if isinstance(raw, dict) else {}


def interpolation_rules(glossary, payload):
    """Return a prompt rule for [code] placeholders actually present in payload.

    Only codes from glossary "interpolations" that really occur in this batch
    (as "[code]" in a line's "en" or in its "vars" mapping) get a rule; other
    placeholders stay silent so the prompt does not grow with the whole glossary.
    """
    interp = _interpolation_map(glossary)
    if not interp:
        return ""
    texts = []
    rows = (payload.get("lines") or []) if isinstance(payload, dict) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        en = row.get("en")
        if isinstance(en, str):
            texts.append(en)
        variables = row.get("vars")
        if isinstance(variables, dict):
            texts.extend(str(value) for value in variables.values())
    joined = "\n".join(texts)
    codes = [str(code) for code in sorted(interp) if "[" + str(code) + "]" in joined]
    if not codes:
        return ""
    sample = codes[0]
    lines = ["\n\nInterpolation placeholders in this batch: "
             + ", ".join("[%s]" % code for code in codes) + "."]
    for code in codes:
        entry = interp[code]
        uk = ""
        if isinstance(entry, dict):
            uk = str(entry.get("uk") or "").strip()
        elif isinstance(entry, str):
            uk = entry.strip()
        if uk:
            lines.append("- [%s] = «%s»: keep the placeholder as an unchanged Ukrainian noun phrase."
                         % (code, uk))
    lines.append("- Keep each placeholder an uninflected noun: never place a declined pronoun or "
                 "adjective (e.g. «твоєю [%s]», «власну [%s]») or a case-governing preposition "
                 "(e.g. «з [%s]», «для [%s]») directly before it." % (sample, sample, sample, sample))
    lines.append("- Because the placeholder expands to a nominative noun (e.g. «дочка», «мати», "
                 "«батько»), never use it as a direct object of a verb (e.g. «відвідати [%s]») and "
                 "never after a possessive or preposition: for oblique cases use a pronoun "
                 "(«її/його/їх») or rewrite so the placeholder is the nominative subject of its "
                 "own clause." % sample)
    lines.append("- If the grammar does not fit, rewrite the sentence so the placeholder stands "
                 "alone as a nominative subject or in a separate clause.")
    return "\n".join(lines)


class _ModelFailure(Exception):
    """A request failed for one configured model; ask_llm may try a fallback."""


def llm_model_chain(llm):
    """Return [primary_model, *fallback_models] as independent llm dicts.

    A fallback entry is either a model id string (inherits the primary
    endpoint/settings) or a dict merged over the primary settings, so a
    fallback may also point to another server, key or generation options.
    """
    primary = {key: value for key, value in llm.items()
               if key not in ("fallback_models", "fallback", "models")}
    raw = llm.get("fallback_models")
    if raw is None:
        raw = llm.get("fallback")
    if raw is None:
        raw = llm.get("models")
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raw = []
    chain, seen = [], set()

    def signature(item):
        fields = ("base_url", "model", "api_key", "api_key_env",
                  "temperature", "json_schema", "extra_body")
        return json.dumps({key: item.get(key) for key in fields},
                          sort_keys=True, ensure_ascii=False, default=str)

    marker = signature(primary)
    seen.add(marker)
    chain.append(primary)
    for entry in raw:
        if isinstance(entry, str) and entry.strip():
            candidate = dict(primary)
            candidate["model"] = entry.strip()
        elif (isinstance(entry, dict)
              and isinstance(entry.get("model"), str) and entry["model"].strip()):
            candidate = dict(primary)
            candidate.update(entry)
        else:
            continue
        marker = signature(candidate)
        if marker in seen:
            continue
        seen.add(marker)
        chain.append(candidate)
    return chain


def _translations_mapping(rows, ids):
    """Return {id: uk} from the ordered string array or an older row format."""
    if isinstance(rows, list) and all(isinstance(v, str) for v in rows):
        if len(rows) != len(ids):
            raise ValueError("кількість рядків не збігається")
        return dict(zip(ids, rows))
    if isinstance(rows, list) and all(
            isinstance(r, dict) and "id" in r and "uk" in r for r in rows):
        got = {str(r["id"]): r["uk"] for r in rows}
    elif isinstance(rows, dict):
        got = {str(k): v for k, v in rows.items()}
    else:
        raise ValueError("кількість або id рядків не збігаються")
    if len(got) != len(ids) or set(got) != set(ids) or not all(
            isinstance(v, str) for v in got.values()):
        raise ValueError("кількість або id рядків не збігаються")
    return got


def format_stats_line(model, lines, seconds, usage, tries=1):
    """Return one compact measurement line per LLM request."""
    usage = usage if isinstance(usage, dict) else {}
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    parts = ["LLM %s:" % model, "рядків %d" % lines, "%.1f с" % seconds]
    if isinstance(prompt, int) and prompt > 0:
        parts.append("prompt %d" % prompt)
    if isinstance(completion, int) and completion > 0:
        parts.append("completion %d" % completion)
        if seconds > 0:
            parts.append("%.1f ток/с" % (completion / seconds))
    if tries > 1:
        parts.append("спроб %d" % tries)
    return " ".join(parts)


def _ask_llm_model(cfg, llm, payload, ids, schema, system_content, user_content,
                   temperature=None, reasoning_effort=None, parse_result=None,
                   max_tokens=None):
    """Make one model request with transport/rate-limit retries.

    Raises _ModelFailure for a terminal transport failure of this model;
    malformed model output raises ValueError/KeyError/TypeError/IndexError so
    the caller can preserve the old validation path. ``temperature`` overrides
    ``llm.temperature`` for this single request (e.g. higher retry temperature).
    ``reasoning_effort`` (when not None) overrides ``extra_body`` top-level for
    this single request without mutating ``extra_body`` in the config.
    ``parse_result`` (optional) replaces the default {"translations": …}
    parsing: called with the extracted JSON object and the ids, it returns the
    result mapping (e.g. the quality-loop judge uses the compact verdicts
    parser). Default behaviour is unchanged. ``max_tokens`` (when truthy)
    overrides ``body["max_tokens"]`` for this single request only (the
    config's ``extra_body`` is not mutated and the fingerprint is unchanged).
    """
    global _last_request
    if temperature is None:
        temperature = llm.get("temperature", 0.3)
    body = {"model": llm["model"], "temperature": temperature,
            "messages": [{"role": "system", "content": system_content},
                         {"role": "user", "content": user_content}]}
    if llm.get("json_schema", True):
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "t", "strict": True, "schema": schema}}
    body.update(llm.get("extra_body", {}))
    if reasoning_effort is not None:
        # Retry-level override: wins over extra_body without mutating it.
        body["reasoning_effort"] = reasoning_effort
    if max_tokens:
        # Per-request override (e.g. the quality editor needs more tokens than
        # the configured extra_body.max_tokens); cfg stays untouched.
        body["max_tokens"] = int(max_tokens)
    key = llm.get("api_key")
    env_name = llm.get("api_key_env")
    if not key and env_name:
        key = os.environ.get(env_name, "").strip()
        if not key:
            raise _ModelFailure("немає API-ключа у змінній середовища %s" % env_name)
    if not key:
        key = "none"
    req = urllib.request.Request(llm["base_url"].rstrip("/") + "/chat/completions",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + key})
    local = re.match(r"https?://(localhost|127\.)", llm["base_url"])
    opener = urllib.request.build_opener(*([urllib.request.ProxyHandler({})] if local else []))
    attempts = max(1, int(cfg.get("retries", 3)))
    rate_retries = max(0, int(llm.get("rate_limit_retries", 8)))
    rate_limit_wait = float(llm.get("rate_limit_wait", RATE_LIMIT_WAIT))
    min_gap = max(0.0, float(llm.get("min_interval_seconds", 0) or 0))
    attempt = 0
    tries = 0
    content = None
    usage = {}
    started = time.monotonic()
    while attempt < attempts:
        tries += 1
        now = time.monotonic()
        if min_gap > 0:
            delay = min_gap - (now - _last_request)
            if delay > 0:
                time.sleep(delay)
                now += delay
        _last_request = now
        try:
            with opener.open(req, timeout=llm.get("timeout", 600)) as r:
                data = json.load(r)
            content = data["choices"][0]["message"]["content"]
            usage = data.get("usage") if isinstance(data, dict) else {}
            break
        except urllib.error.HTTPError as e:
            body_text = e.read().decode("utf-8", "replace")[:4000]
            detail = body_text[:300]
            if e.code == 429 and re.search(r"per\s*day", body_text, re.IGNORECASE):
                raise _ModelFailure("денна квота API вичерпана (модель %s): %s"
                                    % (llm["model"], detail[:200]))
            if e.code == 429 and rate_retries > 0:
                rate_retries -= 1
                headers = getattr(e, "headers", None)
                retry_after = headers.get("Retry-After") if headers is not None else None
                try:
                    wait = float(retry_after)
                except (TypeError, ValueError):
                    wait = rate_limit_wait
                print("Ліміт API (429): пауза %ds, спроба %d/%d" %
                      (wait, attempt + 1, attempts), flush=True)
                time.sleep(wait)
                continue
            if not 500 <= e.code < 600 or attempt + 1 == attempts:
                raise _ModelFailure(
                    "LLM відповіла %s після %d спроб: %s "
                    "(якщо не підтримує json_schema, поставте \"json_schema\": false)"
                    % (e.code, attempt + 1, detail))
        except (urllib.error.URLError, OSError, http.client.IncompleteRead) as e:
            if attempt + 1 == attempts:
                raise _ModelFailure(
                    "LLM недоступна після %d спроб: %s. Прогрес збережено, запустіть ще раз."
                    % (attempt + 1, e))
        time.sleep(min(2 ** attempt, 30))
        attempt += 1
    content = re.sub(r"(?s)<think>.*?</think>", "", content or "")
    start, end = content.find("{"), content.rfind("}")
    data = json.loads(content[start:end + 1])
    if parse_result is not None:
        got = parse_result(data, ids)
    else:
        got = _translations_mapping(data["translations"], ids)
    print(format_stats_line(llm["model"], len(ids), time.monotonic() - started,
                            usage, tries), flush=True)
    return got


def ask_llm(cfg, glossary, payload, temperature=None, reasoning_effort=None,
            extra_system=""):
    llm = cfg["llm"]
    ids = [x["id"] for x in payload["lines"]]
    # Object keyed by the exact line ids ("0".."N-1"): the same anti-shift
    # contract as the QA judge's "verdicts" object. A shifted, missing or extra
    # key fails the response grammar, and _translations_mapping rejects it too.
    schema = {"type": "object", "required": ["translations"], "additionalProperties": False,
              "properties": {"translations": {
                  "type": "object", "required": list(ids), "additionalProperties": False,
                  "properties": {line_id: {"type": "string"} for line_id in ids}}}}
    speaker_rule = SPEAKER_GENDER_RULE if speaker_genders(glossary) else ""
    interpolation_rule = interpolation_rules(glossary, payload)
    context_text = glossary_prompt(cfg, glossary, payload)
    # extra_system (bank few-shot examples) goes strictly last so the static
    # prompt prefix stays cacheable; "" keeps the old byte-identical content.
    system_content = (system_prompt(cfg) + context_text + speaker_rule
                      + interpolation_rule + extra_system)
    user_content = json.dumps(payload, ensure_ascii=False)
    chain = llm_model_chain(llm)
    model_kwargs = {}
    if reasoning_effort is not None:
        model_kwargs["reasoning_effort"] = reasoning_effort
    for index, model_cfg in enumerate(chain):
        next_model = chain[index + 1]["model"] if index + 1 < len(chain) else None
        try:
            return _ask_llm_model(cfg, model_cfg, payload, ids, schema,
                                  system_content, user_content,
                                  temperature=temperature, **model_kwargs)
        except _ModelFailure as exc:
            if next_model is not None:
                print("LLM %s: %s; fallback -> %s"
                      % (model_cfg.get("model"), _clean_note(exc), next_model), flush=True)
                continue
            die(str(exc))
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            if next_model is not None:
                print("LLM %s: некоректна відповідь (%s); fallback -> %s"
                      % (model_cfg.get("model"), _clean_note(exc), next_model), flush=True)
                continue
            raise
    die("LLM недоступна")


def _clean_note(value):
    return str(value).replace("\r", " ").replace("\n", " ")[:180]


def _add_literal_note(notes, key, note):
    """Keep a literal-request diagnostic without hiding an existing note."""
    note = _clean_note(note)
    if key not in notes:
        notes[key] = note
    elif note not in notes[key]:
        notes[key] = _clean_note(notes[key] + "; " + note)


def _literal_response_mapping(response, contents):
    """Validate the short literal request and return original -> Ukrainian."""
    ids = [str(i) for i in range(len(contents))]
    if isinstance(response, dict) and "translations" in response:
        response = response["translations"]
    if isinstance(response, list):
        if len(response) != len(contents):
            raise ValueError("кількість перекладів літералів не збігається")
        mapped = {}
        for row in response:
            if not isinstance(row, dict) or "id" not in row or "uk" not in row:
                raise ValueError("некоректна відповідь для літералів")
            mapped[str(row["id"])] = row["uk"]
        if len(mapped) != len(ids) or set(mapped) != set(ids):
            raise ValueError("id літералів не збігаються")
        response = mapped
    if not isinstance(response, dict):
        raise ValueError("відповідь для літералів має бути об'єктом")
    if set(response) == set(ids) and all(isinstance(response[key], str) for key in ids):
        values = [response[key] for key in ids]
    elif set(response) == set(contents) and all(isinstance(response[key], str) for key in contents):
        values = [response[key] for key in contents]
    else:
        raise ValueError("id або типи перекладів літералів не збігаються")
    if any(not value.strip() for value in values):
        raise ValueError("порожній переклад літерала")
    return dict(zip(contents, values))


_LITERAL_CACHE = {}


def _prepare_expression_literals(cfg, glossary, batch):
    """Translate unique VAR-literal contents once for a batch.

    The main request still receives protected Ren'Py tokens.  A separate
    request is used only for string contents inside those tokens; conditional
    text tags never enter this path because they are TAG, not VAR, tokens.
    """
    records, contents, seen = [], [], set()
    for it in batch:
        _masked, tokens = protect(it.source)
        for placeholder, token in tokens:
            if not placeholder.startswith("[[VAR"):
                continue
            literals = expression_literals(token)
            if not literals:
                continue
            values = [entry[3] for entry in literals]
            records.append((id(it), placeholder, token, values))
            for value in values:
                if value not in seen:
                    seen.add(value)
                    contents.append(value)
    if not records:
        return {}, {}
    cache_scope = (cfg.get("llm", {}).get("model"), _digest(glossary)["sha256"])
    mapping = {value: _LITERAL_CACHE[(cache_scope, value)] for value in contents
               if (cache_scope, value) in _LITERAL_CACHE}
    contents = [value for value in contents if value not in mapping]
    if contents:
        payload = {
            "expression_literals": True,
            "lines": [{"id": str(i), "en": value} for i, value in enumerate(contents)],
        }
        try:
            response = ask_llm(cfg, glossary, payload)
            fresh = _literal_response_mapping(response, contents)
        except (ValueError, KeyError, TypeError, IndexError) as e:
            note = "переклад літералів виразу не вдався: %s" % _clean_note(e)
            return {}, {item_id: note for item_id, _ph, _token, _values in records}
        # Only validated answers are cached; a failed request is never stored.
        for value, uk in fresh.items():
            _LITERAL_CACHE[(cache_scope, value)] = uk
        mapping.update(fresh)
    replacements, errors = {}, {}
    for item_id, placeholder, token, values in records:
        try:
            missing = [value for value in values if value not in mapping]
            if missing:
                raise ValueError("відсутній переклад літерала: %s" % missing[0])
            replacements[(item_id, placeholder)] = replace_expression_literals(token, mapping)
        except (KeyError, TypeError, ValueError) as e:
            errors[item_id] = "переклад літералів виразу не вдався: %s" % _clean_note(e)
    return replacements, errors


MIXED_SCRIPT_TOKEN_RE = re.compile(r"[0-9A-Za-zА-Яа-яЁёІіЇїЄєҐґ'’]+")
LATIN_LETTER_RE = re.compile(r"[A-Za-z]")
CYRILLIC_LETTER_RE = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ]")


def _interp_classify_word(word):
    """Classify a word token before a placeholder; None when it is safe.

    Prepositions and declined pronoun/adjective forms force case agreement
    with the variable noun; safe particles/adverbs pass. Infinitives are no
    longer rejected («відвідати [persistent.da] — вона старша» is fine: the
    placeholder may start a new clause).
    """
    if word in INTERPOLATION_PREPOSITIONS:
        return "preposition"
    if (word in INTERPOLATION_DECLENSIONS
          or word in INTERPOLATION_EXTRA_DECLENSIONS
          or word in INTERPOLATION_SHORT_DECLENSIONS):
        return "declined pronoun/adjective"
    if (word not in INTERPOLATION_SAFE_WORDS
          and word.endswith(INTERPOLATION_DANGEROUS_SUFFIXES)):
        return "declined pronoun/adjective"
    return None


_INTERP_KIND_UK = {
    "preposition": "прийменник",
    "declined pronoun/adjective": "відмінюваний займенник/прикметник",
}

_INTERP_WORD_RE = re.compile(r"[0-9A-Za-zА-Яа-яЁёІіЇїЄєҐґ']+")
_INTERP_PUNCT = "'’«»„“\".,;:!?…—–-"


def _interp_strip_markup(text):
    """Cut Ren'Py tags {...} and other [placeholders] so only words remain."""
    text = re.sub(r"\{[^{}]*\}", " ", text)
    return re.sub(r"\[[^\[\]]*\]", " ", text)


def _interp_pre_window_errors(uk, start, ph):
    """Declined word within INTERPOLATION_WINDOW_TOKENS tokens before ph.

    Separators (dashes, commas, brackets, colons) are ignored and tags are
    cut away, so «старшу — [persistent.da]» is caught too. The token directly
    before the placeholder keeps the historical English message; words further
    back get the compact «плейсхолдер …» message.
    """
    words = _INTERP_WORD_RE.findall(_interp_strip_markup(uk[:start]))
    errors = []
    last = len(words)
    for depth in range(1, INTERPOLATION_WINDOW_TOKENS + 1):
        index = last - depth
        if index < 0:
            break
        word = words[index].strip(_INTERP_PUNCT).casefold()
        if not word:
            continue
        kind = _interp_classify_word(word)
        if not kind:
            continue
        if depth == 1:
            errors.append(
                "плейсхолдер %s: відмінюване слово перед «%s» (%s) — %s must stay an "
                "uninflected noun: remove «%s» so %s stands alone as a nominative subject "
                "or in a separate clause." % (ph, word, kind, ph, ph, ph))
        else:
            errors.append(
                "плейсхолдер %s: відмінюване слово перед «%s» (%s) — ризик узгодження "
                "відмінка; перепиши так, щоб %s стояв без узгоджувальних форм"
                % (ph, word, _INTERP_KIND_UK.get(kind, kind), ph))
    return errors


def _interp_post_errors(uk, end, ph):
    """Declined relative pronoun right after ph (comma or any separator)."""
    words = _INTERP_WORD_RE.findall(_interp_strip_markup(uk[end:]))
    if not words:
        return []
    first = words[0].strip(_INTERP_PUNCT).casefold()
    if first in INTERPOLATION_RELATIVE_AFTER:
        return ["плейсхолдер %s: відмінюване слово після «%s» — ризик "
                "розузгодження з номінативом плейсхолдера" % (ph, first)]
    if first == "що" and len(words) > 1:
        second = words[1].strip(_INTERP_PUNCT).casefold()
        if second in ("його", "її"):
            return ["плейсхолдер %s: відмінюване слово після «що %s» — ризик "
                    "розузгодження з номінативом плейсхолдера" % (ph, second)]
    return []


def _interpolation_context_errors(source, uk, interp):
    """Reject declined words around a [code] placeholder.

    Before: a preposition or a declined pronoun/adjective within
    INTERPOLATION_WINDOW_TOKENS word tokens (separators ignored, tags cut
    away), because it forces case agreement with the variable noun. After:
    a declined relative pronoun (яку/який/…, «що » + його/її) right after the
    placeholder, which risks disagreeing with its nominative.
    """
    errors = []
    for code in sorted(interp):
        ph = "[" + str(code) + "]"
        if ph not in source or ph not in uk:
            continue
        for match in re.finditer(re.escape(ph), uk):
            errors.extend(_interp_pre_window_errors(uk, match.start(), ph))
            errors.extend(_interp_post_errors(uk, match.end(), ph))
    return errors


def _forbidden_uk_errors(glossary, source, uk):
    """Apply glossary forbidden_uk rules; malformed regexes are skipped silently."""
    data, _rel = _glossary_json(glossary)
    rules = data.get("forbidden_uk")
    errors = []
    if not isinstance(rules, list):
        return errors
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        en_pat = str(rule.get("en") or "")
        uk_pat = str(rule.get("uk") or "")
        note = str(rule.get("note") or "").strip()
        try:
            en_re = re.compile(en_pat, re.IGNORECASE) if en_pat else None
            uk_re = re.compile(uk_pat, re.IGNORECASE) if uk_pat else None
        except re.error:
            continue
        if en_re is not None and not en_re.search(source):
            continue
        if uk_re is not None and not uk_re.search(uk):
            continue
        errors.append(note or ("Forbidden translation: source matches %r but the Ukrainian "
                               "matches forbidden pattern %r; rewrite the phrase."
                               % (en_pat or "*", uk_pat or "*")))
    return errors


def _speaker_gender_errors(it, uk, glossary):
    """Deterministic speaker-gender agreement check via the QA scanner."""
    genders = speaker_genders(glossary)
    if not genders.get(it.speaker):
        return []
    from qa.qa_scan import speaker_gender_details  # lazy: avoid an import cycle
    return ["Speaker gender mismatch: %s" % detail
            for detail in speaker_gender_details(
                {"speaker": it.speaker, "uk": uk}, genders)]


INFORMAL_PLAYER_ADDRESS = frozenset(("informal", "ти", "ty"))


def _player_address_errors(it, uk, glossary):
    """Formal «ви» to the player in narration when glossary.player_address is informal.

    Active only for narrator lines whose English source uses a singular «you»
    (parser.player_formal already skips plural/compound addresses).  Values
    "informal"/"ти"/"ty" (case-insensitive) enable the check; anything else,
    including an empty or missing value, disables it.
    """
    data, _rel = _glossary_json(glossary)
    raw = data.get("player_address")
    if not isinstance(raw, str) or raw.strip().casefold() not in INFORMAL_PLAYER_ADDRESS:
        return []
    from .parser import player_formal  # lazy: avoid an import cycle
    word = player_formal(uk, it.source, it.speaker)
    if not word:
        return []
    return ["Narrator addresses the player with formal «%s», but glossary.player_address "
            "is informal (use «ти»/«тебе»/«твій»; rewrite in informal address)." % word]


ADDRESS_PLURAL_EXTRA_RE = re.compile(
    r"\b(?:each\s+other|one\s+another|between\s+you|both\s+of\s+you|"
    r"two\s+of\s+you|all\s+of\s+you|you\s+two|you\s+all|you\s+guys|"
    r"you\s+people|you\s+(?:and\s+\w+|\w+\s+and\s+you))\b")


def _address_informal_errors(it, uk, glossary):
    """Formal «ви» from a speaker listed in glossary.address_informal_speakers.

    The glossary key is a list of speaker codes (case-insensitive) who must
    address insiders informally («ти»/«тебе»/«тобі»/«твій»).  The check mirrors
    parser.player_formal: it only fires when the English source uses a singular
    «you» and carries no plural cues (you two/guys, each other, between you,
    you and X, ...).  A missing, empty or non-list value disables the gate.
    """
    data, _rel = _glossary_json(glossary)
    raw = data.get("address_informal_speakers")
    if not isinstance(raw, list) or not raw:
        return []
    speakers = {str(item).strip().casefold() for item in raw
                if isinstance(item, str) and item.strip()}
    speaker = (it.speaker or "").strip()
    if not speaker or speaker.casefold() == "narrator":
        return []
    if speaker.casefold() not in speakers:
        return []
    from .parser import FORMAL_PLAYER, FORMAL_PLURAL, FORMAL_YOU, VAR_PLACEHOLDER
    folded = VAR_PLACEHOLDER.sub("var", it.source.casefold())
    if not FORMAL_YOU.search(folded):
        return []
    if FORMAL_PLURAL.search(folded) or ADDRESS_PLURAL_EXTRA_RE.search(folded):
        return []
    plain = re.sub(r"\{[^{}]*\}", " ", uk)
    match = FORMAL_PLAYER.search(plain.casefold())
    if not match:
        return []
    return ["Speaker '%s' addresses an insider with formal «%s», but "
            "glossary.address_informal_speakers requires informal "
            "«ти»/«тебе»/«твій»; rewrite the line in informal address."
            % (it.speaker, match.group(0))]


def _mixed_script_errors(uk):
    """Flag tokens mixing Cyrillic and Latin letters (e.g. «цвіtе», «слurp»)."""
    errors, seen = [], set()
    text = ESCAPE_SEQ_RE.sub(" ", uk)
    for token in MIXED_SCRIPT_TOKEN_RE.findall(text):
        if token in seen:
            continue
        if LATIN_LETTER_RE.search(token) and CYRILLIC_LETTER_RE.search(token):
            seen.add(token)
            errors.append("Mixed-script token «%s»: Cyrillic and Latin letters in one word; "
                          "write the whole word in Ukrainian script." % token)
    return errors


ESCAPE_SEQ_RE = re.compile(r"\\.", re.S)
LATIN_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
RENPY_TAG_STRIP_RE = re.compile(r"\{[^{}]*\}")
BRACKET_PLACEHOLDER_RE = re.compile(r"\[[^\[\]]*\]")
# Curated list of the most frequent English words: a Latin token from this
# list left in the translation is an untranslated remnant even when the same
# word occurs in the source («right?», «name», «Beautiful», «GOLD», «YOUR
# QUEEN», ...).  URLs and Ren'Py link tags ({a=...}...{/a}, caption included)
# are cut from the visible text before the latin gate scans it.
ENGLISH_COMMON_WORDS = frozenset("""
the and you your are is was were not for with this that but have has had from
they she her his him them their what when where who why how all any can could
will would should must may might do does did get got go going come came know
think want need like just now then here there more most very too also only
some something nothing anything everything someone anyone no yes okay please
sorry thank thanks hello hey oh yeah right left well good bad better best big
small little new old first last long short hard easy beautiful pretty nice
love hate man woman girl boy people house home friend friends mother mom
father dad sister brother wife husband daughter son master queen king lord
lady name day night time year years world life death blood water food money
gold work play give take make made say said tell told ask asked look see saw
seen watch help keep let put run walk talk speak call called wait stop start
open close feel felt find found leave left turn hand hands eyes eye head face
body heart mind way thing things part place room door back light dark fire
gun kill dead die alive live fight stand sit down out off over under again
before after because while until still even ever never always sometimes maybe
perhaps really quite enough another other others each every both few many
much such same different own sure fine alright ready wrong true false me my
we he us to in on of at by or as if so up be am an
""".split())
URL_STRIP_RE = re.compile(r"https?://\S+")
LINK_TAG_STRIP_RE = re.compile(r"\{a=[^{}]*\}.*?\{/a\}", re.S)


def _strip_tags_and_placeholders(text):
    """Drop Ren'Py tags {...} and [..]/[[..]] placeholders from visible text."""
    text = RENPY_TAG_STRIP_RE.sub(" ", text)
    text = ESCAPE_SEQ_RE.sub(" ", text)
    text = BRACKET_PLACEHOLDER_RE.sub(" ", text)
    return BRACKET_PLACEHOLDER_RE.sub(" ", text)  # nested [[VAR_n]] outer brackets


def _do_not_translate_terms(glossary):
    """Lower-case do_not_translate terms from a JSON glossary text (if any)."""
    if not glossary:
        return frozenset()
    data, _rel = _glossary_json(glossary)
    raw = data.get("do_not_translate")
    if not isinstance(raw, list):
        return frozenset()
    terms = set()
    for entry in raw:
        if isinstance(entry, dict):
            term = str(entry.get("term") or "").strip()
        elif isinstance(entry, str):
            term = entry.strip()
        else:
            continue
        if term:
            terms.add(term.lower())
    return frozenset(terms)


def _latin_garbage_errors(source, uk, glossary=None):
    """Flag Latin/service tokens that were left untranslated.

    Tags {...}, placeholders [..], bare URLs and Ren'Py link tags
    {a=...}...{/a} (caption included) are cut before scanning.  One-letter
    tokens are skipped.  A longer token is rejected when its lower-case form
    is absent from the lower-case source, or when it is a common English word
    from ENGLISH_COMMON_WORDS («Ti», «name», «Beautiful», «YOUR QUEEN», ...).
    Glossary do_not_translate terms (EPB, DX, Gymnopédie, ...) are always
    accepted.
    """
    visible = LINK_TAG_STRIP_RE.sub(" ", uk or "")
    visible = URL_STRIP_RE.sub(" ", visible)
    visible = _strip_tags_and_placeholders(visible)
    source_lower = source.lower()
    allowed = _do_not_translate_terms(glossary)
    errors, seen = [], set()
    for match in LATIN_TOKEN_RE.finditer(visible):
        token = match.group(0)
        if len(token) < 2:
            continue
        low = token.lower()
        if low in seen:
            continue
        seen.add(low)
        if low in allowed or (low in source_lower
                              and low not in ENGLISH_COMMON_WORDS):
            continue
        if low in ENGLISH_COMMON_WORDS:
            errors.append("Latin/garbage token «%s» is an untranslated English "
                          "word; translate it into Ukrainian." % token)
        else:
            errors.append("Latin/garbage token «%s» is not in the English source; "
                          "translate it into Ukrainian or remove it." % token)
    return errors


def _spellcheck_errors(uk, cfg, glossary=None):
    """Flag words absent from the Ukrainian hunspell dictionary (optional)."""
    from .spellcheck import spellcheck_errors  # lazy: optional spylls import
    return spellcheck_errors(uk, cfg, glossary)


# Capturing group around the alternation: re.split keeps the matched tags/
# placeholders in the result when the pattern captures them.
HYGIENE_SPLIT_RE = re.compile(r"(\{[^{}]*\}|\[(?:[^\[\]]|\[[^\[\]]*\])*\])")


def hygiene_text(uk):
    """Deterministically collapse stray whitespace outside tags/placeholders.

    Multiple spaces/tabs collapse to one space; spaces directly before
    , . ! ? ; : and spaces just inside parentheses are removed.  Contents of
    Ren'Py tags {...} and placeholders [...] are never touched and escaped
    \n sequences stay intact.
    """
    if not isinstance(uk, str) or not uk:
        return uk if isinstance(uk, str) else ""
    parts = HYGIENE_SPLIT_RE.split(uk)
    out = []
    for index, part in enumerate(parts):
        if index % 2 == 1:
            out.append(part)  # protected tag/placeholder: unchanged
            continue
        part = re.sub(r"[ \t]{2,}", " ", part)
        part = re.sub(r"[ \t]+(?=[,.;:!?])", "", part)
        part = re.sub(r"\([ \t]+", "(", part)
        part = re.sub(r"[ \t]+\)", ")", part)
        out.append(part)
    return "".join(out)


def _visible_length(text):
    """Length of text without Ren'Py tags {...}; shared by length checks."""
    return len(RENPY_TAG_STRIP_RE.sub("", text or ""))


def _line_char_limit(cfg, rel, source):
    """First matching max_line_chars_rules entry wins; else the global limit.

    Every configured condition of a rule must hold (AND): "file" matches the
    current tl file (full relative path or bare name), "contains" must occur
    in the English source (case-insensitive).  A rule without a valid integer
    "max" is skipped.
    """
    rules = cfg.get("max_line_chars_rules") if isinstance(cfg, dict) else None
    if isinstance(rules, list):
        rel_norm = (rel or "").replace("\\", "/")
        base = rel_norm.rsplit("/", 1)[-1]
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            mask = rule.get("file")
            if mask and not (fnmatch.fnmatch(rel_norm, str(mask))
                             or fnmatch.fnmatch(base, str(mask))):
                continue
            contains = rule.get("contains")
            if contains and str(contains).lower() not in (source or "").lower():
                continue
            limit = rule.get("max")
            if isinstance(limit, bool) or not isinstance(limit, int):
                continue
            return limit
    return cfg.get("max_line_chars", 0) if isinstance(cfg, dict) else 0


def _max_line_chars_errors(uk, cfg, rel="", source=""):
    """Enforce the effective per-line length limit on visible text."""
    limit = _line_char_limit(cfg, rel, source)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return []
    visible = RENPY_TAG_STRIP_RE.sub("", uk)
    if len(visible) <= limit:
        return []
    return ["Line too long for the dialogue window: %d visible characters exceed the limit %d; "
            "shorten the translation." % (len(visible), limit)]


SOURCE_LETTER_RE = re.compile(r"[A-Za-zА-Яа-яЁёІіЇїЄєҐґ]")


def _has_source_letters(source):
    """True when the source contains letters outside tags/placeholders."""
    plain = HYGIENE_SPLIT_RE.sub("", source or "")
    return bool(SOURCE_LETTER_RE.search(plain))


def _empty_or_unchanged_errors(it, uk):
    """Reject empty or unchanged translations of translatable lines."""
    if not _has_source_letters(it.source):
        return []
    if not (uk or "").strip():
        return ["Empty translation: the source line contains words; "
                "translate it into Ukrainian."]
    if uk.strip() == it.source.strip():
        return ["Translation is unchanged from the English original: translate "
                "«%s» into Ukrainian." % _clean_note(it.source)[:80]]
    return []


def _length_ratio_errors(source, uk, cfg):
    """Compare visible UK/EN lengths when max/min_length_ratio is enabled."""
    if not isinstance(cfg, dict):
        return []

    def _ratio(key):
        value = cfg.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return 0.0
        return float(value)

    max_ratio, min_ratio = _ratio("max_length_ratio"), _ratio("min_length_ratio")
    if not max_ratio and not min_ratio:
        return []
    min_chars = cfg.get("length_ratio_min_chars", 20)
    if isinstance(min_chars, bool) or not isinstance(min_chars, int) or min_chars < 0:
        min_chars = 20
    en_len = _visible_length(source)
    if en_len < min_chars:
        return []
    uk_len = _visible_length(uk)
    ratio = uk_len / max(1, en_len)
    errors = []
    if max_ratio and ratio > max_ratio:
        errors.append("Translation too long: %d visible characters vs %d in the source "
                      "(ratio %.2f > limit %.2f); shorten the line."
                      % (uk_len, en_len, ratio, max_ratio))
    if min_ratio and ratio < min_ratio:
        errors.append("Translation too short: %d visible characters vs %d in the source "
                      "(ratio %.2f < limit %.2f); make the line fuller."
                      % (uk_len, en_len, ratio, min_ratio))
    return errors


def _do_not_translate_errors(glossary, source, uk):
    """Reject dropping glossary do_not_translate terms present in the source."""
    data, _rel = _glossary_json(glossary)
    raw = data.get("do_not_translate")
    if not isinstance(raw, list):
        return []
    errors = []
    for entry in raw:
        if isinstance(entry, dict):
            term = str(entry.get("term") or "").strip()
        elif isinstance(entry, str):
            term = entry.strip()
        else:
            continue
        if len(term) < 2:
            continue
        pattern = r"(?<![\w])%s(?![\w])" % re.escape(term)
        if not re.search(pattern, source, re.IGNORECASE):
            continue
        if re.search(pattern, uk, re.IGNORECASE):
            continue
        errors.append("Keep the source term «%s» untranslated "
                      "(glossary do_not_translate)." % term)
    return errors


def _glyph_errors(uk):
    """Flag unrendered replacement/box glyphs leaked from the model output."""
    if "\ufffd" in uk or re.search(r"□{2,}", uk):
        return ["Unrendered placeholder glyph (U+FFFD or repeated □) in the output; "
                "write plain text."]
    return []


def draft_gate_errors(it, uk, cfg, glossary):
    """Deterministic checks for one candidate translation; empty list = accept.

    Covers hard validation, empty/unchanged lines, length ratio, glossary
    do_not_translate terms, interpolation placeholder grammar, glossary
    forbidden_uk rules, speaker-gender agreement, mixed-script tokens,
    Latin/service garbage tokens absent from the source or common English
    words, unknown Ukrainian words via the optional hunspell dictionary
    (spellcheck), per-file/global
    line-length limits, leaked placeholder glyphs, Russianisms (explicit
    Russian words / Russian-only letters) via the QA scanner, letter-by-letter
    interjection transliterations (e.g. «Нгх» for "Ngh") and formal «ви»
    addressed to the player in narration (glossary.player_address) and formal
    «ви» from speakers listed in glossary.address_informal_speakers.
    """
    _gloss, rel = _split_glossary_context(glossary)
    errors = list(line_hard_errors(it.source, uk, cfg, it.speaker))
    errors += _empty_or_unchanged_errors(it, uk)
    errors += _length_ratio_errors(it.source, uk, cfg)
    errors += _do_not_translate_errors(glossary, it.source, uk)
    errors += _interpolation_context_errors(it.source, uk, _interpolation_map(glossary))
    errors += _forbidden_uk_errors(glossary, it.source, uk)
    errors += _speaker_gender_errors(it, uk, glossary)
    errors += _player_address_errors(it, uk, glossary)
    errors += _address_informal_errors(it, uk, glossary)
    # lazy: avoid an import cycle
    from qa.qa_scan import (interjection_transliteration, russianism_letter,
                            russianism_word)
    word_hits = russianism_word(uk)
    if word_hits:
        errors.append("Russianism word(s): %s — replace them with the Ukrainian "
                      "equivalents (e.g. следует->слід, нужно->потрібно, всегда->завжди, "
                      "нет->ні, её->її)." % "; ".join(word_hits))
    letter_hits = russianism_letter(uk)
    if letter_hits:
        errors.append("Russian-only letter(s): %s — use the Ukrainian letters "
                      "і, ї, є, ґ instead." % "; ".join(letter_hits))
    errors.extend(interjection_transliteration(it.source, uk))
    errors += _mixed_script_errors(uk)
    errors += _latin_garbage_errors(it.source, uk, glossary)
    errors += _spellcheck_errors(uk, cfg, glossary)
    errors += _max_line_chars_errors(uk, cfg, rel, it.source)
    errors += _glyph_errors(uk)
    unique = []
    for error in errors:
        if error not in unique:
            unique.append(error)
    return unique


_BANK_ROWS = {}


def _bank_few_shot_enabled(cfg):
    try:
        return int(cfg.get("bank_few_shot", 3)) > 0
    except (TypeError, ValueError):
        return True


def _bank_few_shot(cfg, batch):
    """Return the few-shot prompt block for this batch ("" when disabled).

    The bank file and its token index are cached module-level by
    (path, mtime_ns, size), so retries and recursive splits cost no extra IO;
    an absent/empty bank means no file is read at all.
    """
    if not _bank_few_shot_enabled(cfg):
        return ""
    path = bank_path(cfg)
    if path is None:
        return ""
    try:
        stat = path.stat()
    except OSError:
        return ""
    if stat.st_size == 0:
        return ""
    marker = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _BANK_ROWS.get(marker)
    if cached is None:
        rows = load_bank(path)
        if not rows:
            return ""
        cached = (rows, build_token_index(rows))
        _BANK_ROWS.clear()
        _BANK_ROWS[marker] = cached
    rows, index = cached
    return few_shot_block(cfg, rows, index, [it.source for it in batch])


def translate_batch(cfg, glossary, batch, context, retries, failures, notes=None,
                    previous=None, context_after=None, extra_system=None):
    """Returns {key: escaped_uk}. Retries bad lines, then splits the batch."""
    if retries < 1:
        raise ValueError("retries має бути не менше 1")
    result, pending = {}, list(batch)
    notes = {} if notes is None else dict(notes)
    # Rejected candidates keep their last text so the retry payload can carry
    # it as previous_uk and the model does not repeat the same construction.
    rejected = {} if previous is None else dict(previous)
    last = "немає спроб"
    batch_failed = False
    genders = speaker_genders(glossary)
    if extra_system is None:
        # Bank few-shot examples, computed once for the whole batch (the
        # module-level bank cache makes retries and splits free of extra IO).
        extra_system = _bank_few_shot(cfg, batch)
    for attempt in range(retries):
        if not pending:
            break
        # Literal requests are repeated for every attempt: a retry may have a
        # different backend response, and a failed literal must not be cached.
        prepared, literal_errors = _prepare_expression_literals(cfg, glossary, pending)
        lines, masks = [], {}
        for i, it in enumerate(pending):
            masked, tokens = protect(it.source)
            if id(it) in literal_errors:
                _add_literal_note(notes, it.key, literal_errors[id(it)])
            tokens = [(placeholder, prepared.get((id(it), placeholder), original))
                      for placeholder, original in tokens]
            masks[str(i)] = tokens
            row = {"id": str(i), "speaker": it.speaker, "en": masked}
            if gender := genders.get(it.speaker):
                row["gender"] = gender
            if it.key in notes:
                row["note"] = notes[it.key]
            if it.key in rejected:
                row["previous_uk"] = rejected[it.key]
            variables = {p: t for p, t in tokens if p.startswith("[[VAR")}
            if variables:
                row["vars"] = variables
                optional = [p for p, t in variables.items() if replaceable(t, cfg)]
                if optional:
                    row["optional"] = optional
            conditions = {p: t for p, t in tokens if COND.fullmatch(t)}
            if conditions:
                row["conditions"] = conditions
            lines.append(row)
        request_kwargs = {}
        if attempt > 0:
            # Retries use a higher temperature for phrasing variety; a number
            # (including 0) from llm.retry_temperature wins, missing/None -> 0.7.
            retry_temperature = cfg.get("llm", {}).get("retry_temperature", 0.7)
            if isinstance(retry_temperature, bool) or not isinstance(
                    retry_temperature, (int, float)):
                retry_temperature = 0.7
            request_kwargs["temperature"] = retry_temperature
            # Reasoning models (e.g. Qwen4 with extra_body.reasoning_effort
            # "none") retry with reasoning enabled. An explicit
            # llm.retry_reasoning_effort wins; ""/None keeps the extra_body
            # value. Without reasoning_effort anywhere the kwarg is omitted so
            # backends that reject it (e.g. Gemma) stay compatible.
            llm_cfg = cfg.get("llm", {})
            if "retry_reasoning_effort" in llm_cfg:
                effort = llm_cfg["retry_reasoning_effort"]
                if effort is not None and (not isinstance(effort, str)
                                           or effort.strip()):
                    request_kwargs["reasoning_effort"] = effort
            elif isinstance(llm_cfg.get("extra_body"), dict) and \
                    "reasoning_effort" in llm_cfg["extra_body"]:
                request_kwargs["reasoning_effort"] = "low"
        payload = {"context": context, "lines": lines}
        if context_after:
            # Look-ahead lines: reference only, must not be translated.
            payload["context_after"] = context_after
        try:
            got = ask_llm(cfg, glossary, payload,
                          extra_system=extra_system, **request_kwargs)
        except (ValueError, KeyError, TypeError, IndexError) as e:
            batch_failed = True
            last = str(e)
            continue
        batch_failed = False
        bad = []
        for i, it in enumerate(pending):
            try:
                restored = restore(got[str(i)], it.source, masks[str(i)], cfg, it.speaker)
            except ValueError as e:
                note = str(e).replace("\r", " ").replace("\n", " ")[:180]
                if id(it) in literal_errors:
                    note = _clean_note(literal_errors[id(it)] + "; " + note)
                notes[it.key] = note
                raw = got.get(str(i), "")[:160].replace("\r", " ").replace("\n", " ")
                rejected[it.key] = raw
                last = "%s; модель: %r" % (e, raw)
                bad.append(it)
            else:
                restored = hygiene_text(restored)
                if id(it) in literal_errors:
                    # The main request may have copied the English expression.
                    # Keep it out of result/cache until the literal request works.
                    note = _clean_note(literal_errors[id(it)])
                    notes[it.key] = note
                    rejected[it.key] = restored[:160]
                    last = note
                    bad.append(it)
                    continue
                gate_errors = draft_gate_errors(it, restored, cfg, glossary)
                if gate_errors:
                    # Deterministic gate: reject the candidate, keep the reason
                    # in the note so the next retry fixes exactly this problem.
                    _add_literal_note(notes, it.key, "; ".join(gate_errors))
                    rejected[it.key] = restored[:160]
                    last = notes.get(it.key, _clean_note("; ".join(gate_errors)))
                    bad.append(it)
                    continue
                result[it.key] = restored
                notes.pop(it.key, None)
                rejected.pop(it.key, None)
        pending = bad
    if pending:
        if batch_failed and len(pending) >= 4 and len(pending) * 2 > len(batch):
            mid = len(pending) // 2
            for half in (pending[:mid], pending[mid:]):
                half_notes = {it.key: notes[it.key] for it in half if it.key in notes}
                half_prev = {it.key: rejected[it.key] for it in half
                             if it.key in rejected}
                result.update(translate_batch(
                    cfg, glossary, half, context, 1, failures, notes=half_notes,
                    previous=half_prev, context_after=context_after,
                    extra_system=extra_system))
        else:
            for it in pending:
                failures.append((it, notes.get(it.key, last)))
    return result


def apply(lines, items, values):
    for it in items:
        if it.key in values:
            a, b = it.span
            lines[it.line] = lines[it.line][:a] + values[it.key] + lines[it.line][b:]
    return "".join(lines)


def tl_files(cfg, only=None):
    base = tl_dir(cfg)
    if not base.is_dir():
        die("немає %s, спершу виконайте templates" % base)
    generated = get_generated_files(cfg)
    for p in sorted(base.rglob("*.rpy")):
        rel = p.relative_to(base).as_posix()
        if rel not in generated and (not only or any(fnmatch.fnmatch(rel, g) for g in only)):
            yield p, rel


def translation_index(cfg, only=None):
    index = {}
    for path, rel in tl_files(cfg, only):
        for it in parse(read_text(path), get_tl_language(cfg))[1]:
            index.setdefault(it.key, []).append((rel, it))
    return index


def review_config_label(path):
    if path is None:
        return "?"
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except (OSError, ValueError):
        return path.name


def review_config_candidates(cfg, args):
    """Read existing JSON configs without changing them."""
    paths = []
    configured = getattr(args, "config", None)
    if configured:
        paths.append(Path(configured).resolve())
    for pattern in ("*.json", ".config-*.json"):
        paths.extend(ROOT.glob(pattern))
    if not configured:
        paths.append(None)  # direct cmd_review callers may supply an in-memory cfg
    seen, candidates = set(), []
    for path in paths:
        if path is None:
            candidates.append((None, cfg))
            continue
        try:
            resolved = path.resolve()
            if str(resolved) in seen:
                continue
            seen.add(str(resolved))
            raw = json.loads(resolved.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict) or not isinstance(raw.get("llm"), dict):
            continue
        candidate = dict(raw)
        base = resolved.parent
        for key in ("game_dir", "sdk_dir", "workspace", "cache", "glossary", "lore",
                    "fonts_dir", "build_dir", "unrpyc", "test_game_dir", "release_readme",
                    "uk_terms", "translation_memory"):
            if candidate.get(key):
                p = Path(candidate[key])
                candidate[key] = p if p.is_absolute() else base / p
        candidates.append((resolved, candidate))
    return candidates


def review_fingerprints(candidates, rels):
    """Map cache fingerprints to config/model using file-specific glossaries."""
    fingerprints = {}
    for path, candidate in candidates:
        llm = candidate.get("llm", {})
        if not all(isinstance(llm.get(key), str) and llm.get(key)
                   for key in ("base_url", "model")):
            continue
        try:
            glossary_name = candidate.get("glossary")
            glossary_path = Path(glossary_name) if glossary_name else None
            glossary = (read_text(glossary_path)
                        if glossary_path and glossary_path.exists() else "{}")
            json.loads(glossary)  # match translate's fail-early behavior
            lore_text = read_lore_text(candidate)
            if lore_text is not None:
                parse_lore(lore_text, str(lore_path(candidate)))
            for rel in rels:
                fingerprint = cache_fingerprint(
                    candidate, glossary + "\nCurrent script file: " + rel, lore_text)
                fingerprints.setdefault(
                    fingerprint, (review_config_label(path), llm["model"]))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, SystemExit):
            continue
    return fingerprints


def cmd_review(cfg, args):
    cache_path = Path(cfg["cache"])
    rows = []
    if cache_path.exists():
        for raw_line in cache_path.read_bytes().splitlines():
            try:
                row = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if (isinstance(row, dict)
                    and all(isinstance(row.get(field), str)
                            for field in ("key", "uk", "fp"))):
                rows.append(row)
    only = getattr(args, "only", None) or None
    index = translation_index(cfg, only) if rows else {}
    selected = []
    for row in rows:
        candidates = index.get(row["key"], [])
        if only and not candidates:
            continue
        rel, it = candidates[0] if candidates else ("?", None)
        selected.append((row, rel, it))
    rels = sorted({rel for _row, rel, _it in selected if rel != "?"})
    fingerprints = review_fingerprints(review_config_candidates(cfg, args), rels)
    output = Path(getattr(args, "out", None) or ROOT / "logs" / "cache_review.tsv")
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
    writer.writerow(["key", "file", "speaker", "en", "uk", "fp", "model", "config"])
    for row, rel, it in selected:
        model, config = "?", "?"
        # fingerprints stores (config, model); keep the TSV column order explicit.
        config, model = fingerprints.get(row["fp"], ("?", "?"))
        writer.writerow([
            row["key"], rel, it.speaker if it else "?", it.source if it else "?",
            row["uk"], row["fp"], model, config,
        ])
    write_atomic(output, buffer.getvalue())
    print("review: %d рядків -> %s" % (len(selected), output))


def collect_review_rows(cfg, filename, only=None, prefix="import-review"):
    """Read and validate a review TSV. Returns (valid_rows, rejected) or (None, 0)."""
    try:
        with open(filename, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, delimiter="\t")
            fields = reader.fieldnames
            if not fields:
                return None, 0
            if "key" not in fields or "uk" not in fields:
                die("TSV потребує щонайменше колонки key і uk")
            rows = list(reader)
    except OSError as e:
        die("не вдалося прочитати %s: %s" % (filename, e))
    if not rows:
        return None, 0
    index = translation_index(cfg, only or None)
    valid, rejected = [], 0
    for number, row in enumerate(rows, 2):
        key, uk = row.get("key") or "", row.get("uk")
        reason = None
        if not key or not isinstance(uk, str):
            reason = "потрібні непорожній key і uk"
        else:
            candidates = index.get(key, [])
            file_name = (row.get("file") or "").replace("\\", "/")
            if file_name and file_name != "?":
                candidates = [entry for entry in candidates if entry[0] == file_name]
            if not candidates:
                reason = "key не знайдено в .rpy"
            else:
                _rel, it = candidates[0]
                errors = line_hard_errors(it.source, uk, cfg, it.speaker, manual=True)
                if errors:
                    reason = "; ".join(errors)
        if reason is not None:
            rejected += 1
            print("%s: відхилено рядок %d (%s): %s"
                  % (prefix, number, key or "?", reason))
            continue
        valid.append({"key": key, "uk": uk})
    return valid, rejected


def cmd_import_review(cfg, args):
    filename = getattr(args, "file", None)
    if not filename:
        die("import-review потребує FILE.tsv")
    valid, rejected = collect_review_rows(
        cfg, filename, getattr(args, "only", None) or None)
    if valid is None:
        print("import-review: imported=0 rejected=0")
        return
    if valid:
        append_manual(manual_cache_path(cfg), valid)
    print("import-review: imported=%d rejected=%d" % (len(valid), rejected))
    if not valid:
        sys.exit(2)


def cmd_apply(cfg, args):
    """Apply manual.jsonl (and an optional TSV) to the workspace .rpy files."""
    filename = getattr(args, "file", None)
    only = getattr(args, "only", None) or None
    lang = get_tl_language(cfg)
    broken = []
    for path, rel in tl_files(cfg, only):
        for no, msg in malformed_lines(read_text(path), lang):
            broken.append("%s:%d: %s" % (rel, no, msg))
    if broken:
        die("apply: зламані рядки в .rpy:\n" + "\n".join(broken[:20]))
    imported = rejected = 0
    if filename:
        valid, rejected = collect_review_rows(cfg, filename, only, prefix="apply")
        if valid is None:
            valid = []
        if valid:
            append_manual(manual_cache_path(cfg), valid)
            imported = len(valid)
        elif rejected:
            print("apply: немає валідних рядків у %s" % filename)
            sys.exit(2)
    manual = load_manual(manual_cache_path(cfg))
    files_changed = rows_changed = skipped = 0
    for path, _rel in tl_files(cfg, only):
        lines, items = parse(read_text(path), get_tl_language(cfg))
        values = {}
        for it in items:
            uk = manual.get(it.key)
            if uk is None:
                continue
            if line_hard_errors(it.source, uk, cfg, it.speaker, manual=True):
                skipped += 1
                continue
            if it.current != uk:
                values[it.key] = uk
        if values:
            write_atomic(path, apply(lines, items, values))
            files_changed += 1
            rows_changed += len(values)
    print("apply: imported=%d rejected=%d, manual=%d, файлів=%d, рядків=%d, пропущено=%d"
          % (imported, rejected, len(manual), files_changed, rows_changed, skipped))


# ---------- quality loop (суддя → редактор → переоцінка) ----------
# Verbatim editor system prompt (validated on day1; see TASK_SPEC Appendix).
QUALITY_EDITOR_SYSTEM = (
    'Ти — редактор українського перекладу гри (англійська → українська). '
    'Отримуєш рядки з коментарями QA-судді. Перепиши український текст '
    'кожного рядка так, щоб усунути зауваження судді: природна жива '
    'українська без кальок і буквалізмів, точний зміст оригіналу, правильний '
    'рід мовця й адресата, збережені теги {..} і плейсхолдери [..] та '
    'кількість переносів \\n, без доданих слів і знаків, яких немає в '
    'джерелі, ПЕРЕД плейсхолдером [persistent.*] не став відмінюваних '
    'прикметників/займенників і прийменників. Повертай JSON-об\'єкт '
    '{"translations": {"0": "…", …}} з ключами за id.'
)


def quality_loop_settings(cfg):
    """Read the optional ``quality_loop`` section with safe defaults.

    ``enabled`` is true only for a truthy value; while it is false ``translate``
    behaves exactly as before (no requests, no stats line, no fingerprints
    change). ``editor_max_tokens`` (default 16384) overrides
    ``llm.extra_body.max_tokens`` for editor requests only (0 = keep the
    configured value); ``judge_max_tokens`` does the same for the judge
    (default 0 = keep ``llm.extra_body.max_tokens`` as before);
    ``include_cache_hits`` (default false) lets the loop judge/rewrite the
    file's cache-hit rows too; ``edit_retries`` (default 1) is how many extra
    attempts a single editor line gets after a malformed reply.
    """
    raw = cfg.get("quality_loop") if isinstance(cfg, dict) else None
    if not isinstance(raw, dict):
        raw = {}

    def number(key, default):
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return float(default)
        return float(value)

    effort = raw.get("judge_reasoning_effort", "high")
    if not isinstance(effort, str) or not effort.strip():
        effort = "high"
    return {
        "enabled": bool(raw.get("enabled")),
        "max_rounds": max(1, int(number("max_rounds", 2))),
        "min_ok": number("min_ok", 0.98),
        "judge_reasoning_effort": effort.strip(),
        "temperature": number("temperature", 0.7),
        "batch_lines": max(1, int(number("batch_lines", 30))),
        "include_manual": bool(raw.get("include_manual")),
        "editor_max_tokens": max(0, int(number("editor_max_tokens", 16384))),
        "judge_max_tokens": max(0, int(number("judge_max_tokens", 0))),
        "include_cache_hits": bool(raw.get("include_cache_hits")),
        "edit_retries": max(0, int(number("edit_retries", 1))),
    }


def quality_judge_cache_path(cfg):
    """Verdict cache shared with ``qa``: same file, same record format."""
    return Path(cfg["cache"]).parent / "qa_judgements.jsonl"


def quality_judge_rows(cfg, glossary, rows, settings=None):
    """Judge freshly translated rows with the qa_judge prompt; error-tolerant.

    Builds the same system/user prompt, compact schema and cache identity as
    ``qa_judge`` (``build_translator_system``/``make_payload``/
    ``response_schema``/``parse_compact_results``), sends the request through
    ``_ask_llm_model`` with the configured judge reasoning effort and appends
    verdict records to the ``qa_judgements.jsonl`` next to the translation
    cache, so a later ``qa`` run reuses them. Returns ``(verdicts, error)``:
    ``verdicts`` maps row key -> {verdict, categories, comment}. A malformed
    judge reply gets one repeat of the same package and then a recursive
    split down to single rows; a row whose reply stays malformed is skipped
    with a ``minor`` placeholder verdict («суддя: нерозбірна відповідь») so
    the loop continues. A transport/quota error keeps the verdicts collected
    so far, logs the reason and sets ``error`` so the caller stops the loop
    for this file without failing the translation.
    """
    from qa import qa_judge
    settings = settings or quality_loop_settings(cfg)
    rubric = qa_judge.DEFAULT_RUBRIC_VERSION
    prompt_sha = qa_judge.judge_prompt_fingerprint(cfg)
    cache_path = quality_judge_cache_path(cfg)
    loaded = qa_judge.load_judgements(cache_path)
    verdicts = {}
    cached, todo = qa_judge.partition_rows(
        rows, cache_path, rubric, prompt_sha, cache=loaded)
    for row, record in cached:
        verdicts[row["key"]] = {
            "verdict": record["verdict"],
            "categories": list(record["categories"]),
            "comment": record["comment"],
        }
    if not todo:
        return verdicts, None
    llm = cfg.get("llm", {})
    model = llm.get("model", "")
    genders = speaker_genders(glossary)
    glossary_text = glossary if isinstance(glossary, str) \
        else qa_judge.glossary_text_for(cfg)
    error = None
    records = []

    def ask(batch):
        payload = qa_judge.make_payload(batch, genders=genders)
        system = qa_judge.build_translator_system(
            cfg, glossary_text, payload, batch)
        if system is None:
            system = qa_judge.build_system_prompt(qa_judge.load_glossary(cfg))
        keys = [row["key"] for row in batch]
        return _ask_llm_model(
            cfg, llm, payload, keys, qa_judge.response_schema(len(batch)),
            system, json.dumps(payload, ensure_ascii=False),
            temperature=0.0,
            reasoning_effort=settings["judge_reasoning_effort"],
            parse_result=lambda data, ids: qa_judge.parse_compact_results(
                data, ids),
            max_tokens=settings["judge_max_tokens"] or None)

    def collect(batch, results):
        for row in batch:
            result = results.get(row["key"])
            if (not isinstance(result, dict)
                    or result.get("verdict") not in qa_judge.VERDICTS):
                raise ValueError(
                    "суддя не повернула вердикт для %s" % row["key"])
            verdicts[row["key"]] = {
                "verdict": result["verdict"],
                "categories": list(result.get("categories") or []),
                "comment": result.get("comment", ""),
            }
            records.append(qa_judge.make_record(
                row, result, "local", model, rubric, prompt_sha))

    def judge(batch):
        """Judge one batch: one repeat of a malformed reply, then split.

        Parse errors (ValueError & friends) get a single repeat of the same
        package; if it fails again the batch is split in half, recursively
        down to one row. A single row whose reply stays malformed is skipped
        with a ``minor`` placeholder verdict so the loop continues.
        Transport/quota errors propagate to the caller (stop the loop).
        """
        results = None
        last_error = None
        for _attempt in range(2):
            try:
                results = ask(batch)
                break
            except (ValueError, KeyError, TypeError, IndexError) as exc:
                last_error = exc
        if results is None:
            if len(batch) == 1:
                row = batch[0]
                verdicts[row["key"]] = {
                    "verdict": "minor", "categories": [],
                    "comment": "суддя: нерозбірна відповідь",
                }
                print("quality: суддя: нерозбірна відповідь на рядок %s "
                      "(вердикт: minor)" % row["key"], flush=True)
                return
            middle = len(batch) // 2
            print("quality: суддя: %s — дроблення пакета (%d рядків)"
                  % (_clean_note(last_error), len(batch)), flush=True)
            judge(batch[:middle])
            judge(batch[middle:])
            return
        collect(batch, results)

    try:
        for batch in qa_judge.batches_for_rows(todo, settings["batch_lines"]):
            judge(batch)
    except (_ModelFailure, ValueError, KeyError, TypeError, IndexError,
            OSError) as exc:
        error = _clean_note(exc)
        print("quality: суддю зупинено: %s" % error, flush=True)
    if records:
        qa_judge.append_jsonl(cache_path, records)
    return verdicts, error


def quality_edit_rows(cfg, rows, settings=None):
    """Editor pass: rewrite non-ok rows using the judge comments (raw edits).

    Batches of settings["batch_lines"] lines; each request uses the
    verbatim editor system prompt and the same anti-shift object contract as
    translate ({"translations": {"<id>": …}} keyed by line id), with the
    configured temperature and judge reasoning effort. A malformed answer on
    a multi-row batch is retried by splitting it in half (recursively); a
    single row that still fails gets settings["edit_retries"] extra attempts
    at temperature + 0.1 and is then skipped while the pass keeps going. A
    transport failure logs, keeps the edits collected so far and stops the
    whole editor pass. Returns {key: candidate_uk}; gate validation happens
    in the caller.
    """
    settings = settings or quality_loop_settings(cfg)
    llm = cfg.get("llm", {})
    edits = {}
    state = {"stopped": False, "skipped": 0}

    def collect(batch):
        if state["stopped"]:
            return
        ids = [str(index) for index in range(len(batch))]
        schema = {"type": "object", "required": ["translations"],
                  "additionalProperties": False,
                  "properties": {"translations": {
                      "type": "object", "required": ids,
                      "additionalProperties": False,
                      "properties": {line_id: {"type": "string"}
                                     for line_id in ids}}}}
        blocks = []
        for index, row in enumerate(batch):
            categories = ", ".join(row.get("categories") or [])
            blocks.append(
                "### id=%d\nspeaker=%s\nEN: %s\n"
                "UK (перекласти заново): %s\n"
                "зауваження: [%s] %s"
                % (index, row.get("speaker", ""), row.get("en", ""),
                   row.get("uk", ""), categories, row.get("comment", "")))
        user = "\n\n".join(blocks)
        attempts = (1 + settings["edit_retries"]) if len(batch) == 1 else 1
        got = None
        for attempt in range(attempts):
            try:
                got = _ask_llm_model(
                    cfg, llm, {"lines": batch}, ids, schema,
                    QUALITY_EDITOR_SYSTEM, user,
                    temperature=settings["temperature"] + (0.1 if attempt else 0.0),
                    reasoning_effort=settings["judge_reasoning_effort"],
                    max_tokens=settings["editor_max_tokens"] or None)
                break
            except (_ModelFailure, OSError) as exc:
                print("quality: редактора зупинено: %s" % _clean_note(exc),
                      flush=True)
                state["stopped"] = True
                return
            except (ValueError, KeyError, TypeError, IndexError):
                if attempt + 1 >= attempts:
                    break
        if got is not None:
            for index, row in enumerate(batch):
                candidate = got.get(str(index))
                if isinstance(candidate, str) and candidate.strip():
                    edits[row["key"]] = candidate
            return
        if len(batch) > 1:
            mid = len(batch) // 2
            collect(batch[:mid])
            collect(batch[mid:])
        else:
            state["skipped"] += 1

    for start in range(0, len(rows), settings["batch_lines"]):
        collect(rows[start:start + settings["batch_lines"]])
    if state["skipped"]:
        print("quality: редактор пропустив %d рядків" % state["skipped"],
              flush=True)
    return edits


def _quality_context_item(it, values):
    """One context/look-ahead row for the judge payload (uk as written)."""
    uk = values.get(it.key) or (it.current if it.done else "")
    return {"speaker": it.speaker, "en": it.source,
            "uk": "" if uk == it.source else uk}


def quality_loop_file(cfg, glossary, rel, items, values, fresh_keys,
                      manual_keys, settings, fingerprint, cache, after_lines):
    """Judge → editor → re-evaluation loop for one freshly translated file.

    Rows are the lines translated in this run; with ``include_manual`` the
    file's manual lines join the cycle and accepted editor variants are
    appended to manual.jsonl (a new row overriding the old one, like
    ``import-review``); with ``include_cache_hits`` the file's other
    (cache-hit) rows join too — accepted variants for them are written to the
    translation cache like fresh rows and never to manual.jsonl. Every
    accepted candidate passes ``draft_gate_errors``
    (tags/placeholders/gender/…) before replacing the previous text;
    acceptances update ``values`` in place, the translation cache and the
    verdict cache. Returns the set of keys whose text changed so the caller
    can persist them through ``write_values``.
    """
    rows = []
    item_by_key = {}
    manual_row = set()
    for index, it in enumerate(items):
        item_by_key[it.key] = it
        manual = it.key in manual_keys
        if it.key not in fresh_keys:
            # Cache hits join only when asked; accepted variants go to the
            # translation cache, never to manual.jsonl.
            if manual and not settings["include_manual"]:
                continue
            if not manual and not settings["include_cache_hits"]:
                continue
        uk = values.get(it.key) or it.current
        if not uk or uk == it.source:
            continue
        row = {
            "key": it.key, "file": rel, "line": it.line + 1,
            "speaker": it.speaker,
            "origin": "manual" if manual else "cache",
            "en": it.source, "uk": uk,
            "context": [_quality_context_item(old, values)
                        for old in items[max(0, index - 6):index]],
            "uk_sha1": hashlib.sha1(uk.encode("utf-8")).hexdigest(),
        }
        if after_lines:
            row["after"] = [_quality_context_item(nxt, values)
                            for nxt in items[index + 1:index + 1 + after_lines]]
        rows.append(row)
        if manual:
            manual_row.add(it.key)
    total = len(rows)
    if not total:
        return set()
    best = {row["key"]: row["uk"] for row in rows}
    changed = set()
    manual_edits = []

    def ok_count(verdicts):
        return sum(1 for row in rows
                   if verdicts.get(row["key"], {}).get("verdict") == "ok")

    verdicts = {}
    rounds = 0
    entered = None
    for _round in range(settings["max_rounds"]):
        judged_rows = []
        for row in rows:
            updated = dict(row)
            uk = best[row["key"]]
            if uk != row["uk"]:
                updated["uk"] = uk
                updated["uk_sha1"] = hashlib.sha1(uk.encode("utf-8")).hexdigest()
            judged_rows.append(updated)
        verdicts, error = quality_judge_rows(cfg, glossary, judged_rows, settings)
        rounds += 1
        ok = ok_count(verdicts)
        if entered is None:
            entered = ok
        print("quality: раунд %d: ok %d/%d (%.1f%%)"
              % (rounds, ok, total, 100.0 * ok / total), flush=True)
        if error or not verdicts or ok / total >= settings["min_ok"]:
            break
        non_ok = [row for row in judged_rows
                  if verdicts.get(row["key"], {}).get("verdict") != "ok"]
        edits = quality_edit_rows(cfg, non_ok, settings)
        accepted = {}
        for key, candidate in edits.items():
            if key not in best or candidate == best[key]:
                continue
            it = item_by_key.get(key)
            if it is None:
                continue
            candidate = hygiene_text(candidate)
            if not candidate or candidate == best[key]:
                continue
            if draft_gate_errors(it, candidate, cfg, glossary):
                continue
            accepted[key] = candidate
        print("quality: раунд %d: редактор змінив %d з %d не-ok (%d відхилено гейтом)"
              % (rounds, len(accepted), len(non_ok),
                 len(non_ok) - len(accepted)), flush=True)
        if not accepted:
            break
        for key, candidate in accepted.items():
            best[key] = candidate
            values[key] = candidate
            changed.add(key)
            if key in manual_row:
                manual_edits.append({"key": key, "uk": candidate})
        save_cache(cfg["cache"], accepted.items(), fingerprint)
        cache.update({(fingerprint, key): uk for key, uk in accepted.items()})
    if manual_edits:
        append_manual(manual_cache_path(cfg), manual_edits)
    final_ok = ok_count(verdicts)
    print("quality: ok %d/%d (%.1f%%) після %d раунд(ів) (на вході %.1f%%)"
          % (final_ok, total, 100.0 * final_ok / total, rounds,
             100.0 * (entered or 0) / total), flush=True)
    return changed


def cmd_translate(cfg, args):
    if args.limit is not None and args.limit < 0:
        die("--limit має бути >= 0")
    key_filter = None
    keys_file = getattr(args, "keys", None)
    if keys_file:
        if args.force:
            die("--force із --keys заборонено")
        try:
            key_filter = {line.strip() for line in read_text(keys_file).splitlines()
                          if line.strip()}
        except OSError as e:
            die("не вдалося прочитати %s: %s" % (keys_file, e))
    retries = cfg.get("retries", 2)
    if type(retries) is not int or retries < 1:
        die("retries має бути цілим числом не менше 1")
    size = cfg.get("batch_size", 20)
    if type(size) is not int or size < 1:
        die("batch_size має бути цілим числом більше 0 (зараз: %r)" % (size,))
    after_lines = cfg.get("context_after", 0)
    if type(after_lines) is not int or after_lines < 0:
        after_lines = 0
    workers = cfg.get("translate_workers", 1)
    if type(workers) is not int or workers < 1:
        die("translate_workers має бути цілим числом не менше 1 (зараз: %r)" % (workers,))
    ql_settings = quality_loop_settings(cfg)
    cache = load_cache(cfg["cache"])
    manual = load_manual(manual_cache_path(cfg))
    glossary = read_text(cfg["glossary"]) if cfg["glossary"].exists() else "{}"
    json.loads(glossary)  # fail early on a typo
    lore_text = read_lore_text(cfg)
    if lore_text is not None:
        parse_lore(lore_text, str(lore_path(cfg)))  # fail early on a typo
    budget = float(args.limit) if args.limit is not None else float("inf")
    changed = (set(changed_sources(cfg))
               if getattr(args, "changed", False) else None)
    if changed is not None:
        ui_path = tl_dir(cfg) / "ui_strings.rpy"
        if ui_path.exists():
            _ui_lines, ui_items = parse(read_text(ui_path), get_tl_language(cfg))
            if any(not it.done for it in ui_items):
                changed.add("ui_strings.rpy")
    failures = []
    if changed is not None and not changed:
        print("translate: змінених джерел немає", flush=True)
        return 0
    files = list(tl_files(cfg, args.only))
    if changed is not None:
        available = {rel for _path, rel in files}
        if args.only:
            available = {rel for _path, rel in tl_files(cfg, None)}
        missing = sorted(changed - available)
        if missing:
            print("translate: увага, %d змінених джерел без tl-файлу (виконайте templates): %s"
                  % (len(missing), ", ".join(missing[:5])), flush=True)
        files = [(path, rel) for path, rel in files if rel in changed]
        if not files:
            print("translate: змінених джерел немає", flush=True)
            return 0
    status = cache_status(cfg, only=args.only)
    if status["entries"] == 0:
        print("кеш: порожній", flush=True)
    else:
        line = "кеш: записів %d, поточних %d, застарілих %d" % (
            status["entries"], status["current"], status["stale"])
        if status["stale"] and status["reasons"]:
            line += "; причина інвалідації: " + "; ".join(status["reasons"])
        print(line, flush=True)
    if status["skipped"]:
        print("кеш: пропущено пошкоджених рядків %d (JSON/UTF-8)" % status["skipped"],
              flush=True)
    stale_files = {row["rel"]: row for row in status["files"]}
    fp_meta = load_fingerprints_meta(cfg)
    fp_meta_dirty = False
    tm_file = translation_memory_path(cfg)
    memory = {} if args.force else build_translation_memory(cfg, manual=manual)
    tm_suggestions, tm_updates = [], []
    bank_exact = {}
    bank_matches = 0
    if not args.force:
        bank_file = bank_path(cfg)
        if bank_file is not None and bank_file.exists():
            bank_exact = exact_index(load_bank(bank_file))
    line_genders = speaker_genders(glossary)
    for path, rel in files:
        if budget <= 0:
            break
        file_glossary = glossary + "\nCurrent script file: " + rel
        inputs = fingerprint_inputs(cfg, file_glossary, lore_text)
        fingerprint = cache_fingerprint(cfg, file_glossary, lore_text)
        remember_fingerprint(fp_meta, fingerprint, inputs, rel)
        fp_meta_dirty = True
        stale_row = stale_files.get(rel)
        if stale_row:
            suffix = (": причина: " + "; ".join(stale_row["reasons"])
                      if stale_row["reasons"] else "")
            print("  кеш %s: застарілих %d (fp %d)%s"
                  % (rel, stale_row["keys"], stale_row["fps"], suffix), flush=True)
        lines, items = parse(read_text(path), get_tl_language(cfg))
        manual_values, manual_keys = {}, set()
        for it in items:
            uk = manual.get(it.key)
            if uk is None or line_hard_errors(it.source, uk, cfg, it.speaker, manual=True):
                continue
            manual_keys.add(it.key)
            if not it.done or it.current != uk:
                manual_values[it.key] = uk
        if key_filter is None:
            todo = [it for it in items
                    if (args.force or not it.done) and it.key not in manual_keys]
        else:
            todo = [it for it in items
                    if it.key in key_filter and it.key not in manual_keys]
        values = {it.key: it.source for it in todo if not translatable(it.source)}
        todo = [it for it in todo if it.key not in values]
        if not args.force and key_filter is None:
            hits = {}
            for it in todo:
                cached = cache.get((fingerprint, it.key))
                if (cached is not None
                        and not line_hard_errors(it.source, cached, cfg, it.speaker)
                        and not draft_gate_errors(it, cached, cfg, glossary)):
                    hits[it.key] = cached
            values.update(hits)
            todo = [it for it in todo if it.key not in hits]
        if not args.force and memory:
            tm_hits = {}
            for it in todo:
                if it.done:
                    continue
                match = memory.get(tm_key(it.speaker, it.source))
                if not match:
                    continue
                proposed = match.get("uk") or ""
                if not proposed or proposed == it.source:
                    continue
                if line_hard_errors(it.source, proposed, cfg, it.speaker):
                    continue
                tm_hits[it.key] = proposed
                tm_suggestions.append({
                    "key": it.key, "file": rel, "line": it.line + 1,
                    "speaker": it.speaker, "en": it.source, "uk": proposed,
                    "matched_key": match.get("key", ""),
                    "matched_file": match.get("file", ""),
                    "status": "review",
                })
            if tm_hits and getattr(args, "apply_tm", False):
                values.update(tm_hits)
                save_cache(cfg["cache"], tm_hits.items(), fingerprint)
                todo = [it for it in todo if it.key not in tm_hits]
        if not args.force and bank_exact:
            bank_hits = {}
            for it in todo:
                if it.done:
                    continue
                row = bank_exact.get(bank_key(it.source))
                if not row:
                    continue
                # Exact match ignores the speaker code, but the line speaker's
                # gender must equal the bank row's gender ("" matches "" for
                # narrator/unknown speakers).
                if line_genders.get(it.speaker, "") != row.get("gender", ""):
                    continue
                proposed = row.get("uk") or ""
                if not proposed or proposed == it.source:
                    continue
                if line_hard_errors(it.source, proposed, cfg, it.speaker):
                    continue
                bank_hits[it.key] = proposed
                bank_matches += 1
                tm_suggestions.append({
                    "key": it.key, "file": rel, "line": it.line + 1,
                    "speaker": it.speaker, "en": it.source, "uk": proposed,
                    "matched_key": "",
                    "matched_file": "bank",
                    "status": "review",
                })
            if bank_hits and getattr(args, "apply_tm", False):
                values.update(bank_hits)
                save_cache(cfg["cache"], bank_hits.items(), fingerprint)
                todo = [it for it in todo if it.key not in bank_hits]
        values.update(manual_values)
        todo = todo[:int(budget) if budget != float("inf") else None]
        budget -= len(todo)
        file_failures = []
        # Identical speaker+source lines are translated once and copied.
        first_seen, duplicates = {}, []
        unique = []
        for it in todo:
            rep = first_seen.setdefault(tm_key(it.speaker, it.source), it)
            if rep is it:
                unique.append(it)
            else:
                duplicates.append((it, rep))
        todo = unique
        # Lines translated by this run (quality-loop input) and keys whose text
        # the quality loop changed (write_values must persist them).
        fresh_keys = set()
        quality_keys = set()

        def write_values():
            # Lines that exhausted their attempts have no translation: mark them
            # untranslated ("") so scan/validate see them instead of stale text.
            # Manual overrides win and are never blanked.
            for it, _why in file_failures:
                if it.key not in manual_keys:
                    values[it.key] = ""
            if not values:
                return
            # Re-read at write time so that edits made while the model was working are not lost.
            fresh_lines, fresh = parse(read_text(path), get_tl_language(cfg))
            allowed = {
                it.key for it in fresh
                if (args.force or not it.done or it.key in manual_values
                    or it.key in quality_keys
                    or (key_filter is not None and it.key in key_filter))
            }
            write_atomic(path, apply(fresh_lines, [it for it in fresh if it.key in allowed], values))

        def make_job(i):
            batch = todo[i:i + size]
            first = items.index(batch[0])
            context = [{"speaker": it.speaker, "en": it.source,
                        "uk": values.get(it.key, it.current if it.done else "")}
                       for it in items[max(0, first - 6):first]]
            batch_kwargs = {}
            if after_lines > 0:
                context_after = [{"speaker": it.speaker, "en": it.source,
                                  "uk": values.get(it.key, it.current if it.done else "")}
                                 for it in items[first + len(batch):first + len(batch) + after_lines]]
                if context_after:
                    batch_kwargs["context_after"] = context_after
            return i, batch, context, batch_kwargs

        def run_job(job):
            _i, batch, context, batch_kwargs = job
            local_failures = []
            got = translate_batch(cfg, file_glossary, batch, context, retries,
                                  local_failures, **batch_kwargs)
            return got, local_failures

        def finish_job(job, got, local_failures):
            i, batch, _context, _kwargs = job
            file_failures.extend(local_failures)
            save_cache(cfg["cache"], got.items(), fingerprint, sync=False)
            cache.update({(fingerprint, key): uk for key, uk in got.items()})
            values.update(got)
            fresh_keys.update(got)
            for it in batch:
                if it.key in got:
                    tm_updates.append({"speaker": it.speaker, "en": it.source,
                                       "uk": got[it.key], "key": it.key, "file": rel})
            print("  %s: %d/%d" % (rel, min(i + size, len(todo)), len(todo)), flush=True)

        try:
            if workers == 1:
                for i in range(0, len(todo), size):
                    job = make_job(i)
                    finish_job(job, *run_job(job))
            else:
                # A sliding window of `workers` batches: a batch's context only sees
                # results of batches that already finished when it was submitted.
                executor = ThreadPoolExecutor(max_workers=workers)
                inflight = deque()
                try:
                    for i in range(0, len(todo), size):
                        while len(inflight) >= workers:
                            job, future = inflight.popleft()
                            finish_job(job, *future.result())
                        job = make_job(i)
                        inflight.append((job, executor.submit(run_job, job)))
                    while inflight:
                        job, future = inflight.popleft()
                        finish_job(job, *future.result())
                finally:
                    executor.shutdown(wait=True, cancel_futures=True)
            failed_keys = {it.key: why for it, why in file_failures}
            copied = {}
            for it, rep in duplicates:
                if rep.key in failed_keys:
                    file_failures.append((it, failed_keys[rep.key]))
                elif values.get(rep.key):
                    copied[it.key] = values[rep.key]
            if copied:
                save_cache(cfg["cache"], copied.items(), fingerprint)
                cache.update({(fingerprint, key): uk for key, uk in copied.items()})
                values.update(copied)
            if ql_settings["enabled"]:
                quality_keys.update(quality_loop_file(
                    cfg, glossary, rel, items, values, fresh_keys, manual_keys,
                    ql_settings, fingerprint, cache, after_lines))
                # Duplicates copy their representative's text: keep them in sync
                # with quality-loop improvements.
                for it, rep in duplicates:
                    if rep.key in values and values.get(it.key) != values[rep.key]:
                        values[it.key] = values[rep.key]
                        quality_keys.add(it.key)
        finally:
            # Written once per file (also on error): batches are already in the cache,
            # so an interrupted run loses no finished work and makes no repeat LLM calls.
            # fsync once per file (batches were flushed, not fsynced).
            sync_cache(cfg["cache"])
            write_values()
        failures.extend((rel, it, why) for it, why in file_failures)
        if tm_updates:
            save_translation_memory(tm_file, tm_updates, memory)
            for row in tm_updates:
                memory[tm_key(row["speaker"], row["en"])] = {
                    "uk": row["uk"], "key": row["key"], "file": row["file"]}
            tm_updates.clear()
        if fp_meta_dirty:
            save_fingerprints_meta(cfg, fp_meta)
            fp_meta_dirty = False
    if tm_suggestions:
        report = write_tm_review(cfg, tm_suggestions)
        print("tm: запозичено за мовцем+оригіналом: %d, на перевірку: %s"
              % (len(tm_suggestions), report), flush=True)
    if bank_matches:
        print("bank: збігів %d" % bank_matches, flush=True)
    tsv_path, keys_path = write_translation_failures(cfg, failures)
    print("неперекладені: %s; ключі: %s" % (tsv_path, keys_path), flush=True)
    for rel, it, why in failures:
        print("НЕ ПЕРЕКЛАДЕНО (%s): %s:%d key=%s %s: %s"
              % (why, rel, it.line + 1, it.key, it.speaker, it.source))
    print("translate: готово, невдалих рядків: %d" % len(failures))
    if failures:
        print("повторіть невдалі рядки іншою моделлю: "
              "pipeline.py translate --keys %s --config <інший конфіг>" % keys_path,
              flush=True)
        sys.exit(2)


def cmd_scan(cfg, args):
    total = done = chars = 0
    variables = {}
    for path, _ in tl_files(cfg, args.only):
        for it in parse(read_text(path), get_tl_language(cfg))[1]:
            total += 1
            done += it.done
            chars += len(it.source)
            for v in re.findall(r"(?<!\[)\[([^\[\]!]+)(?:![a-z]+)?\]", it.source):
                variables[v] = variables.get(v, 0) + 1
    print("рядків: %d, перекладено: %d, символів оригіналу: %d" % (total, done, chars))
    for v, n in sorted(variables.items(), key=lambda x: -x[1])[:60]:
        print("  [%s]: %d" % (v, n))
