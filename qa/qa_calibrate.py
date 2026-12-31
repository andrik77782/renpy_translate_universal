"""GPU-free calibration of the LLM judge against a golden labeled sample.

Mode 1 (--make-sample N / --strata major=100,minor=100,ok=100): build a
deterministic sample of translated rows as a TSV for human labeling
(optionally pre-filled from a judge JSONL cache). Stratified sampling picks
fixed quotas per judge verdict (rows without a current judge verdict go to
the "unjudged" stratum) and stores per-row inverse-probability `weight` so
the metrics stay unbiased for the population.
Mode 2 (--gold FILE): compare the human_verdict vs judge_verdict columns and
report the confusion matrix, per-class/macro F1, and major-vs-rest metrics,
plus weighted metrics and per-stratum breakdown when the TSV has them.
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
UNJUDGED = "unjudged"
STRATA_ORDER = VERDICTS + (UNJUDGED,)
TSV_COLUMNS = (
    "key", "file", "line", "speaker", "en", "uk",
    "judge_model", "judge_verdict", "judge_categories", "judge_comment",
    "human_verdict", "human_categories", "human_note",
    "stratum", "weight",
)
REQUIRED_GOLD_COLUMNS = ("human_verdict", "judge_verdict")


def _build_dir(cfg):
    build = cfg.get("build_dir")
    if build:
        return Path(build)
    if cfg.get("cache"):
        return Path(cfg["cache"]).parent / "build"
    return Path("build")


def judge_prompt_sha(cfg):
    """Current judge prompt identity (same prompt_sha as qa_judge cache records)."""
    try:
        from qa import qa_judge
        return qa_judge.judge_prompt_fingerprint(cfg)
    except Exception:
        return ""


def load_judgement_records(path, prompt_sha=None, allow_stale=False):
    """Latest JSONL record per key.

    Records whose `prompt_sha` differs from the current judge prompt are
    ignored by default (same staleness rule as qa_judge's own cache); pass
    allow_stale=True to use them anyway.
    """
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
        if not allow_stale and prompt_sha and row.get("prompt_sha") != prompt_sha:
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


def parse_strata(spec):
    """Parse 'major=100,minor=100,ok=100[,unjudged=50]' into {name: quota}."""
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError(
            "--strata: порожньо (приклад: major=100,minor=100,ok=100)")
    quotas = {}
    for chunk in spec.split(","):
        piece = chunk.strip()
        if not piece:
            continue
        if "=" not in piece:
            raise ValueError("--strata: очікується name=N, отримано %r" % piece)
        name, _, raw_value = piece.partition("=")
        name = name.strip().lower()
        if name not in STRATA_ORDER:
            raise ValueError("--strata: невідома страта %r (дозволено: %s)"
                             % (name, ", ".join(STRATA_ORDER)))
        if name in quotas:
            raise ValueError("--strata: страта %r вказана двічі" % name)
        raw_value = raw_value.strip()
        if not raw_value.isdigit():
            raise ValueError("--strata: квота для %r має бути цілим >= 0, отримано %r"
                             % (name, raw_value))
        quotas[name] = int(raw_value)
    if not quotas:
        raise ValueError("--strata: немає жодної страти")
    if not any(quotas.values()):
        raise ValueError("--strata: усі квоти нульові")
    return quotas


def _bucketed_rows(cfg, judgements_path, prompt_sha, allow_stale):
    """Group translated rows by judge verdict from valid (current) records.

    Uses the same validity rules as the TSV prefill (prompt_sha match and
    uk/uk_sha1 match), so a row's stratum always agrees with its
    judge_verdict column; anything else goes to the "unjudged" stratum.
    """
    from qa import qa_judge
    rows = qa_judge.collect_rows(cfg)
    records = (load_judgement_records(judgements_path, prompt_sha=prompt_sha,
                                      allow_stale=allow_stale)
               if judgements_path else {})
    buckets = {name: [] for name in STRATA_ORDER}
    for row in rows:
        verdict = _normalize(
            judge_fields(row, records.get(row["key"]))["judge_verdict"])
        name = verdict if verdict in VERDICTS else UNJUDGED
        buckets[name].append(row)
    return buckets, len(rows)


def _sort_rows(rows):
    rows.sort(key=lambda row: (row["file"], row["line"], row["key"]))
    return rows


def sample_rows(cfg, count, seed=DEFAULT_SEED, strata=None,
                judgements_path=None, prompt_sha=None, allow_stale=False):
    """Deterministic sample of filled rows (same filtering as qa_judge.collect_rows).

    strata=None: uniform random sample of count rows (legacy behaviour).
    strata={name: quota}: stratified by judge verdict (see _stratum_of);
    quotas larger than the stratum take the whole stratum.
    """
    if count is not None and count < 1 and not strata:
        raise ValueError("--make-sample має бути не меншим за 1")
    if strata is None:
        from qa import qa_judge
        rows = qa_judge.collect_rows(cfg)
        chosen = random.Random(seed).sample(rows, min(count, len(rows)))
        return _sort_rows(chosen)
    buckets, _total = _bucketed_rows(cfg, judgements_path, prompt_sha, allow_stale)
    return _pick_stratified(buckets, strata, seed)[0]


def _pick_stratified(buckets, strata, seed):
    chosen = []
    attrs = []
    info = {}
    for name in STRATA_ORDER:
        quota = strata.get(name)
        if not quota:
            continue
        pool = buckets[name]
        take = min(quota, len(pool))
        weight = (float(len(pool)) / take) if take else 0.0
        rng = random.Random("%d:%s" % (seed, name))
        picked = rng.sample(pool, take) if take else []
        info[name] = {"population": len(pool), "sampled": take, "weight": weight}
        for row in picked:
            chosen.append(row)
            attrs.append({"stratum": name, "weight": weight})
    order = sorted(range(len(chosen)),
                   key=lambda i: (chosen[i]["file"], chosen[i]["line"], chosen[i]["key"]))
    return [chosen[i] for i in order], [attrs[i] for i in order], info


def write_sample(path, rows, judgements_path=None, prompt_sha=None,
                 allow_stale=False, attrs=None):
    """Write the sample TSV atomically (UTF-8, no BOM), pre-filled from judgements."""
    records = (load_judgement_records(judgements_path, prompt_sha=prompt_sha,
                                      allow_stale=allow_stale)
               if judgements_path else {})
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(TSV_COLUMNS), delimiter="\t",
                            lineterminator="\n")
    writer.writeheader()
    for index, row in enumerate(rows):
        entry = {
            "key": row["key"], "file": row["file"], "line": row["line"],
            "speaker": row["speaker"], "en": row["en"], "uk": row["uk"],
            "human_verdict": "", "human_categories": "", "human_note": "",
            "stratum": "", "weight": "",
        }
        attr = attrs[index] if attrs else None
        if attr:
            entry["stratum"] = attr["stratum"]
            entry["weight"] = "%.6f" % attr["weight"]
        entry.update(judge_fields(row, records.get(row["key"])))
        writer.writerow(entry)
    P.write_atomic(Path(path), output.getvalue())


def make_sample(cfg, count, seed=DEFAULT_SEED, out_path=None,
                judgements_path=None, force=False, strata=None,
                prompt_sha=None, allow_stale=False):
    """Create the gold sample TSV; keep an existing file unless --force."""
    target = Path(out_path) if out_path else _build_dir(cfg) / SAMPLE_NAME
    if target.exists() and not force:
        print("qa-calibrate: файл уже існує (%s) — не перезаписано; "
              "--force перезапише (разом з ручними оцінками)" % target)
        return target, False
    if prompt_sha is None:
        prompt_sha = judge_prompt_sha(cfg)
    attrs = None
    if strata:
        buckets, _total = _bucketed_rows(cfg, judgements_path, prompt_sha,
                                         allow_stale)
        rows, attrs, info = _pick_stratified(buckets, strata, seed)
        for name in STRATA_ORDER:
            item = info.get(name)
            if item is None:
                continue
            print("qa-calibrate: страта %s: вибрано %d з %d (вага %.4f)"
                  % (name, item["sampled"], item["population"], item["weight"]))
    else:
        rows = sample_rows(cfg, count, seed)
    write_sample(target, rows, judgements_path, prompt_sha=prompt_sha,
                 allow_stale=allow_stale, attrs=attrs)
    print("qa-calibrate: вибірка %d рядків -> %s" % (len(rows), target))
    return target, True


def _normalize(value):
    return str(value or "").strip().lower()


def _parse_weight(row):
    raw = row.get("weight")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value <= 0:
        return None
    return value


def _metric_block(confusion):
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
    per_class["macro_f1"] = sum(per_class[v]["f1"] for v in VERDICTS) / len(VERDICTS)
    tp = confusion["major"]["major"]
    fp = sum(confusion[other]["major"] for other in VERDICTS if other != "major")
    fn = sum(confusion["major"][other] for other in VERDICTS if other != "major")
    total = sum(sum(confusion[h].values()) for h in VERDICTS)
    tn = total - tp - fp - fn
    b_precision = tp / (tp + fp) if tp + fp else 0.0
    b_recall = tp / (tp + fn) if tp + fn else 0.0
    b_f1 = (2 * b_precision * b_recall / (b_precision + b_recall)
            if b_precision + b_recall else 0.0)
    major_binary = {
        "precision": b_precision, "recall": b_recall, "f1": b_f1,
        "true_positives": tp, "false_positives": fp,
        "false_negatives": fn, "true_negatives": tn,
        "compared": total,
    }
    return per_class, major_binary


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
    weighted_confusion = {human: {judge: 0.0 for judge in VERDICTS}
                          for human in VERDICTS}
    weight_applied = False
    weighted_agree = 0.0
    strata = {}
    for row in rows:
        stratum_name = _normalize(row.get("stratum"))
        bucket = None
        if stratum_name in STRATA_ORDER:
            bucket = strata.setdefault(stratum_name, {
                "sampled": 0, "labeled": 0, "judge_missing": 0,
                "human": {verdict: 0 for verdict in VERDICTS}, "weight": None})
            bucket["sampled"] += 1
        weight = _parse_weight(row)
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
            if bucket is not None:
                bucket["judge_missing"] += 1
            continue
        compared += 1
        confusion[human][judge] += 1
        if weight is not None:
            weight_applied = True
            w = weight
        else:
            w = 1.0
        weighted_confusion[human][judge] += w
        if bucket is not None:
            bucket["labeled"] += 1
            bucket["human"][human] += 1
            if bucket["weight"] is None and weight is not None:
                bucket["weight"] = weight
        if human == judge:
            agree += 1
            weighted_agree += w
    labeled = compared + judge_missing
    if not labeled:
        raise ValueError("немає розмічених рядків (human_verdict)")
    per_class, major_binary = _metric_block(confusion)
    w_per_class, w_major_binary = _metric_block(weighted_confusion)
    w_compared = sum(sum(weighted_confusion[h].values()) for h in VERDICTS)
    strata_report = {}
    for name in STRATA_ORDER:
        bucket = strata.get(name)
        if bucket is None:
            continue
        human = bucket["human"]
        strata_report[name] = {
            "sampled": bucket["sampled"],
            "labeled": bucket["labeled"],
            "judge_missing": bucket["judge_missing"],
            "human": human,
            "major_share": (float(human["major"]) / bucket["labeled"]
                            if bucket["labeled"] else 0.0),
            "weight": bucket["weight"],
        }
    return {
        "total": total,
        "labeled": labeled,
        "unlabeled": unlabeled,
        "invalid": invalid,
        "judge_missing": judge_missing,
        "confusion": confusion,
        "per_class": per_class,
        "major_binary": major_binary,
        "agreement": {
            "pairs_equal": agree, "compared": compared,
            "percent": 100.0 * agree / compared if compared else 0.0,
        },
        "weighted": {
            "applied": weight_applied,
            "confusion": weighted_confusion,
            "per_class": w_per_class,
            "major_binary": w_major_binary,
            "agreement": {
                "pairs_equal": weighted_agree, "compared": w_compared,
                "percent": (100.0 * weighted_agree / w_compared
                            if w_compared else 0.0),
            },
        },
        "strata": strata_report,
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
    weighted = stats.get("weighted") or {}
    if weighted.get("applied"):
        lines.append("Зважено (стратифікована вибірка): Macro F1=%.3f; "
                     "major P=%.3f R=%.3f F1=%.3f; збіг %.1f%% (вага рядків = "
                     "частка страти в популяції / вибірка)"
                     % (weighted["per_class"]["macro_f1"],
                        weighted["major_binary"]["precision"],
                        weighted["major_binary"]["recall"],
                        weighted["major_binary"]["f1"],
                        weighted["agreement"]["percent"]))
    strata = stats.get("strata") or {}
    if strata:
        lines.append("По стратах судді (частина human==major):")
        for name, item in strata.items():
            weight_text = ("%.3f" % item["weight"]
                           if item.get("weight") is not None else "-")
            lines.append("  %-8s вибірка=%-4d розмічено=%-4d human=%s "
                         "major_share=%.3f weight=%s"
                         % (name, item["sampled"], item["labeled"],
                            "/".join(str(item["human"][v]) for v in VERDICTS),
                            item["major_share"], weight_text))
    return "\n".join(lines)


def cmd_qa_calibrate(cfg, args):
    """CLI entry point registered in renpy_tl.cli COMMANDS (cfg, args)."""
    make = getattr(args, "make_sample", None)
    gold = getattr(args, "gold", None)
    strata_spec = getattr(args, "strata", None)
    allow_stale = bool(getattr(args, "allow_stale", False))
    seed = getattr(args, "seed", None)
    seed = DEFAULT_SEED if seed is None else seed
    if make is None and not strata_spec and not gold:
        die = P.die
        die("qa-calibrate: вкажіть --make-sample N, --strata ... або --gold FILE")
    try:
        if strata_spec or make is not None:
            strata = parse_strata(strata_spec) if strata_spec else None
            if strata is not None:
                if make is not None:
                    print("qa-calibrate: --make-sample %d ігноровано, бо задано "
                          "--strata" % make)
                make = sum(strata.values())
            target, _written = make_sample(
                cfg, make, seed=seed, out_path=getattr(args, "out", None),
                judgements_path=getattr(args, "judgements", None),
                force=bool(getattr(args, "force", False)), strata=strata,
                allow_stale=allow_stale)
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
    parser.add_argument("--strata",
                        help="стратифікована вибірка за вердиктом судді: "
                             "major=100,minor=100,ok=100[,unjudged=50] "
                             "(замінює --make-sample)")
    parser.add_argument("--allow-stale", action="store_true",
                        help="використати вердикти судді з іншим prompt_sha")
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
