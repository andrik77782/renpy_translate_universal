"""GPU-free calibration of the LLM judge against a golden labeled sample.

Mode 1 (--make-sample N): build a deterministic sample of translated rows as
a TSV for human labeling (optionally pre-filled from a judge JSONL cache).
Mode 2 (--gold FILE): compare the human_verdict vs judge_verdict columns and
report the confusion matrix, per-class/macro F1, and major-vs-rest metrics.
No LLM/GPU calls; the judge itself is never invoked here.
"""
import argparse
import csv
import hashlib
import io
import json
import random
import sys
from pathlib import Path

import pipeline as P

DEFAULT_SEED = 20261231
SAMPLE_NAME = "qa_gold_sample.tsv"
VERDICTS = ("ok", "minor", "major")
TSV_COLUMNS = (
    "key", "file", "line", "speaker", "en", "uk",
    "judge_model", "judge_verdict", "judge_categories", "judge_comment",
    "human_verdict", "human_categories", "human_note",
)
REQUIRED_GOLD_COLUMNS = ("human_verdict", "judge_verdict")


def _build_dir(cfg):
    build = cfg.get("build_dir")
    if build:
        return Path(build)
    if cfg.get("cache"):
        return Path(cfg["cache"]).parent / "build"
    return Path("build")


def sample_rows(cfg, count, seed=DEFAULT_SEED):
    """Deterministic sample of filled rows (same filtering as qa_judge.collect_rows)."""
    from qa import qa_judge
    if count < 1:
        raise ValueError("--make-sample має бути не меншим за 1")
    rows = qa_judge.collect_rows(cfg)
    chosen = random.Random(seed).sample(rows, min(count, len(rows)))
    chosen.sort(key=lambda row: (row["file"], row["line"], row["key"]))
    return chosen


def load_judgement_records(path):
    """Latest JSONL record per key; the file format is otherwise arbitrary."""
    path = Path(path)
    if not path.is_file():
        raise ValueError("немає файлу %s" % path)
    latest = {}
    for raw in path.read_bytes().splitlines():
        try:
            row = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        key, verdict = row.get("key"), row.get("verdict")
        if not isinstance(key, str) or not isinstance(verdict, str):
            continue
        latest[key] = row
    return latest


def _empty_judge_fields():
    return {"judge_model": "", "judge_verdict": "",
            "judge_categories": "", "judge_comment": ""}


def judge_fields(row, record):
    """Judge columns for a sample row; records with a mismatched uk are ignored."""
    if record is None:
        return _empty_judge_fields()
    uk = row["uk"]
    if "uk" in record and record["uk"] != uk:
        return _empty_judge_fields()
    if "uk_sha1" in record and record["uk_sha1"] != hashlib.sha1(
            uk.encode("utf-8")).hexdigest():
        return _empty_judge_fields()
    categories = record.get("categories")
    if isinstance(categories, list):
        categories = ",".join(str(item) for item in categories)
    elif not isinstance(categories, str):
        categories = ""
    model = record.get("model")
    comment = record.get("comment")
    return {
        "judge_model": model if isinstance(model, str) else "",
        "judge_verdict": record.get("verdict") or "",
        "judge_categories": categories,
        "judge_comment": comment if isinstance(comment, str) else "",
    }


def write_sample(path, rows, judgements_path=None):
    """Write the sample TSV atomically (UTF-8, no BOM), pre-filled from judgements."""
    records = load_judgement_records(judgements_path) if judgements_path else {}
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(TSV_COLUMNS), delimiter="\t",
                            lineterminator="\n")
    writer.writeheader()
    for row in rows:
        entry = {
            "key": row["key"], "file": row["file"], "line": row["line"],
            "speaker": row["speaker"], "en": row["en"], "uk": row["uk"],
            "human_verdict": "", "human_categories": "", "human_note": "",
        }
        entry.update(judge_fields(row, records.get(row["key"])))
        writer.writerow(entry)
    P.write_atomic(Path(path), output.getvalue())


def make_sample(cfg, count, seed=DEFAULT_SEED, out_path=None,
                judgements_path=None, force=False):
    """Create the gold sample TSV; keep an existing file unless --force."""
    target = Path(out_path) if out_path else _build_dir(cfg) / SAMPLE_NAME
    if target.exists() and not force:
        print("qa-calibrate: файл уже існує (%s) — не перезаписано; "
              "--force перезапише (разом з ручними оцінками)" % target)
        return target, False
    rows = sample_rows(cfg, count, seed)
    write_sample(target, rows, judgements_path)
    print("qa-calibrate: вибірка %d рядків -> %s" % (len(rows), target))
    return target, True


def _normalize(value):
    return str(value or "").strip().lower()


