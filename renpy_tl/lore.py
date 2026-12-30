"""Per-character lore generation (map-reduce) and profile lore helpers."""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .canonical import (apply_canonical, apply_canonical_entry, build_canonical,
                        canonical_entry_for_key)
from .common import RATE_LIMIT_WAIT, die, get_tl_language, read_text, write_atomic
from .llm import lore_path, load_lore, parse_lore, read_lore_text, tl_files
from .parser import parse, translatable

LORE_RUBRIC_VERSION = "lore-v2"
DEFAULT_MIN_LINES = 20
DEFAULT_MAX_LINES = 240
DEFAULT_CHUNK_LINES = 80
DEFAULT_CHUNK_CHARS = 9000
DEFAULT_MAX_FACTS = 80
EXCLUDED_SPEAKERS = frozenset({"narrator", "UI", ""})
REVIEW_COLUMNS = ("key", "status", "speakers", "lines", "chunks", "uk", "gender", "role")

MAP_SYSTEM = """You read raw dialogue lines of ONE character from an English visual novel.
Extract only verifiable facts useful for translating that character into Ukrainian.
Return JSON: {"facts": [{"fact": "...", "quote": "..."}]}.
Rules:
- Each fact is one short English sentence about this character: in-world name or title if stated, gender, role/profession, relationships to other named people or speaker codes, how they address others and how others address them, speech style/register/quirks, recurring terms or nicknames.
- "quote" MUST be a contiguous substring copied verbatim from the provided lines of that same character (one short fragment, 1-12 words). It is checked automatically against the source lines; a fact whose quote is missing or not found is discarded.
- Never merge information from two different lines or from lines of other characters.
- Use only what the lines support, never invent. Do not translate, no Ukrainian text.
- At most 15 facts; return an empty list if nothing is established.
"""

REDUCE_SYSTEM = """You compile a compact Ukrainian lore card for ONE character of a visual novel from English fact notes collected from that character's lines.
Return JSON with exactly these string fields: uk, title, gender, role, relations, address_to, voice, notes, source.
Rules:
- uk: Ukrainian name/title as the translation should write it; title: short epithet if any.
- gender: "чоловіча" or "жіноча" if established, else "".
- role: one short phrase; relations: who they are to other characters; address_to: how they address others and how others address them; voice: speech style and register; notes: anything else important for translation (fixed expressions, taboos, ambiguity).
- source: exactly "auto".
- Use only the given facts; leave unknown fields empty. Total length 60-120 words, Ukrainian.
"""

MAP_SCHEMA = {
    "type": "object", "required": ["facts"], "additionalProperties": False,
    "properties": {"facts": {
        "type": "array", "maxItems": 20,
        "items": {
            "type": "object", "required": ["fact", "quote"],
            "additionalProperties": False,
            "properties": {"fact": {"type": "string"}, "quote": {"type": "string"}},
        },
    }},
}
REDUCE_FIELDS = ("uk", "title", "gender", "role", "relations",
                 "address_to", "voice", "notes", "source")
REDUCE_SCHEMA = {
    "type": "object", "required": list(REDUCE_FIELDS), "additionalProperties": False,
    "properties": {field: {"type": "string"} for field in REDUCE_FIELDS},
}


def lore_cache_path(cfg):
    cache = cfg.get("cache")
    base = Path(cache).parent if cache else Path(cfg.get("build_dir", "build"))
    return base / "lore_chunks.jsonl"


def lore_review_path(cfg, out=None):
    if out:
        return Path(out)
    return Path(cfg.get("build_dir", "build")) / "lore_review.tsv"


def _character_codes(key):
    return [part.strip() for part in str(key).split(",") if part.strip()]


def _code_map(glossary, lore):
    mapping = {}
    for source in ((glossary or {}).get("characters"), (lore or {}).get("characters")):
        if not isinstance(source, dict):
            continue
        for key in sorted(source):
            for code in _character_codes(key):
                mapping.setdefault(code, key)
    return mapping


