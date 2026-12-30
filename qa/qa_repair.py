"""Import and validate suggested Ukrainian repairs from the QA judge.

The module is deliberately GPU-free: it only reads the judge JSONL cache and,
when requested, applies validated overrides through pipeline.cmd_translate.
"""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from collections import Counter
from types import SimpleNamespace

import pipeline as P
from . import qa_judge as Q


ROOT = Path(P.ROOT)
DEFAULT_JUDGEMENTS = ROOT / "cache" / "qa_judgements.jsonl"
DEFAULT_OUT = ROOT / "build" / "qa_repairs.tsv"
DEFAULT_KEYS_OUT = ROOT / "build" / "qa_repair_keys.txt"
TSV_COLUMNS = (
    "key", "file", "line", "speaker", "status", "reason", "old_uk",
    "new_uk", "model", "comment",
)
LATIN = re.compile(r"[A-Za-z]")
CYRILLIC = re.compile(r"[А-Яа-яІіЇїЄєҐґ]")


def _root_path(value):
    """Resolve a CLI path relative to the project root, not the caller cwd."""
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def parse_verdicts(value):
    """Return a stable, duplicate-free list of verdict names."""
    if value is None:
        return ["major"]
    values = value.split(",") if isinstance(value, str) else value
    result = []
    for item in values:
        name = str(item).strip()
        if name and name not in result:
            result.append(name)
    return result


def normalize_candidate(record):
    """Normalize a judge suggestion to a Ren'Py literal body."""
    text = record.get("suggested_uk", "")
    if not isinstance(text, str):
        text = ""
    text = text.replace("\r", " ").replace("\n", " ").strip()
    return re.sub(r'(?<!\\)"', r'\\"', text)


def _judgement_index(judgements):
    index = {}
    for record in judgements.values():
        if isinstance(record, dict) and isinstance(record.get("key"), str):
            index.setdefault(record["key"], []).append(record)
    return index


def _matching_record(row, index, allowed):
    """Choose the newest current-text judgement, ignoring stale uk_sha1 rows."""
    matches = []
    for order, record in enumerate(index.get(row["key"], [])):
        if record.get("uk_sha1") != row["uk_sha1"]:
            continue
        if record.get("verdict") not in allowed:
            continue
        # load_judgements keeps the latest record for each identity.  Timestamp
        # also handles different judge/rubric identities for the same key.
        matches.append((str(record.get("ts", "")), order, record))
    if not matches:
        return None
    return max(matches, key=lambda item: (item[0], item[1]))[2]


def select_candidates(rows, judgements, verdicts="major", limit=None):
    """Select current major/minor/etc. rows before applying --limit."""
    allowed = set(parse_verdicts(verdicts))
    if limit is not None and limit < 0:
        raise ValueError("limit не може бути від'ємним")
    if limit == 0:
        return []
    index = _judgement_index(judgements)
    selected = []
    for row in rows:
        record = _matching_record(row, index, allowed)
        if record is None:
            continue
        selected.append((row, record))
        if limit is not None and len(selected) >= limit:
            break
    return selected


def validate_candidate(cfg, row, candidate, min_ratio=0.6, max_ratio=2.2):
    """Apply the existing repair filters and strict pipeline validation."""
    current = row["uk"]
    if not candidate:
        return "rejected", "empty"
    if candidate == current:
        return "rejected", "same"
    ratio = len(candidate) / max(1, len(current))
    if ratio < min_ratio or ratio > max_ratio:
        return "rejected", "length"
    if LATIN.search(row["en"]) and not CYRILLIC.search(candidate):
        return "rejected", "no_cyrillic"
    errors = P.line_errors(
        row["en"], candidate, cfg, row["speaker"], manual=False)
    if errors:
        return "rejected", "validator: " + errors[0]
    return "accepted", ""


