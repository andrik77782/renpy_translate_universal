#!/usr/bin/env python3
"""Apply model review verdicts for bank rows to the translation and the bank.

Input is a JSONL of verdicts ({"id", "en", "uk", "gender", "type"}) exported by
the bank proofreading batches (type: "помилка"/"пропозиція"; other values are
skipped). For every verdict the tool finds ALL tl rows whose source shares the
same bank_key(en), checks the proposed uk with validator.line_hard_errors for
each found row (a single failure rejects the whole verdict — e.g. a model-added
closing tag that the source does not have), and writes one TSV row per found
tl row (all duplicates) for import-review/apply.

Outputs:
  --tsv    TSV (file/key/en/uk) for pipeline import-review; file is relative
           to workspace/game/tl/<lang>;
  --report TSV report (id/en/type/status/reason/rows);
  --apply  runs import-review + apply on the written TSV (package functions,
           no subprocess);
  --update-bank runs bank --update (sync_bank) so the bank picks the new uk;
  --dry-run prints the summary only, writes nothing.

Repeated runs after applying are idempotent: verdicts whose uk already equals
the current tl value are reported as "skipped (unchanged)".
"""
import argparse
import csv
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from renpy_tl.bank import bank_key, bank_path, cmd_bank
from renpy_tl.cli import find_profile_config
from renpy_tl.common import die, get_tl_language, load_config, read_text, write_atomic
from renpy_tl.llm import cmd_apply, cmd_import_review, tl_files
from renpy_tl.parser import parse
from renpy_tl.validator import line_hard_errors

VERDICT_TYPES = ("помилка", "пропозиція")
TSV_FIELDS = ["file", "key", "en", "uk"]
REPORT_FIELDS = ["id", "en", "type", "status", "reason", "rows"]


def flat(text):
    """Make a string safe for a TSV cell (tabs and real newlines escaped)."""
    return (text or "").replace("\t", " ").replace("\r\n", "\\n") \
        .replace("\n", "\\n").replace("\r", "\\n")


def load_verdicts(path):
    """Read a JSONL of verdict rows; broken lines are skipped, dicts kept."""
    path = Path(path)
    if not path.is_file():
        die("bank-review: немає файлу вердиктів %s" % path)
    verdicts = []
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            data = json.loads(raw_line)
        except ValueError:
            continue
        if isinstance(data, dict):
            verdicts.append(data)
    return verdicts


def build_tl_index(cfg):
    """Return {bank_key(source): [(rel, Item)]} over all tl rows."""
    lang = get_tl_language(cfg)
    index = {}
    for path, rel in tl_files(cfg):
        for item in parse(read_text(path), lang)[1]:
            index.setdefault(bank_key(item.source), []).append((rel, item))
    return index


def apply_verdicts(cfg, verdicts, index):
    """Process every verdict; return (tsv_rows, report_rows, summary).

    summary = {accepted, rows, skipped, rejected}. Each verdict becomes one
    report row; accepted verdicts add one TSV row per found tl row (all
    duplicates), in file/appearance order.
    """
    tsv_rows, report_rows = [], []
    accepted = skipped = rejected = rows_total = 0
    for verdict in verdicts:
        rid = str(verdict.get("id", "?"))
        en = verdict.get("en")
        uk = verdict.get("uk")
        vtype = verdict.get("type")
        if not isinstance(vtype, str) or vtype not in VERDICT_TYPES:
            skipped += 1
            report_rows.append({"id": rid, "en": flat(en or ""),
                                "type": str(vtype or ""), "status": "skipped",
                                "reason": "type:%s" % (vtype or ""), "rows": 0})
            continue
        if not isinstance(en, str) or not en.strip():
            rejected += 1
            report_rows.append({"id": rid, "en": flat(en or ""),
                                "type": vtype, "status": "rejected",
                                "reason": "no_en", "rows": 0})
            continue
        if not isinstance(uk, str) or not uk.strip():
            rejected += 1
            report_rows.append({"id": rid, "en": flat(en), "type": vtype,
                                "status": "rejected", "reason": "no_uk",
                                "rows": 0})
            continue
        found = index.get(bank_key(en), [])
        if not found:
            rejected += 1
            report_rows.append({"id": rid, "en": flat(en), "type": vtype,
                                "status": "rejected",
                                "reason": "no_tl_line", "rows": 0})
            continue
        if all(item.current == uk for _rel, item in found):
            skipped += 1
            report_rows.append({"id": rid, "en": flat(en), "type": vtype,
                                "status": "skipped", "reason": "unchanged",
                                "rows": len(found)})
            continue
        errors = []
        for _rel, item in found:
            errors.extend(line_hard_errors(item.source, uk, cfg,
                                           item.speaker))
        if errors:
            rejected += 1
            report_rows.append({"id": rid, "en": flat(en), "type": vtype,
                                "status": "rejected",
                                "reason": "hard_errors: %s" % "; ".join(errors),
                                "rows": 0})
            continue
        accepted += 1
        rows_total += len(found)
        report_rows.append({"id": rid, "en": flat(en), "type": vtype,
                            "status": "accepted", "reason": "",
                            "rows": len(found)})
        for rel, item in found:
            tsv_rows.append({"file": rel, "key": item.key,
                             "en": flat(item.source), "uk": flat(uk)})
    return tsv_rows, report_rows, {
        "accepted": accepted, "rows": rows_total,
        "skipped": skipped, "rejected": rejected,
    }


