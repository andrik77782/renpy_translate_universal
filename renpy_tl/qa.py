"""Unified QA command: scan -> technical -> judge -> repair, one report."""
import csv
import io
import json
from collections import Counter
from pathlib import Path

from .common import ROOT, write_atomic


# Categories from the lightweight scanner and the technical checker describe
# some of the same problems.  They share one canonical group so the unified
# report can merge them instead of showing the same defect twice.
CATEGORY_GROUPS = {
    "empty_branch": "tag_syntax",
    "QA-02": "tag_syntax",
    "quote_unbalanced": "quote_syntax",
    "truncation_short": "length",
    "truncation_sentence": "length",
    "QA-04": "length",
    "russianism_letter": "russianism",
    "russianism_word": "russianism",
}

SEVERITY_RANK = {
    "error": 5, "hard": 4, "warning": 3, "candidate": 2, "info": 1,
}


def _ensure_dir(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)


def _path_bundle(cfg):
    build = Path(cfg.get("build_dir", "build"))
    if cfg.get("cache"):
        cache = Path(cfg["cache"]).parent
    else:
        cache = ROOT / "cache"
    return {
        "scan_out": build / "qa_findings.jsonl",
        "scan_summary": build / "qa_summary.json",
        "technical_out": build / "qa" / "technical_report.json",
        "judgements": cache / "qa_judgements.jsonl",
        "judge_out": build / "qa_judge.tsv",
        "judge_errors": build / "qa_judge_errors.jsonl",
        "repair_out": build / "qa_repairs.tsv",
        "repair_keys": build / "qa_repair_keys.txt",
        "report": build / "qa_report.json",
    }


def _stage_error(exc):
    if isinstance(exc, SystemExit):
        return "SystemExit: %s" % (exc.code,)
    return "%s: %s" % (type(exc).__name__, exc)


def _scan_finding(finding):
    item = dict(finding)
    item["source"] = "qa_scan"
    item.setdefault("category", "scan")
    item.setdefault("severity", "candidate")
    item.setdefault("detail", "")
    return item


def _technical_finding(issue):
    item = dict(issue)
    # Capture the source/translation text before "source" becomes the stage name.
    en = item.get("en") or item.get("source", "")
    uk = item.get("uk") or item.get("translation", "")
    item["source"] = "qa_technical"
    item["category"] = item.get("code") or "QA"
    item["severity"] = str(item.get("severity", "warning")).lower()
    item["detail"] = item.get("message", "")
    item["en"] = en
    item["uk"] = uk
    return item


def _judge_findings(stats):
    findings = []
    for row, record in stats.get("entries", []):
        verdict = record.get("verdict")
        if verdict == "ok":
            continue
        categories = record.get("categories") or []
        findings.append({
            "key": row.get("key", ""),
            "file": row.get("file", ""),
            "line": row.get("line", 0),
            "speaker": row.get("speaker", ""),
            "origin": row.get("origin", ""),
            "en": row.get("en", ""),
            "uk": row.get("uk", ""),
            "category": "judge",
            "severity": "error" if verdict == "major" else "warning",
            "detail": record.get("comment", ""),
            "verdict": verdict,
            "categories": list(categories),
            "suggested_uk": record.get("suggested_uk", ""),
            "model": record.get("model", ""),
            "source": "qa_judge",
        })
    return findings


def _merge_duplicates(findings):
    """Merge findings describing the same row/category from different stages."""
    merged = []
    index = {}
    duplicates = 0
    for finding in findings:
        file_name = finding.get("file", "")
        line = finding.get("line", 0)
        key = finding.get("key", "")
        uk = finding.get("uk", "")
        category = finding.get("category", "")
        group = CATEGORY_GROUPS.get(category, category)
        identity = (file_name, line, key, uk, group)
        if identity not in index:
            item = dict(finding)
            item["sources"] = [finding.get("source", "")]
            item["categories"] = [category] if category else []
            item["details"] = [finding.get("detail", "")] if finding.get("detail") else []
            index[identity] = len(merged)
            merged.append(item)
            continue
        duplicates += 1
        target = merged[index[identity]]
        source = finding.get("source", "")
        if source and source not in target["sources"]:
            target["sources"].append(source)
        if category and category not in target["categories"]:
            target["categories"].append(category)
        detail = finding.get("detail", "")
        if detail and detail not in target["details"]:
            target["details"].append(detail)
        old_rank = SEVERITY_RANK.get(str(target.get("severity", "")).lower(), 0)
        new_rank = SEVERITY_RANK.get(str(finding.get("severity", "")).lower(), 0)
        if new_rank > old_rank:
            target["severity"] = finding.get("severity", target.get("severity", ""))
        if not target.get("en") and finding.get("en"):
            target["en"] = finding["en"]
        if not target.get("speaker") and finding.get("speaker"):
            target["speaker"] = finding["speaker"]
    for item in merged:
        if len(item["details"]) > 1:
            item["detail"] = " | ".join(item["details"])
    return merged, duplicates