def evaluate_candidates(cfg, selected, min_ratio=0.6, max_ratio=2.2):
    """Validate selected suggestions and attach accepted/rejected statuses."""
    if min_ratio < 0 or max_ratio < min_ratio:
        raise ValueError("некоректні межі довжини")
    entries = []
    for row, record in selected:
        candidate = normalize_candidate(record)
        status, reason = validate_candidate(
            cfg, row, candidate, min_ratio, max_ratio)
        entries.append({
            "row": row, "record": record, "candidate": candidate,
            "status": status, "reason": reason,
        })
    return entries


def generate_rejected(cfg, entries, min_ratio=0.6, max_ratio=2.2):
    """Generate full replacements only for rejected candidates.

    Each adapter item keeps the judge row identity and current UK text.  The
    current pair is also appended to the context because pipeline.translate_batch
    builds its own line payload; the old rejection reason is passed as `note`.
    """
    glossary_value = cfg.get("glossary")
    if isinstance(glossary_value, dict):
        glossary = json.dumps(glossary_value, ensure_ascii=False)
    elif glossary_value and Path(glossary_value).is_file():
        glossary = P.read_text(glossary_value)
    else:
        glossary = "{}"
    accepted = 0
    for entry in entries:
        if entry["status"] != "rejected":
            continue
        row = entry["row"]
        old_reason = entry["reason"]
        entry["original_reason"] = old_reason
        item = P.Item(row["key"], row["en"], row["speaker"], row["line"],
                      None, row["uk"])
        context = list(row.get("context", []))
        context.append({
            "speaker": row["speaker"], "en": row["en"],
            "uk": row["uk"], "current_uk": row["uk"],
            "role": "current_translation",
        })
        failures = []
        file_glossary = glossary + "\nCurrent script file: " + row["file"]
        try:
            got = P.translate_batch(
                cfg, file_glossary, [item], context, cfg.get("retries", 3),
                failures, notes={item.key: old_reason})
        except SystemExit as exc:
            entry["status"], entry["reason"] = "rejected", "generate: LLM exit %s" % (exc.code,)
            raise
        except (ValueError, KeyError, TypeError) as exc:
            entry["status"], entry["reason"] = "rejected", "generate: " + str(exc)
            continue
        if item.key not in got:
            detail = failures[0][1] if failures else "no result"
            entry["status"], entry["reason"] = "rejected", "generate: " + detail
            continue
        # translate_batch/restore already returns an escaped Ren'Py literal
        # body. normalize_candidate escapes only previously unescaped quotes.
        candidate = normalize_candidate({"suggested_uk": got[item.key]})
        entry["candidate"] = candidate
        status, reason = validate_candidate(
            cfg, row, candidate, min_ratio, max_ratio)
        if status == "rejected":
            if reason.startswith("validator:"):
                reason = "generate/validator: " + reason[len("validator:"):].lstrip()
            else:
                reason = "generate: " + reason
        entry["status"], entry["reason"] = status, reason
        entry["generated"] = True
        accepted += status == "accepted"
    return accepted


def prepare_candidates(cfg, rows, judgements, verdicts="major", limit=None,
                       min_ratio=0.6, max_ratio=2.2):
    """Convenience API for callers and GPU-free tests."""
    selected = select_candidates(rows, judgements, verdicts, limit=limit)
    return evaluate_candidates(cfg, selected, min_ratio, max_ratio)


def write_tsv(path, entries):
    """Write the repair review report atomically as UTF-8 TSV."""
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output, fieldnames=list(TSV_COLUMNS), delimiter="\t", lineterminator="\n")
    writer.writeheader()
    for entry in entries:
        row, record = entry["row"], entry["record"]
        writer.writerow({
            "key": row["key"], "file": row["file"], "line": row["line"],
            "speaker": row["speaker"], "status": entry["status"],
            "reason": entry["reason"], "old_uk": row["uk"],
            "new_uk": entry["candidate"], "model": record.get("model", ""),
            "comment": record.get("comment", ""),
        })
    P.write_atomic(Path(path), output.getvalue())