def write_tsv(path, fields, rows):
    """Write a TSV atomically (UTF-8 without BOM, LF) with a header row."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, delimiter="\t",
                            lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    write_atomic(Path(path), buf.getvalue())


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="bank_review_apply.py",
        description=("Застосування вердиктів вичитки банку (JSONL) до перекладу: "
                     "TSV для import-review + звіт; опційно --apply/--update-bank."))
    parser.add_argument("--review", required=True,
                        help="JSONL вердиктів: {id, en, uk, gender, type}")
    parser.add_argument("--profile", help="ім'я профілю (profiles/<name>)")
    parser.add_argument("--config", help="файл конфігурації JSON")
    parser.add_argument("--tsv", help="TSV для import-review "
                                      "(типово logs/review_fix_<stem>.tsv)")
    parser.add_argument("--report", help="TSV-звіт (типово "
                                         "<build_dir>/bank_review_apply_report.tsv)")
    parser.add_argument("--apply", action="store_true",
                        help="після запису TSV виконати import-review і apply")
    parser.add_argument("--update-bank", action="store_true",
                        help="після застосування виконати bank --update")
    parser.add_argument("--dry-run", action="store_true",
                        help="лише звіт у stdout, жодних файлів/записів")
    args = parser.parse_args(argv)

    if bool(args.profile) == bool(args.config):
        die("bank-review: потрібен рівно один із --profile/--config")
    config_path = (find_profile_config(args.profile) if args.profile
                   else Path(args.config))
    cfg = load_config(config_path)

    review_path = Path(args.review)
    tsv_path = Path(args.tsv) if args.tsv else \
        Path("logs") / ("review_fix_%s.tsv" % review_path.stem)
    build_dir = Path(cfg.get("build_dir") or "build")
    report_path = Path(args.report) if args.report else \
        build_dir / "bank_review_apply_report.tsv"

    verdicts = load_verdicts(review_path)
    index = build_tl_index(cfg)
    tsv_rows, report_rows, summary = apply_verdicts(cfg, verdicts, index)

    for row in report_rows:
        if row["status"] == "accepted":
            print("%s accepted: %d рядків" % (row["id"], int(row["rows"])))
        else:
            print("%s %s: %s" % (row["id"], row["status"], row["reason"]))
    print("bank-review: accepted %d (рядків %d), skipped %d, rejected %d%s"
          % (summary["accepted"], summary["rows"], summary["skipped"],
             summary["rejected"],
             "" if args.dry_run else " -> %s" % tsv_path))

    if args.dry_run:
        return 0
    if not summary["rows"]:
        print("нічого застосовувати")
        return 0
    write_tsv(tsv_path, TSV_FIELDS, tsv_rows)
    write_tsv(report_path, REPORT_FIELDS, report_rows)
    print("bank-review: TSV %s (%d рядків), звіт %s"
          % (tsv_path, len(tsv_rows), report_path))

    if args.apply:
        cmd_import_review(cfg, SimpleNamespace(file=str(tsv_path), only=None))
        cmd_apply(cfg, SimpleNamespace(file=None, only=None))
    if args.update_bank:
        if bank_path(cfg) is None:
            die("bank-review: --update-bank вимагає translation_bank у конфігу")
        cmd_bank(cfg, SimpleNamespace(out=None, update=True, prune=False,
                                      report=None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
