#!/usr/bin/env python3
"""Seed the shared translation bank with official Ren'Py UI translations.

Source: renpy/renpy @ <rev> (MIT), paths `launcher/game/tl/ukrainian/*.rpy|*.rpym`
and `tutorial/game/tl/ukrainian/*.rpy`. Stdlib + renpy_tl only; no absolute
paths are hardcoded.

Filters (in order): empty en/uk; proper names in en or uk (bank.has_proper_name);
uk without any Cyrillic letter [Ѐ-ӿ]; bank_key(en) == bank_key(uk).
Deduplication by bank_key(en): the FIRST occurrence wins, later variants are
counted as conflicts (both variants go to --report). Existing bank rows are
never overwritten. Output is written atomically, UTF-8 without BOM, LF,
sorted by (en, uk) — exactly like bank.sync_bank, so repeated runs are
idempotent.
"""
import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from renpy_tl.bank import bank_key, bank_path, has_proper_name, load_bank
from renpy_tl.cli import find_profile_config
from renpy_tl.common import die, load_config, read_text, write_atomic
from renpy_tl.llm import speaker_genders
from renpy_tl.parser import parse

CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")

# Deterministic order: launcher first, then tutorial; names sorted inside.
SOURCE_KINDS = (
    ("launcher", "launcher/game/tl/ukrainian"),
    ("tutorial", "tutorial/game/tl/ukrainian"),
)
SUFFIXES = (".rpy", ".rpym")


def _flat(text):
    """Make a string safe for a TSV cell (tabs and real newlines escaped)."""
    return (text or "").replace("\t", " ").replace("\r\n", "\\n") \
        .replace("\n", "\\n").replace("\r", "\\n")


# ---------- source collection ----------
def src_files(src):
    """Ordered [(label, Path)] from a local source copy; dies when absent."""
    out = []
    for _kind, rel in SOURCE_KINDS:
        directory = Path(src) / rel
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir(), key=lambda item: item.name):
            if path.is_file() and path.suffix in SUFFIXES:
                out.append(("%s/%s" % (rel, path.name), path))
    if not out:
        die("renpy_ui_bank: у %s немає жодної теки %s"
            % (src, " чи ".join(rel for _kind, rel in SOURCE_KINDS)))
    return out


