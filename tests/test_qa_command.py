"""Tests for the single unified qa command and report deduplication."""
import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P
from qa import qa_judge, qa_repair, qa_scan, qa_technical


class UnifiedQATests(unittest.TestCase):
    def test_stages_run_in_order_and_report_dedupes_overlapping_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {"workspace": root, "cache": root / "cache" / "translations.jsonl",
                   "build_dir": root / "build", "glossary": root / "glossary.json"}
            calls = []
            scan_finding = {
                "key": "k1", "file": "script.rpy", "line": 3, "speaker": "e",
                "origin": "cache", "en": "Yes", "uk": "Так",
                "category": "empty_branch", "severity": "hard", "detail": "else: порожня гілка",
            }
            technical_issue = {
                "code": "QA-02", "severity": "ERROR", "source": "{if=x}A{else}B{/if}",
                "translation": "Так", "message": "Текстові теги не збігаються",
                "key": "k1", "file": "script.rpy", "line": 3, "speaker": "e",
            }
            judged_row = {"key": "k2", "file": "script.rpy", "line": 9, "speaker": "e",
                          "origin": "cache", "en": "One.", "uk": "Один."}
            record = {"verdict": "major", "categories": ["gender"], "comment": "рід",
                      "suggested_uk": "Одна.", "model": "m"}

            def scan(cfg_, only):
                calls.append("scan")
                return [], [scan_finding], {"total_filled": 1, "findings_total": 1}

            def technical(cfg_, only):
                calls.append("technical")
                return [], [technical_issue], {"issues_total": 1, "errors": 1}

            def judge(*args, **kwargs):
                calls.append("judge")
                return {"backend": "local", "model": "m", "selected": 1, "cached": 0,
                        "judged": 1, "errors": 0, "entries": [(judged_row, record)]}

            def repair(*args, **kwargs):
                calls.append("repair")
                return {"total": 1, "accepted": 1, "rejected": 0, "applied": False,
                        "entries": [{"row": judged_row, "record": record,
                                     "candidate": "Одна.", "status": "accepted",
                                     "reason": ""}]}

            with mock.patch.object(qa_scan, "scan", side_effect=scan), \
                    mock.patch.object(qa_scan, "write_reports"), \
                    mock.patch.object(qa_technical, "scan", side_effect=technical), \
                    mock.patch.object(qa_technical, "write_report"), \
                    mock.patch.object(qa_judge, "run", side_effect=judge), \
                    mock.patch.object(qa_repair, "run", side_effect=repair), \
                    contextlib.redirect_stdout(io.StringIO()):
                report = P.run_qa(cfg, out=root / "build" / "qa_report.json")
            self.assertEqual(calls, ["scan", "technical", "judge", "repair"])
            file_report = json.loads(
                (root / "build" / "qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(file_report["schema_version"], 1)
            self.assertEqual(report["summary"]["duplicates_merged"], 1)
            self.assertEqual(report["summary"]["findings_total"], 2)
            merged = [f for f in report["findings"] if f["key"] == "k1"][0]
            self.assertEqual(sorted(merged["sources"]), ["qa_scan", "qa_technical"])
            self.assertIn("empty_branch", merged["categories"])
            self.assertIn("QA-02", merged["categories"])
            self.assertEqual(report["summary"]["repairs_total"], 1)
            self.assertEqual(report["repairs"][0]["status"], "accepted")
            self.assertTrue(all(stage["ok"] for stage in report["stages"]))

    def test_technical_finding_preserves_original_en_and_uk(self):
        finding = P._technical_finding({
            "code": "QA-02", "severity": "ERROR",
            "source": "{i}Hello{/i}", "translation": "Привіт",
            "message": "теги",
        })
        self.assertEqual(finding["source"], "qa_technical")
        self.assertEqual(finding["en"], "{i}Hello{/i}")
        self.assertEqual(finding["uk"], "Привіт")

    def test_dry_run_writes_no_files_and_judge_all_failed_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            (tl / "script.rpy").write_text(
                'translate ukrainian start:\n\n'
                '    # e "Hello there."\n'
                '    e "Привіт там."\n', encoding="utf-8")
            cfg = {"workspace": root, "cache": root / "cache" / "translations.jsonl",
                   "build_dir": root / "build", "glossary": root / "glossary.json"}
            failed_judge = {"backend": "local", "model": "m", "selected": 1,
                            "cached": 0, "todo": 1, "judged": 0, "errors": 1,
                            "aborted": True, "abort_reason": "offline", "entries": []}
            empty_repair = {"total": 0, "accepted": 0, "rejected": 0,
                            "applied": False, "entries": []}
            with mock.patch.object(qa_judge, "run", return_value=failed_judge), \
                    mock.patch.object(qa_repair, "run", return_value=empty_repair), \
                    contextlib.redirect_stdout(io.StringIO()):
                report = P.run_qa(cfg, backend="local", dry_run=True)
            self.assertFalse((root / "build/qa_findings.jsonl").exists())
            self.assertFalse((root / "build/qa_summary.json").exists())
            self.assertFalse((root / "build/qa/technical_report.json").exists())
            self.assertFalse((root / "build/qa_report.json").exists())
            judge_stage = [s for s in report["stages"] if s["name"] == "qa_judge"][0]
            self.assertFalse(judge_stage["ok"])

    def test_cmd_qa_exits_nonzero_when_judge_all_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            (tl / "script.rpy").write_text(
                'translate ukrainian start:\n\n'
                '    # e "Hello there."\n'
                '    e "Привіт там."\n', encoding="utf-8")
            cfg = {"workspace": root, "cache": root / "cache" / "translations.jsonl",
                   "build_dir": root / "build", "glossary": root / "glossary.json"}
            failed_judge = {"backend": "local", "model": "m", "selected": 1,
                            "cached": 0, "todo": 1, "judged": 0, "errors": 1,
                            "entries": []}
            empty_repair = {"total": 0, "accepted": 0, "rejected": 0,
                            "applied": False, "entries": []}
            args = argparse.Namespace(only=None, out=None, apply=False, generate=False,
                                      backend="local", models=None, cached_models=None,
                                      limit=None, verdicts="major", dry_run=False)
            with mock.patch.object(qa_judge, "run", return_value=failed_judge), \
                    mock.patch.object(qa_repair, "run", return_value=empty_repair), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    P.cmd_qa(cfg, args)
            self.assertEqual(caught.exception.code, 1)

    def test_command_runs_real_deterministic_stages_and_one_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            (tl / "script.rpy").write_text(
                'translate ukrainian start:\n\n'
                '    # e "Hello there."\n'
                '    e "Привіт там."\n', encoding="utf-8")
            cfg = {"workspace": root, "cache": root / "cache" / "translations.jsonl",
                   "build_dir": root / "build", "glossary": root / "glossary.json"}
            args = argparse.Namespace(only=None, out=None, apply=False, generate=False,
                                      backend="local", models=None, cached_models=None,
                                      limit=None, verdicts="major", dry_run=False)
            empty_judge = {"backend": "local", "model": "m", "selected": 0, "cached": 0,
                           "judged": 0, "errors": 0, "entries": []}
            empty_repair = {"total": 0, "accepted": 0, "rejected": 0, "applied": False,
                            "entries": []}
            with mock.patch.object(qa_judge, "run", return_value=empty_judge), \
                    mock.patch.object(qa_repair, "run", return_value=empty_repair), \
                    contextlib.redirect_stdout(io.StringIO()):
                report = P.cmd_qa(cfg, args)
            path = root / "build" / "qa_report.json"
            self.assertTrue(path.is_file())
            self.assertEqual(report["mode"], "qa")
            self.assertEqual([s["name"] for s in report["stages"]],
                             ["qa_scan", "qa_technical", "qa_judge", "qa_repair"])
            self.assertTrue((root / "build" / "qa_findings.jsonl").is_file())
            self.assertTrue((root / "build" / "qa" / "technical_report.json").is_file())


if __name__ == "__main__":
    unittest.main()