def _translate_config(cfg, manual_path):
    """Adapt in-memory/custom-path configs for pipeline.cmd_translate.

    The normal CLI config already contains Path objects and the default manual
    path, so the original object is passed through unchanged.
    """
    manual_path = Path(manual_path)
    try:
        if (isinstance(cfg.get("workspace"), Path)
                and isinstance(cfg.get("cache"), Path)
                and isinstance(cfg.get("glossary"), Path)
                and P.manual_cache_path(cfg).resolve() == manual_path.resolve()):
            return cfg, None
    except (KeyError, OSError, TypeError, ValueError):
        pass

    view = dict(cfg)
    for name in ("workspace", "cache", "glossary", "sdk_dir", "fonts_dir",
                 "build_dir", "test_game_dir", "unrpa"):
        if isinstance(view.get(name), str):
            view[name] = Path(view[name])
    temporary_glossary = None
    if isinstance(view.get("glossary"), dict):
        fd, name = tempfile.mkstemp(prefix="qa_repair_glossary_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(view["glossary"], stream, ensure_ascii=False)
        temporary_glossary = Path(name)
        view["glossary"] = temporary_glossary
    return view, temporary_glossary


def apply_entries(cfg, entries, manual_path, keys_path, only=None):
    """Append manual overrides and apply all accepted keys without an LLM."""
    manual_path, keys_path = Path(manual_path), Path(keys_path)
    accepted = [entry for entry in entries if entry["status"] == "accepted"]
    # A key identifies a manual override globally.  Keep the last candidate if
    # malformed input happens to contain the same key more than once.
    by_key, order = {}, []
    for entry in accepted:
        key = entry["row"]["key"]
        if key not in by_key:
            order.append(key)
        by_key[key] = entry

    manual = P.load_manual(manual_path)
    records = []
    for key in order:
        candidate = by_key[key]["candidate"]
        if manual.get(key) == candidate:
            continue
        records.append({"key": key, "uk": candidate})
        manual[key] = candidate
    if records:
        Q.append_jsonl(manual_path, records)

    P.write_atomic(keys_path, "".join(key + "\n" for key in order))
    if not order:
        return {"manual_added": 0, "keys": 0, "applied": False}

    translate_cfg, temporary_glossary = _translate_config(cfg, manual_path)
    translate_args = SimpleNamespace(
        limit=None, keys=str(keys_path), force=False, only=only)
    # cmd_translate reads manual overrides through manual_cache_path(cfg).
    # Patch that lookup only for this in-process call so an arbitrary --manual
    # PATH (not just a file named manual.jsonl) works without changing pipeline.py.
    original_manual_cache_path = P.manual_cache_path
    P.manual_cache_path = lambda _cfg, path=manual_path: path
    try:
        try:
            P.cmd_translate(translate_cfg, translate_args)
        except SystemExit as exc:
            if exc.code not in (0, None):
                print("Помилка --apply: pipeline.cmd_translate exit %s" % (exc.code,),
                      file=sys.stderr, flush=True)
            raise
    finally:
        P.manual_cache_path = original_manual_cache_path
        if temporary_glossary is not None:
            try:
                temporary_glossary.unlink()
            except OSError:
                pass
    return {"manual_added": len(records), "keys": len(order), "applied": True}


def run(cfg, judgements_path=DEFAULT_JUDGEMENTS, manual_path=None,
        out_path=DEFAULT_OUT, verdicts="major", only=None, limit=None,
        min_ratio=0.6, max_ratio=2.2, apply=False, keys_out=DEFAULT_KEYS_OUT,
        dry_run=False, generate=False):
    """Collect, validate, optionally write/apply repairs; return statistics."""
    if limit is not None and limit < 0:
        raise ValueError("limit не може бути від'ємним")
    if manual_path is None:
        manual_path = P.manual_cache_path(cfg)
    judgements_path = Path(judgements_path)
    manual_path = Path(manual_path)
    out_path, keys_out = Path(out_path), Path(keys_out)
    rows = Q.collect_rows(cfg, only=only)
    judgements = Q.load_judgements(judgements_path)
    entries = prepare_candidates(
        cfg, rows, judgements, verdicts=verdicts, limit=limit,
        min_ratio=min_ratio, max_ratio=max_ratio)
    generated = 0
    if generate and not dry_run:
        try:
            generated = generate_rejected(cfg, entries, min_ratio, max_ratio)
        except BaseException:
            # die()/SystemExit must not discard the report or earlier generations.
            write_tsv(out_path, entries)
            raise
    accepted = sum(entry["status"] == "accepted" for entry in entries)
    rejected = len(entries) - accepted
    reasons = Counter(entry["reason"] for entry in entries if entry["reason"])
    verdict_names = parse_verdicts(verdicts)
    label = ",".join(verdict_names) if verdict_names else "major"
    print("усього %s: %d; accepted: %d; rejected: %d" %
          (label, len(entries), accepted, rejected), flush=True)
    print("Топ причин відмов:", flush=True)
    if reasons:
        for reason, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0]))[:10]:
            print("  %s | %d" % (reason, count), flush=True)
    else:
        print("  (немає)", flush=True)

    stats = {
        "total": len(entries), "accepted": accepted, "rejected": rejected,
        "reasons": reasons, "entries": entries, "dry_run": dry_run,
        "manual_path": manual_path, "out_path": out_path, "keys_path": keys_out,
        "manual_added": 0, "keys": 0, "applied": False,
    }
    if generate:
        stats["generate"] = True
        stats["generated"] = generated
    if dry_run:
        print("Dry-run: TSV, manual, keys і .rpy не записуються", flush=True)
        return stats

    write_tsv(out_path, entries)
    print("TSV: %s" % out_path, flush=True)
    if apply:
        stats.update(apply_entries(cfg, entries, manual_path, keys_out, only=only))
        print("manual: %s; keys: %s" % (manual_path, keys_out), flush=True)
    return stats


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", help="шлях до конфігурації")
    parser.add_argument("--profile", help="назва профілю")
    parser.add_argument("--judgements", help="шлях до qa_judgements.jsonl")
    parser.add_argument("--manual", help="шлях до manual.jsonl")
    parser.add_argument("--out", help="шлях до TSV-звіту")
    parser.add_argument("--verdicts", default="major", help="кома-список вердиктів")
    parser.add_argument("--only", action="append", help="маска файлів; можна кілька")
    parser.add_argument("--limit", type=int, help="максимум відібраних рядків")
    parser.add_argument("--min-ratio", type=float, default=0.6)
    parser.add_argument("--max-ratio", type=float, default=2.2)
    parser.add_argument("--apply", action="store_true", help="застосувати прийняті правки")
    parser.add_argument("--keys-out", help="шлях до keys-файлу")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--generate", action="store_true",
                        help="згенерувати повний UK-текст для rejected-кандидатів")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if args.limit is not None and args.limit < 0:
        parser.error("--limit не може бути від'ємним")
    if args.min_ratio < 0 or args.max_ratio < args.min_ratio:
        parser.error("некоректні --min-ratio/--max-ratio")

    config_path = P.find_profile_config(args.profile) if args.profile else args.config
    if not config_path:
        config_path = ROOT / "config.json"
    else:
        config_path = _root_path(config_path)
    cfg = P.load_config(config_path)
    judgements_path = (_root_path(args.judgements) if args.judgements
                       else DEFAULT_JUDGEMENTS)
    manual_path = _root_path(args.manual) if args.manual else P.manual_cache_path(cfg)
    out_path = _root_path(args.out) if args.out else DEFAULT_OUT
    keys_out = _root_path(args.keys_out) if args.keys_out else DEFAULT_KEYS_OUT
    return run(
        cfg, judgements_path=judgements_path, manual_path=manual_path,
        out_path=out_path, verdicts=args.verdicts, only=args.only, limit=args.limit,
        min_ratio=args.min_ratio, max_ratio=args.max_ratio, apply=args.apply,
        keys_out=keys_out, dry_run=args.dry_run, generate=args.generate)


if __name__ == "__main__":
    main()