def collect_dialogue(cfg, glossary, lore, only=None):
    """Group translated-source lines by character key; drop narrator/UI."""
    mapping = _code_map(glossary, lore)
    groups = {}
    for path, rel in tl_files(cfg, only):
        items = parse(read_text(path), get_tl_language(cfg))[1]
        for item in items:
            speaker = (item.speaker or "").strip()
            if speaker in EXCLUDED_SPEAKERS:
                continue
            if not translatable(item.source):
                continue
            key = mapping.get(speaker, speaker)
            group = groups.setdefault(key, {"speakers": set(), "lines": []})
            group["speakers"].add(speaker)
            group["lines"].append(item.source)
    return groups


def sample_lines(lines, max_lines):
    """Pick up to max_lines evenly spaced lines, preserving order (None = all)."""
    limit = int(max_lines) if max_lines else 0
    count = len(lines)
    if limit <= 0 or count <= limit:
        return list(lines)
    indices = sorted({min(count - 1, (i * count) // limit) for i in range(limit)})
    return [lines[i] for i in indices]


def chunk_lines(lines, max_lines=DEFAULT_CHUNK_LINES, max_chars=DEFAULT_CHUNK_CHARS):
    """Split dialogue lines into chunks bounded by count and size."""
    chunks, current, size = [], [], 0
    for line in lines:
        line_len = len(line) + 1
        if current and (len(current) >= max_lines or size + line_len > max_chars):
            chunks.append(current)
            current, size = [], 0
        current.append(line)
        size += line_len
    if current:
        chunks.append(current)
    return chunks


def load_lore_cache(path):
    cache = {}
    path = Path(path)
    if not path.is_file():
        return cache
    for raw in path.read_bytes().splitlines():
        try:
            row = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(row, dict) and isinstance(row.get("hash"), str) \
                and isinstance(row.get("facts"), list):
            facts = []
            for item in row["facts"]:
                if isinstance(item, dict) \
                        and isinstance(item.get("fact"), str) \
                        and isinstance(item.get("quote"), str):
                    facts.append({"fact": item["fact"], "quote": item["quote"]})
            cache[row["hash"]] = facts
    return cache


def append_lore_cache(path, records):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell():
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                stream.seek(0, os.SEEK_END)
                stream.write(b"\n")
        for record in records:
            stream.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())


def chunk_identity(model, key, lines):
    payload = {
        "rubric": LORE_RUBRIC_VERSION,
        "model": model,
        "key": key,
        "lines": lines,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(encoded).hexdigest()


def _parse_json_content(content):
    content = re.sub(r"(?s)<think.*?</think>", "", content or "")
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < start:
        raise ValueError("відповідь не містить JSON")
    return json.loads(content[start:end + 1])


def chat_json(cfg, system, user, schema):
    """OpenAI-compatible JSON chat call with retries (map/reduce transport)."""
    llm = cfg["llm"]
    body = {
        "model": llm["model"], "temperature": llm.get("temperature", 0.3),
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
    }
    if llm.get("json_schema", True):
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "lore", "strict": True,
                                                   "schema": schema}}
    body.update(llm.get("extra_body", {}))
    key = llm.get("api_key")
    env_name = llm.get("api_key_env")
    if not key and env_name:
        key = os.environ.get(env_name, "").strip()
        if not key:
            die("немає API-ключа у змінній середовища %s" % env_name)
    if not key:
        key = "none"
    req = urllib.request.Request(
        llm["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    local = re.match(r"https?://(localhost|127\.)", llm["base_url"])
    opener = urllib.request.build_opener(*([urllib.request.ProxyHandler({})] if local else []))
    attempts = max(1, int(cfg.get("retries", 3)))
    rate_retries = max(0, int(llm.get("rate_limit_retries", 8)))
    rate_wait = float(llm.get("rate_limit_wait", RATE_LIMIT_WAIT))
    attempt = 0
    while True:
        try:
            with opener.open(req, timeout=llm.get("timeout", 600)) as response:
                content = json.load(response)["choices"][0]["message"]["content"]
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if e.code == 429 and rate_retries > 0:
                rate_retries -= 1
                headers = getattr(e, "headers", None)
                retry_after = headers.get("Retry-After") if headers is not None else None
                try:
                    wait = float(retry_after)
                except (TypeError, ValueError):
                    wait = rate_wait
                time.sleep(wait)
                continue
            if (500 <= e.code < 600 or e.code == 429) and attempt + 1 < attempts:
                time.sleep(min(2 ** attempt, 30))
                attempt += 1
                continue
            die("LLM відповіла %s після %d спроб: %s"
                % (e.code, attempt + 1, detail))
        except (urllib.error.URLError, OSError) as e:
            if attempt + 1 >= attempts:
                die("LLM недоступна: %s" % e)
            time.sleep(min(2 ** attempt, 30))
            attempt += 1
    return _parse_json_content(content)


def _normalize_evidence(text):
    return " ".join(str(text or "").split()).casefold()


def evidence_supported(quote, lines):
    """Return True when quote occurs verbatim (whitespace/case-insensitive)."""
    needle = _normalize_evidence(quote)
    if not needle:
        return False
    return any(needle in _normalize_evidence(line) for line in (lines or ()))


def _validate_map(result, lines=None):
    """Validate map facts; drop facts without a verbatim quote from lines."""
    facts = result.get("facts") if isinstance(result, dict) else None
    if not isinstance(facts, list):
        raise ValueError("map: очікується список facts")
    cleaned, rejected = [], 0
    for item in facts:
        if not isinstance(item, dict):
            rejected += 1
            continue
        fact = " ".join(str(item.get("fact") or "").split())
        quote = " ".join(str(item.get("quote") or "").split())
        if not fact or not quote or (lines is not None and not evidence_supported(quote, lines)):
            rejected += 1
            continue
        cleaned.append({"fact": fact, "quote": quote})
    unique, seen = [], set()
    for item in cleaned:
        key = _normalize_evidence(item["fact"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique[:20], rejected


def _validate_reduce(result):
    if not isinstance(result, dict):
        raise ValueError("reduce: очікується об'єкт")
    entry = {}
    for field in REDUCE_FIELDS:
        value = result.get(field)
        if not isinstance(value, str):
            raise ValueError("reduce: поле %s має бути рядком" % field)
        entry[field] = " ".join(value.split()) if field != "notes" else value.strip()
    entry["source"] = "auto"
    return entry


def _existing_entry(lore, key):
    chars = (lore or {}).get("characters")
    if isinstance(chars, dict):
        entry = chars.get(key)
        if isinstance(entry, dict):
            return entry
    return None


def merge_lore(existing, generated, keys=()):
    """Merge generated character cards; keep manual entries and other sections."""
    out = dict(existing) if isinstance(existing, dict) else {}
    chars = {}
    old_chars = out.get("characters")
    if isinstance(old_chars, dict):
        chars = dict(old_chars)
    for key in keys:
        entry = chars.get(key)
        if isinstance(entry, dict) and entry.get("manual") is True:
            continue
        if key in generated:
            chars[key] = generated[key]
    out["characters"] = {key: chars[key] for key in sorted(chars)}
    return out


def generate_lore(cfg, chat=chat_json, only=None, force=False, limit=None,
                  min_lines=None, glossary=None, existing=None, review_path=None,
                  lore_out=None):
    """Build per-character lore cards and write lore.json + review TSV."""
    if min_lines is None:
        min_lines = int(cfg.get("lore_min_lines", DEFAULT_MIN_LINES))
    if not isinstance(cfg.get("cache"), Path) and not cfg.get("cache"):
        die("lore: немає cache у конфігу")
    if glossary is None:
        glossary_text = read_text(cfg["glossary"]) if cfg.get("glossary") else "{}"
        try:
            glossary = json.loads(glossary_text)
        except ValueError as e:
            die("glossary: некоректний JSON (%s)" % e)
        if not isinstance(glossary, dict):
            glossary = {}
    # Canonical metadata is deterministic and must be available before any
    # map/reduce request. Missing game_dir simply produces an empty table.
    canonical = build_canonical(cfg, glossary, force=force)
    reload_existing = existing is None
    if reload_existing:
        existing = {}
        lore_text = read_lore_text(cfg)
        if lore_text is not None:
            existing = parse_lore(lore_text, str(lore_path(cfg)))
    model = cfg.get("llm", {}).get("model", "")
    cache_path = lore_cache_path(cfg)
    cache = {} if force else load_lore_cache(cache_path)
    groups = collect_dialogue(cfg, glossary, existing, only=only)
    budget = None if limit is None else max(0, int(limit))
    generated, rows, new_records = {}, [], []
    stats = {"characters": 0, "generated": 0, "manual": 0, "below_min": 0,
             "pending": 0, "no_evidence": 0, "chunks": 0, "llm_calls": 0,
             "rejected_facts": 0, "errors": 0}
    for key in sorted(groups):
        group = groups[key]
        lines = group["lines"]
        speakers = sorted(group["speakers"])
        row = {"key": key, "status": "", "speakers": ",".join(speakers),
               "lines": len(lines), "chunks": 0, "uk": "", "gender": "", "role": ""}
        stats["characters"] += 1
        entry = _existing_entry(existing, key)
        canonical_entry = canonical_entry_for_key(key, canonical)
        is_manual = isinstance(entry, dict) and entry.get("manual") is True
        if canonical_entry and canonical_entry.get("kind") == "generic" and not is_manual:
            # Generic speaker codes never reach the LLM; their card is a fixed
            # template and therefore remains stable across runs.
            generated[key] = apply_canonical_entry(key, entry or {}, canonical)
            row.update({"status": "canonical",
                        "uk": generated[key].get("uk", ""),
                        "gender": generated[key].get("gender", ""),
                        "role": generated[key].get("role", "")})
            rows.append(row)
            continue
        if len(lines) < min_lines:
            row["status"] = "below_min"
            stats["below_min"] += 1
            print("  %s: %s (%d рядків)" % (key, row["status"], len(lines)), flush=True)
            rows.append(row)
            continue
        entry = _existing_entry(existing, key)
        if isinstance(entry, dict) and entry.get("manual") is True:
            row.update({"status": "manual", "uk": entry.get("uk", ""),
                        "gender": entry.get("gender", ""), "role": entry.get("role", "")})
            stats["manual"] += 1
            print("  %s: %s (%d рядків)" % (key, row["status"], len(lines)), flush=True)
            rows.append(row)
            continue
        sampled = sample_lines(lines, int(cfg.get("lore_max_lines", DEFAULT_MAX_LINES)))
        chunks = chunk_lines(sampled, int(cfg.get("lore_chunk_lines", DEFAULT_CHUNK_LINES)),
                             int(cfg.get("lore_chunk_chars", DEFAULT_CHUNK_CHARS)))
        row["chunks"] = len(chunks)
        facts, pending = [], False
        try:
            for chunk in chunks:
                identity = chunk_identity(model, key, chunk)
                if identity not in cache:
                    if budget is not None and budget <= 0:
                        pending = True
                        break
                    user = json.dumps({"character": key, "speakers": speakers,
                                       "lines": chunk}, ensure_ascii=False)
                    result = chat(cfg, MAP_SYSTEM, user, MAP_SCHEMA)
                    stats["llm_calls"] += 1
                    facts_chunk, rejected = _validate_map(result, chunk)
                    stats["rejected_facts"] += rejected
                    cache[identity] = facts_chunk
                    new_records.append({"hash": identity, "facts": facts_chunk})
                    if budget is not None:
                        budget -= 1
                    stats["chunks"] += 1
                facts.extend(cache[identity])
        except (ValueError, SystemExit, KeyError, TypeError) as e:
            row["status"] = "error: " + str(e).replace("\t", " ").replace("\n", " ")[:160]
            stats["errors"] += 1
            print("  %s: %s (%d рядків)" % (key, row["status"], len(lines)), flush=True)
            rows.append(row)
            continue
        if new_records:
            append_lore_cache(cache_path, new_records)
            new_records = []
        if pending:
            row["status"] = "pending"
            stats["pending"] += 1
            print("  %s: %s (%d рядків)" % (key, row["status"], len(lines)), flush=True)
            rows.append(row)
            continue
        if not facts:
            row["status"] = "no_evidence"
            stats["no_evidence"] += 1
            print("  %s: %s (%d рядків)" % (key, row["status"], len(lines)), flush=True)
            rows.append(row)
            continue
        unique_facts, seen_facts = [], set()
        for item in facts:
            fact_key = _normalize_evidence(item.get("fact"))
            if fact_key in seen_facts:
                continue
            seen_facts.add(fact_key)
            unique_facts.append(item)
            if len(unique_facts) >= DEFAULT_MAX_FACTS:
                break
        try:
            reduce_payload = {"character": key, "speakers": speakers,
                              "facts": ['%s [quote: "%s"]' % (item["fact"], item["quote"])
                                        for item in unique_facts]}
            canonical_entry = canonical_entry_for_key(key, canonical)
            if canonical_entry and canonical_entry.get("kind") == "named":
                reduce_payload["canonical"] = (
                    "Canonical name (use exactly): %s; gender: %s"
                    % (canonical_entry.get("name", ""),
                       canonical_entry.get("gender", "")))
            result = chat(cfg, REDUCE_SYSTEM,
                          json.dumps(reduce_payload, ensure_ascii=False),
                          REDUCE_SCHEMA)
            stats["llm_calls"] += 1
            generated[key] = apply_canonical_entry(
                key, _validate_reduce(result), canonical)
            row.update({"status": "generated", "uk": generated[key]["uk"],
                        "gender": generated[key]["gender"], "role": generated[key]["role"]})
            stats["generated"] += 1
        except (ValueError, SystemExit, KeyError, TypeError) as e:
            row["status"] = "error: " + str(e).replace("\t", " ").replace("\n", " ")[:160]
            stats["errors"] += 1
        rows.append(row)
    if new_records:
        append_lore_cache(cache_path, new_records)
    if reload_existing:
        fresh_text = read_lore_text(cfg)
        if fresh_text is not None and fresh_text.strip():
            existing = parse_lore(fresh_text, str(lore_path(cfg)))
    merged = merge_lore(existing, generated, keys=groups.keys())
    if isinstance(merged.get("characters"), dict):
        # This also repairs previously generated auto cards; manual cards are
        # returned unchanged by apply_canonical_entry.
        merged["characters"] = apply_canonical(merged["characters"], canonical)
    target = Path(lore_out) if lore_out else lore_path(cfg)
    if target is None:
        die("lore: немає шляху lore.json (задайте lore у конфігу або glossary)")
    write_atomic(target, json.dumps(merged, ensure_ascii=False, indent=2) + "\n")
    write_review(review_path or lore_review_path(cfg), rows)
    stats["lore"] = str(target)
    return stats


def write_review(path, rows):
    path = Path(path)
    lines = ["\t".join(REVIEW_COLUMNS)]
    for row in rows:
        lines.append("\t".join(str(row.get(col, "")).replace("\t", " ").replace("\n", " ")
                                for col in REVIEW_COLUMNS))
    write_atomic(path, "\n".join(lines) + "\n")


def cmd_lore(cfg, args):
    stats = generate_lore(
        cfg,
        only=getattr(args, "only", None),
        force=getattr(args, "force", False),
        limit=getattr(args, "limit", None),
        review_path=getattr(args, "out", None),
    )
    print("lore: персонажів %d; згенеровано %d; ручних %d; нижче порогу %d; "
          "очікують %d; без доказів %d; чанків %d; викликів LLM %d; "
          "відкинуто фактів %d; помилок %d"
          % (stats["characters"], stats["generated"], stats["manual"],
             stats["below_min"], stats["pending"], stats["no_evidence"],
             stats["chunks"], stats["llm_calls"], stats["rejected_facts"],
             stats["errors"]))
    print("lore: записано %s" % stats["lore"])