def evaluate_gold(path):
    """Compute calibration metrics from a human-labeled gold TSV."""
    path = Path(path)
    if not path.is_file():
        raise ValueError("немає файлу %s" % path)
    with open(path, encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        fields = reader.fieldnames or []
        missing = [name for name in REQUIRED_GOLD_COLUMNS if name not in fields]
        if missing:
            raise ValueError("у файлі немає колонок: %s" % ", ".join(missing))
        rows = list(reader)
    total = len(rows)
    unlabeled = invalid = judge_missing = compared = agree = 0
    confusion = {human: {judge: 0 for judge in VERDICTS} for human in VERDICTS}
    for row in rows:
        human = _normalize(row.get("human_verdict"))
        if not human:
            unlabeled += 1
            continue
        if human not in VERDICTS:
            invalid += 1
            continue
        judge = _normalize(row.get("judge_verdict"))
        if judge not in VERDICTS:
            judge_missing += 1
            continue
        compared += 1
        confusion[human][judge] += 1
        if human == judge:
            agree += 1
    labeled = compared + judge_missing
    if not labeled:
        raise ValueError("немає розмічених рядків (human_verdict)")
    per_class = {}
    for verdict in VERDICTS:
        tp = confusion[verdict][verdict]
        fp = sum(confusion[other][verdict] for other in VERDICTS if other != verdict)
        fn = sum(confusion[verdict][other] for other in VERDICTS if other != verdict)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = (2 * precision * recall / (precision + recall)
              if precision + recall else 0.0)
        per_class[verdict] = {
            "precision": precision, "recall": recall, "f1": f1,
            "support": sum(confusion[verdict].values()),
        }
    macro_f1 = sum(per_class[verdict]["f1"] for verdict in VERDICTS) / len(VERDICTS)
    per_class["macro_f1"] = macro_f1
    tp = confusion["major"]["major"]
    fp = sum(confusion[other]["major"] for other in VERDICTS if other != "major")
    fn = sum(confusion["major"][other] for other in VERDICTS if other != "major")
    tn = compared - tp - fp - fn
    b_precision = tp / (tp + fp) if tp + fp else 0.0
    b_recall = tp / (tp + fn) if tp + fn else 0.0
    b_f1 = (2 * b_precision * b_recall / (b_precision + b_recall)
            if b_precision + b_recall else 0.0)
    return {
        "total": total,
        "labeled": labeled,
        "unlabeled": unlabeled,
        "invalid": invalid,
        "judge_missing": judge_missing,
        "confusion": confusion,
        "per_class": per_class,
        "major_binary": {
            "precision": b_precision, "recall": b_recall, "f1": b_f1,
            "true_positives": tp, "false_positives": fp,
            "false_negatives": fn, "true_negatives": tn,
            "compared": compared,
        },
        "agreement": {
            "pairs_equal": agree, "compared": compared,
            "percent": 100.0 * agree / compared if compared else 0.0,
        },
    }


def format_report(stats):
    """Short human-readable Ukrainian calibration report."""
    lines = [
        "QA-калібрування: всього %d, розмічених %d (без мітки %d, невалідних %d)"
        % (stats["total"], stats["labeled"], stats["unlabeled"], stats["invalid"]),
        "Судді бракує (порожній/невалідний verdict): %d" % stats["judge_missing"],
    ]
    agreement = stats["agreement"]
    lines.append("Зіставлено пар: %d; збіг human==judge: %d (%.1f%%)"
                 % (agreement["compared"], agreement["pairs_equal"],
                    agreement["percent"]))
    lines.append("Матриця плутанини (human x judge):")
    lines.append("            " + "  ".join("%6s" % v for v in VERDICTS))
    for human in VERDICTS:
        lines.append("%-10s" % human + "  ".join(
            "%6d" % stats["confusion"][human][judge] for judge in VERDICTS))
    lines.append("Пер-клас:")
    for verdict in VERDICTS:
        item = stats["per_class"][verdict]
        lines.append("  %-6s P=%.3f R=%.3f F1=%.3f support=%d"
                     % (verdict, item["precision"], item["recall"],
                        item["f1"], item["support"]))
    lines.append("Macro F1: %.3f" % stats["per_class"]["macro_f1"])
    binary = stats["major_binary"]
    lines.append("Бінарно major vs не-major: P=%.3f R=%.3f F1=%.3f "
                 "(FP %d, FN %d; зіставлено %d)"
                 % (binary["precision"], binary["recall"], binary["f1"],
                    binary["false_positives"], binary["false_negatives"],
                    binary["compared"]))
    return "\n".join(lines)


def cmd_qa_calibrate(cfg, args):
    """CLI entry point registered in renpy_tl.cli COMMANDS (cfg, args)."""
    make = getattr(args, "make_sample", None)
    gold = getattr(args, "gold", None)
    seed = getattr(args, "seed", None)
    seed = DEFAULT_SEED if seed is None else seed
    if make is None and not gold:
        die = P.die
        die("qa-calibrate: вкажіть --make-sample N або --gold FILE")
    try:
        if make is not None:
            target, _written = make_sample(
                cfg, make, seed=seed, out_path=getattr(args, "out", None),
                judgements_path=getattr(args, "judgements", None),
                force=bool(getattr(args, "force", False)))
            return target
        stats = evaluate_gold(gold)
    except ValueError as exc:
        P.die(str(exc))
    print(format_report(stats))
    out_json = getattr(args, "out_json", None)
    if out_json:
        P.write_atomic(Path(out_json),
                       json.dumps(stats, ensure_ascii=False, indent=2) + "\n")
        print("qa-calibrate: JSON-звіт %s" % out_json)
    return stats


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", help="шлях до конфігурації")
    parser.add_argument("--profile", help="назва профілю")
    parser.add_argument("--make-sample", type=int, metavar="N",
                        help="зробити вибірку N рядків у TSV")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED,
                        help="seed детермінованої вибірки (типово %d)" % DEFAULT_SEED)
    parser.add_argument("--judgements", help="JSONL оцінок судді для передзаповнення")
    parser.add_argument("--out", help="TSV-файл вибірки (замінює build/%s)" % SAMPLE_NAME)
    parser.add_argument("--gold", help="оцінити калібрування за золотим TSV")
    parser.add_argument("--out-json", help="JSON-звіт калібрування")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    config_path = P.find_profile_config(args.profile) if args.profile else args.config
    cfg = P.load_config(config_path)
    return cmd_qa_calibrate(cfg, args)


if __name__ == "__main__":
    main()