def _sort_key(finding):
    return (finding.get("file", ""), finding.get("line", 0),
            finding.get("key", ""), finding.get("category", ""),
            finding.get("uk", ""), finding.get("detail", ""))


def _repair_rows(stats):
    rows = []
    for entry in stats.get("entries", []):
        row = entry.get("row", {})
        rows.append({
            "key": row.get("key", ""),
            "file": row.get("file", ""),
            "line": row.get("line", 0),
            "speaker": row.get("speaker", ""),
            "en": row.get("en", ""),
            "uk": row.get("uk", ""),
            "candidate": entry.get("candidate", ""),
            "status": entry.get("status", ""),
            "reason": entry.get("reason", ""),
            "model": (entry.get("record") or {}).get("model", ""),
        })
    return rows


def run_qa(cfg, only=None, out=None, apply=False, generate=False,
           backend="gemini", models=None, cached_models=None, limit=None,
           verdicts="major", dry_run=False, repair_limit=None,
           selective=False, control_sample=20, seed=None):
    """Run the four QA stages in order and write one combined JSON report."""
    from qa import qa_judge, qa_repair, qa_scan, qa_technical

    paths = _path_bundle(cfg)
    report_path = Path(out) if out else paths["report"]
    outputs = {}
    stages = []
    findings = []
    repairs = []

    def record_stage(name, ok, summary=None, error=None):
        stages.append({"name": name, "ok": ok, "summary": summary or {},
                       "error": error})

    # 1. deterministic row scanner
    scan_summary = {}
    try:
        _rows, scan_findings, scan_summary = qa_scan.scan(cfg, only)
        if not dry_run:
            qa_scan.write_reports(paths["scan_out"], paths["scan_summary"],
                                  scan_findings, scan_summary)
            outputs["scan"] = str(paths["scan_out"])
            outputs["scan_summary"] = str(paths["scan_summary"])
        findings.extend(_scan_finding(item) for item in scan_findings)
        record_stage("qa_scan", True, scan_summary)
    except (Exception, SystemExit) as exc:
        record_stage("qa_scan", False, scan_summary, _stage_error(exc))

    # 2. deterministic syntax/tag/glossary technical checks
    technical_summary = {}
    try:
        _rows, issues, technical_summary = qa_technical.scan(cfg, only)
        if not dry_run:
            qa_technical.write_report(paths["technical_out"], issues, technical_summary)
            outputs["technical"] = str(paths["technical_out"])
        findings.extend(_technical_finding(item) for item in issues)
        record_stage("qa_technical", True, technical_summary)
    except (Exception, SystemExit) as exc:
        record_stage("qa_technical", False, technical_summary, _stage_error(exc))

    # 3. LLM judge (reads/writes its own cache)
    judge_summary = {}
    try:
        select_keys = None
        if selective:
            select_keys = {str(item["key"]) for item in findings
                           if isinstance(item.get("key"), str) and item["key"]}
        if seed is None:
            seed = qa_judge.DEFAULT_SELECT_SEED
        judge_stats = qa_judge.run(
            cfg, backend=backend, only=only, limit=limit,
            cache_path=paths["judgements"], out_path=paths["judge_out"],
            errors_path=paths["judge_errors"], models=models,
            cached_models=cached_models, dry_run=dry_run,
            select_keys=select_keys, control_sample=control_sample, seed=seed)
        judge_summary = {
            "backend": judge_stats.get("backend"),
            "model": judge_stats.get("model"),
            "selected": judge_stats.get("selected", 0),
            "cached": judge_stats.get("cached", 0),
            "judged": judge_stats.get("judged", 0),
            "errors": judge_stats.get("errors", 0),
            "skipped": judge_stats.get("skipped", 0),
            "aborted": bool(judge_stats.get("aborted")),
        }
        if judge_stats.get("selective"):
            judge_summary["selective"] = judge_stats["selective"]
        if not dry_run:
            outputs["judge"] = str(paths["judge_out"])
        findings.extend(_judge_findings(judge_stats))
        judge_error = None
        todo = judge_stats.get("todo", 0)
        if judge_summary["aborted"]:
            judge_error = "перервано: %s" % (
                judge_stats.get("abort_reason") or "помилка судді")
        elif todo > 0 and judge_summary["judged"] == 0 and judge_summary["errors"] > 0:
            judge_error = "усі рядки судді з помилкою (%d)" % judge_summary["errors"]
        record_stage("qa_judge", judge_error is None, judge_summary, judge_error)
    except (Exception, SystemExit) as exc:
        record_stage("qa_judge", False, judge_summary, _stage_error(exc))

    # 4. validate/apply judge suggestions
    repair_summary = {}
    try:
        repair_stats = qa_repair.run(
            cfg, judgements_path=paths["judgements"],
            out_path=paths["repair_out"], keys_out=paths["repair_keys"],
            verdicts=verdicts, only=only,
            limit=repair_limit if repair_limit is not None else limit,
            apply=apply, dry_run=dry_run, generate=generate)
        repair_summary = {
            "total": repair_stats.get("total", 0),
            "accepted": repair_stats.get("accepted", 0),
            "rejected": repair_stats.get("rejected", 0),
            "applied": repair_stats.get("applied", False),
        }
        if not dry_run:
            outputs["repair"] = str(paths["repair_out"])
        repairs = _repair_rows(repair_stats)
        record_stage("qa_repair", True, repair_summary)
    except (Exception, SystemExit) as exc:
        record_stage("qa_repair", False, repair_summary, _stage_error(exc))

    merged, duplicates = _merge_duplicates(findings)
    merged.sort(key=_sort_key)
    by_severity = Counter(str(item.get("severity", "")) for item in merged)
    by_source = Counter(source for item in merged for source in item["sources"])
    by_category = Counter(category for item in merged
                          for category in item.get("categories", []))
    report = {
        "schema_version": 1,
        "mode": "qa",
        "summary": {
            "findings_total": len(merged),
            "duplicates_merged": duplicates,
            "repairs_total": len(repairs),
            "by_severity": dict(sorted(by_severity.items())),
            "by_source": dict(sorted(by_source.items())),
            "by_category": dict(sorted(by_category.items())),
            "stages": {stage["name"]: {"ok": stage["ok"], "error": stage["error"]}
                       for stage in stages},
        },
        "stages": stages,
        "findings": merged,
        "repairs": repairs,
        "outputs": {**outputs, "report": str(report_path)},
    }
    if not dry_run:
        _ensure_dir(report_path)
        write_atomic(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print("qa: етапи: " + ", ".join(
        "%s=%s" % (stage["name"], "ok" if stage["ok"] else "error") for stage in stages))
    print("qa: знахідок %d (об'єднано дублікатів %d), виправлень %d"
          % (len(merged), duplicates, len(repairs)))
    if not dry_run:
        print("qa: звіт %s" % report_path)
    return report


def cmd_qa(cfg, args):
    only = getattr(args, "only", None) or None
    report = run_qa(
        cfg,
        only=only,
        out=getattr(args, "out", None),
        apply=bool(getattr(args, "apply", False)),
        generate=bool(getattr(args, "generate", False)),
        backend=getattr(args, "backend", None) or "gemini",
        models=getattr(args, "models", None),
        cached_models=getattr(args, "cached_models", None),
        limit=getattr(args, "limit", None),
        verdicts=getattr(args, "verdicts", None) or "major",
        dry_run=bool(getattr(args, "dry_run", False)),
        selective=bool(getattr(args, "selective", False)),
        control_sample=(getattr(args, "control_sample", None)
                        if getattr(args, "control_sample", None) is not None else 20),
        seed=getattr(args, "seed", None),
    )
    if any(not stage.get("ok") for stage in report.get("stages", [])):
        raise SystemExit(1)
    return report