def _http_get(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "renpy-ui-bank-tool"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def download_files(rev, cache_base):
    """Ordered [(label, Path)] downloaded/cached under cache_base/<rev>/."""
    rev_dir = Path(cache_base) / urllib.parse.quote(str(rev), safe="")
    labels = []
    for _kind, rel in SOURCE_KINDS:
        listing_cache = rev_dir / (rel + ".listing.json")
        entries = None
        if listing_cache.is_file():
            try:
                entries = json.loads(listing_cache.read_text(encoding="utf-8"))
            except ValueError:
                entries = None
        if entries is None:
            api = ("https://api.github.com/repos/renpy/renpy/contents/%s?ref=%s"
                   % (urllib.parse.quote(rel), urllib.parse.quote(str(rev))))
            entries = json.loads(_http_get(api).decode("utf-8"))
            if not isinstance(entries, list):
                die("renpy_ui_bank: GitHub API повернув неочікуваний список для %s" % rel)
            listing_cache.parent.mkdir(parents=True, exist_ok=True)
            listing_cache.write_text(json.dumps(entries, ensure_ascii=False),
                                     encoding="utf-8")
        dest = rev_dir / rel
        dest.mkdir(parents=True, exist_ok=True)
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("type") != "file":
                continue
            name = entry.get("name", "")
            if not name.endswith(SUFFIXES):
                continue
            target = dest / name
            if not target.is_file():
                raw = ("https://raw.githubusercontent.com/renpy/renpy/%s/%s/%s"
                       % (urllib.parse.quote(str(rev)), rel,
                          urllib.parse.quote(name)))
                target.write_bytes(_http_get(raw))
            labels.append(("%s/%s" % (rel, name), target))
    if not labels:
        die("renpy_ui_bank: GitHub не повернув жодного файлу .rpy/.rpym")
    labels.sort(key=lambda pair: (0 if pair[0].startswith("launcher/") else 1,
                                  pair[0]))
    return labels


# ---------- parsing and filtering ----------
def extract_pairs(files):
    """Return (pairs, stats, report_rows); pairs keep the file/appearance order."""
    pairs, report = [], []
    stats = {"empty": 0, "proper_names": 0, "no_cyrillic": 0, "same_text": 0}
    for label, path in files:
        try:
            text = read_text(path)
        except OSError as exc:
            die("renpy_ui_bank: не вдалося прочитати %s (%s)" % (path, exc))
        for item in parse(text, "ukrainian")[1]:
            en, uk = item.source.strip(), item.current.strip()
            if not en or not uk:
                stats["empty"] += 1
                continue
            if has_proper_name(en) or has_proper_name(uk):
                stats["proper_names"] += 1
                report.append(("proper_name", label, en, uk))
                continue
            if not CYRILLIC_RE.search(uk):
                stats["no_cyrillic"] += 1
                report.append(("no_cyrillic", label, en, uk))
                continue
            if bank_key(en) == bank_key(uk):
                stats["same_text"] += 1
                report.append(("same_text", label, en, uk))
                continue
            pairs.append((label, en, uk, item.speaker or ""))
    return pairs, stats, report


def merge_rows(existing_rows, pairs, genders):
    """Merge parsed pairs into existing bank rows; existing rows always win."""
    merged = {}
    for row in existing_rows:
        merged[bank_key(row.get("en", ""))] = dict(row)
    stats = {"added": 0, "kept": 0, "unchanged": 0, "conflicts": 0}
    accepted = {}
    conflict_report = []
    for label, en, uk, speaker in pairs:
        key = bank_key(en)
        first = accepted.get(key)
        if first is not None:
            if first[2] != uk:
                stats["conflicts"] += 1
                # Both variants, the accepted one first.
                conflict_report.append(("conflict", first[0], en, first[2]))
                conflict_report.append(("conflict", label, en, uk))
            continue
        accepted[key] = (label, en, uk, speaker)
    for label, en, uk, speaker in accepted.values():
        key = bank_key(en)
        existing = merged.get(key)
        gender = "" if speaker == "UI" else genders.get(speaker, "")
        if existing is not None:
            if existing.get("uk") == uk:
                stats["unchanged"] += 1
            else:
                stats["kept"] += 1
            continue
        stats["added"] += 1
        merged[key] = {"en": en, "uk": uk, "gender": gender}
    return merged, stats, conflict_report


def write_bank(target, merged):
    """Atomically rewrite the bank sorted by (en, uk), UTF-8 without BOM, LF."""
    rows = sorted(merged.values(),
                  key=lambda row: (row.get("en", ""), row.get("uk", "")))
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    write_atomic(target, text)


def write_keys(target, pairs, keys_out=None):
    """Write the sorted bank_key(en) list of accepted official pairs.

    The file lives next to the target bank (renpy_ui_bank_keys.txt) unless
    --keys-out overrides it; bank.sync_bank/prune_bank read it to exempt
    official UI rows from the word-count filter. UTF-8 without BOM, LF,
    atomic — repeated runs are idempotent.
    """
    path = (Path(keys_out) if keys_out
            else Path(target).with_name("renpy_ui_bank_keys.txt"))
    keys = sorted({bank_key(en) for _label, en, _uk, _speaker in pairs})
    write_atomic(path, "".join(key + "\n" for key in keys))
    return keys


# ---------- CLI ----------
def build_parser():
    parser = argparse.ArgumentParser(
        prog="renpy_ui_bank.py",
        description="Засівання спільного банку перекладів офіційними "
                    "UI-рядками Ren'Py (renpy/renpy, MIT).")
    parser.add_argument("--src", metavar="DIR",
                        help="локальна копія джерела (launcher/game/tl/ukrainian "
                             "та tutorial/game/tl/ukrainian); має пріоритет над --download")
    parser.add_argument("--download", action="store_true",
                        help="завантажити джерело через GitHub API + raw (кеш)")
    parser.add_argument("--rev", default="master",
                        help="ревізія/гілка для --download (типово master)")
    parser.add_argument("--cache", metavar="DIR",
                        help="база кешу для --download (типово <cache профілю>/renpy_ui_uk)")
    parser.add_argument("--out", metavar="FILE",
                        help="цільовий файл банку (перевизначає --profile/--config)")
    parser.add_argument("--profile", metavar="NAME",
                        help="взяти ціль із translation_bank конфігу профілю")
    parser.add_argument("--config", metavar="FILE",
                        help="взяти ціль із translation_bank вказаного конфігу")
    parser.add_argument("--report", metavar="FILE",
                        help="TSV-звіт відкинутих рядків (reason, file, en, uk)")
    parser.add_argument("--keys-out", metavar="FILE",
                        help="шлях файлу ключів офіційних рядків (типово "
                             "renpy_ui_bank_keys.txt поруч із цільовим банком)")
    parser.add_argument("--dry-run", action="store_true",
                        help="нічого не писати, лише друк лічильників")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not args.src and not args.download:
        die("renpy_ui_bank: вкажіть --src DIR або --download")

    cfg = None
    if args.profile:
        cfg = load_config(find_profile_config(args.profile))
    elif args.config:
        cfg = load_config(args.config)

    if args.out:
        target = Path(args.out)
    else:
        if cfg is None:
            die("renpy_ui_bank: вкажіть --profile NAME, --config FILE або --out FILE")
        target = bank_path(cfg)
        if target is None:
            die("renpy_ui_bank: translation_bank не задано в конфігу "
                "(або вкажіть --out)")

    if args.src:
        files = src_files(args.src)
    else:
        if args.cache:
            cache_base = Path(args.cache)
        elif cfg is not None and cfg.get("cache"):
            cache_base = Path(cfg["cache"]).parent / "renpy_ui_uk"
        else:
            cache_base = ROOT / "cache" / "renpy_ui_uk"
        files = download_files(args.rev, cache_base)

    genders = {}
    if cfg is not None:
        glossary_file = cfg.get("glossary")
        if glossary_file and Path(glossary_file).is_file():
            genders = speaker_genders(read_text(glossary_file))

    pairs, stats, report = extract_pairs(files)
    existing = load_bank(target) if target.exists() else []
    merged, merge_stats, conflict_report = merge_rows(existing, pairs, genders)
    report.extend(conflict_report)

    if not args.dry_run:
        write_bank(target, merged)
        keys = write_keys(target, pairs, args.keys_out)
        if args.report:
            lines = ["reason\tfile\ten\tuk"]
            lines.extend("\t".join([reason, _flat(label), _flat(en), _flat(uk)])
                         for reason, label, en, uk in report)
            write_atomic(Path(args.report), "\n".join(lines) + "\n")
    else:
        keys = sorted({bank_key(en) for _label, en, _uk, _speaker in pairs})

    print("bank-ui: додано %d, вже було %d (без змін %d), пропущено: "
          "власні назви %d, без кирилиці %d, same_text %d, конфліктів %d"
          % (merge_stats["added"],
             merge_stats["kept"] + merge_stats["unchanged"],
             merge_stats["unchanged"], stats["proper_names"],
             stats["no_cyrillic"], stats["same_text"],
             merge_stats["conflicts"]))
    if stats["empty"]:
        print("bank-ui: пропущено порожніх: %d" % stats["empty"])
    print("bank-ui: ключів офіційних рядків: %d%s"
          % (len(keys), "" if args.dry_run else " (файл ключів оновлено)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())