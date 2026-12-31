"""GPU-free tests for QA judge optimizations: circuit breaker, prompt
prefix order, selective judging and duplicate skipping."""
import contextlib
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P
import qa_judge as Q
from qa import qa_judge, qa_repair, qa_scan, qa_technical
from renpy_tl import llm as L


def tl_text(lines):
    return "translate ukrainian test:\n" + "".join(
        '    # Qiu "%s"\n    Qiu "%s"\n' % (en, uk) for en, uk in lines)


def compact_response(keys, verdicts=None, details=None):
    # Wire format: verdicts is an object keyed by batch line number "0".."N-1".
    if verdicts is None:
        verdicts = ["ok"] * len(keys)
    content = json.dumps({
        "verdicts": {str(index): verdict
                     for index, verdict in enumerate(verdicts)},
        "details": details or []}, ensure_ascii=False)
    return {"choices": [{"message": {"content": content}}]}


class BaseJudgeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tl = self.root / "workspace" / "game" / "tl" / "ukrainian"
        self.tl.mkdir(parents=True)
        self.cache = self.root / "cache" / "qa_judgements.jsonl"
        self.out = self.root / "logs" / "qa_report.tsv"
        self.errors = self.root / "logs" / "qa_judge_errors.jsonl"
        self.cfg = {
            "workspace": str(self.root / "workspace"),
            "cache": str(self.root / "cache" / "translations.jsonl"),
            "glossary": {},
            "llm": {
                "base_url": "http://127.0.0.1:10109/v1",
                "model": "test-model",
                "api_key": "key",
                "timeout": 1,
                "min_interval_seconds": 0,
                "rate_limit_retries": 2,
                "rate_limit_wait": 60,
            },
            "retries": 2,
        }
        self.write_lines([
            ("One.", "Один."), ("Two.", "Два."), ("Three.", "Три."),
            ("Four.", "Чотири."), ("Five.", "П'ять."), ("Six.", "Шість."),
        ])

    def write_lines(self, lines, rel="a.rpy"):
        path = self.tl / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(tl_text(lines), encoding="utf-8")
        return path

    def run_judge(self, **kwargs):
        options = {
            "backend": "local", "model": "test-model",
            "cache_path": self.cache, "out_path": self.out,
            "errors_path": self.errors,
        }
        options.update(kwargs)
        return Q.run(self.cfg, **options)

    def transport(self, calls, responder=None):
        def fake(url, payload, api_key, timeout, opener=None):
            calls.append(payload)
            user = json.loads(payload["messages"][1]["content"])
            keys = [line["id"] for line in user["lines"]]
            if responder is not None:
                return responder(keys)
            return compact_response(keys)
        return fake

    @staticmethod
    def request_keys(payload):
        user = json.loads(payload["messages"][1]["content"])
        return [line["id"] for line in user["lines"]]


class CircuitBreakerTests(BaseJudgeTest):
    def test_stops_after_consecutive_network_errors(self):
        self.cfg["judge_consecutive_errors"] = 2
        calls = []

        def offline(keys):
            raise urllib.error.URLError("offline")

        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, offline)), \
                mock.patch.object(Q.time, "sleep"):
            stats = self.run_judge(batch_size=2)
        # Two batches fail with internal retries (2 calls each); the third is
        # never sent.
        self.assertEqual(len(calls), 4)
        self.assertTrue(stats["aborted"])
        self.assertEqual((stats["judged"], stats["errors"], stats["skipped"]),
                         (0, 4, 2))
        error_rows = [json.loads(line) for line in
                      self.errors.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(error_rows), 4)

    def test_success_resets_consecutive_error_counter(self):
        self.cfg["judge_consecutive_errors"] = 2
        rows = Q.collect_rows(self.cfg)
        batches = list(Q.batches_for_rows(rows, 2))
        bad_keys = {frozenset(row["key"] for row in batches[i])
                    for i in (0, 2)}
        calls = []

        def flaky(keys):
            if frozenset(keys) in bad_keys:
                raise urllib.error.URLError("offline")
            return compact_response(keys)

        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, flaky)), \
                mock.patch.object(Q.time, "sleep"):
            stats = self.run_judge(batch_size=2)
        self.assertEqual(len(calls), 5)  # 2 failed attempts + 1 ok + 2 failed
        self.assertFalse(stats["aborted"])
        self.assertEqual((stats["judged"], stats["errors"], stats["skipped"]),
                         (2, 4, 0))

    def test_network_error_never_splits_a_large_batch(self):
        self.cfg["judge_consecutive_errors"] = 3
        calls = []

        def offline(keys):
            raise urllib.error.URLError("offline")

        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, offline)), \
                mock.patch.object(Q.time, "sleep"):
            stats = self.run_judge(batch_size=16)
        # A 6-row batch would be split into halves on a validation error, but
        # a network error only retries the same request.
        self.assertEqual(len(calls), 2)
        self.assertEqual(stats["errors"], 6)
        error_rows = [json.loads(line) for line in
                      self.errors.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(error_rows), 6)


class PromptOrderTests(unittest.TestCase):
    def test_static_prefix_precedes_dynamic_context_and_is_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tl = tmp / "workspace" / "game" / "tl" / "ukrainian"
            tl.mkdir(parents=True)
            (tl / "a.rpy").write_text(tl_text([
                ("First line.", "Перший рядок."),
                ("I need [persistent.mom] here.", "Мені потрібна [persistent.mom] тут."),
                ("Third line.", "Третій рядок."),
                ("Fourth line.", "Четвертий рядок."),
            ]), encoding="utf-8")
            glossary = tmp / "glossary.json"
            glossary.write_text(json.dumps({
                "style": "Жива українська.",
                "speaker_gender": {"f": ["Qiu"]},
                "interpolations": {"persistent.mom": {"uk": "мама"}},
                "terms": {"Wasteland": "Пустеля"},
            }, ensure_ascii=False), encoding="utf-8")
            lore = tmp / "lore.json"
            lore.write_text(json.dumps({
                "story": "Пустеля і Зета.",
                "characters": {"Qiu": {"uk": "Цю", "role": "провідниця"}},
            }, ensure_ascii=False), encoding="utf-8")
            cfg = {
                "workspace": tl.parents[2],
                "cache": tmp / "cache" / "translations.jsonl",
                "glossary": glossary,
                "lore": lore,
                "context_after": 0,
                "llm": {"model": "test-model", "base_url": "http://127.0.0.1:9/v1",
                        "api_key": "k"},
            }
            rows = Q.collect_rows(cfg)
            runner = Q.JudgeRunner(cfg, "local", "test-model")
            system1 = runner.body_for_batch(rows[:3])["messages"][0]["content"]
            system2 = runner.body_for_batch(rows[3:])["messages"][0]["content"]
            prefix = (Q.SYSTEM_PROMPT + "\n\n" + Q.QA_OVERRIDE + "\n\n"
                      + L.system_prompt(cfg))
            self.assertTrue(system1.startswith(prefix))
            self.assertTrue(system2.startswith(prefix))
            self.assertIn(L.SPEAKER_GENDER_RULE, system1)
            self.assertLess(system1.index(Q.SYSTEM_PROMPT),
                            system1.index(Q.QA_OVERRIDE))
            self.assertLess(system1.index(Q.QA_OVERRIDE),
                            system1.index(L.system_prompt(cfg)))
            self.assertLess(system1.index(L.system_prompt(cfg)),
                            system1.index("Interpolation placeholders in this batch"))
            # Dynamic lore/glossary context follows the static prefix.
            self.assertLess(system1.index(L.system_prompt(cfg)),
                            system1.index("Пустеля і Зета."))

    def test_legacy_fallback_prompt_keeps_static_rubric_first(self):
        prompt = Q.build_system_prompt({"terms": {"Wasteland": "Пустеля"}})
        self.assertTrue(prompt.startswith(Q.SYSTEM_PROMPT))
        self.assertLess(prompt.index(Q.SYSTEM_PROMPT), prompt.index("Пустеля"))


class SelectiveJudgingTests(BaseJudgeTest):
    def test_select_judging_rows_keeps_findings_and_deterministic_control(self):
        rows = [{"key": "k%d" % i} for i in range(1, 7)]
        chosen, summary = Q.select_judging_rows(rows, {"k2", "k5"}, 2, 42)
        chosen_again, _ = Q.select_judging_rows(rows, {"k2", "k5"}, 2, 42)
        keys = [row["key"] for row in chosen]
        self.assertEqual(keys, [row["key"] for row in chosen_again])
        self.assertIn("k2", keys)
        self.assertIn("k5", keys)
        self.assertEqual(len(keys), 4)
        self.assertEqual(summary, {"findings": 2, "control": 2,
                                   "eligible": 4, "total": 6})
        all_rows, no_summary = Q.select_judging_rows(rows, None, 2, 42)
        self.assertEqual(all_rows, rows)
        self.assertIsNone(no_summary)

    def test_run_sends_only_findings_and_control_sample(self):
        rows = Q.collect_rows(self.cfg)
        finding_key = rows[1]["key"]
        expected_rows, _ = Q.select_judging_rows(rows, {finding_key}, 1, 7)
        expected_keys = [row["key"] for row in expected_rows]
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            stats = self.run_judge(select_keys={finding_key}, control_sample=1, seed=7)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.request_keys(calls[0]), expected_keys)
        self.assertEqual(stats["selected"], 6)
        self.assertEqual(stats["eligible"], 2)
        self.assertEqual(stats["selective"],
                         {"findings": 1, "control": 1, "eligible": 2, "total": 6})
        self.assertEqual(stats["judged"], 2)
        cache_rows = [json.loads(line) for line in
                      self.cache.read_text(encoding="utf-8").splitlines()]
        self.assertEqual({row["key"] for row in cache_rows}, set(expected_keys))

    def test_load_finding_keys_reads_both_reports(self):
        build = self.root / "build"
        build.mkdir(parents=True)
        (build / "qa_findings.jsonl").write_text(
            json.dumps({"key": "a1"}) + "\nnot json\n" + json.dumps({"key": "a2"}) + "\n",
            encoding="utf-8")
        (build / "qa").mkdir(parents=True)
        (build / "qa" / "technical_report.json").write_text(
            json.dumps({"issues": [{"key": "a3"}, {"key": "a1"}, {"key": ""}]}),
            encoding="utf-8")
        self.cfg["build_dir"] = str(build)
        self.assertEqual(Q.load_finding_keys(self.cfg), {"a1", "a2", "a3"})

    def test_qa_pipeline_passes_finding_keys_in_selective_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {"workspace": root, "cache": root / "cache" / "translations.jsonl",
                   "build_dir": root / "build", "glossary": root / "glossary.json"}
            scan_finding = {"key": "k1", "file": "a.rpy", "line": 1, "speaker": "e",
                            "origin": "cache", "en": "Hi", "uk": "Привіт",
                            "category": "empty_branch", "severity": "hard",
                            "detail": "x"}
            seen = {}

            def judge(*args, **kwargs):
                seen.update(kwargs)
                return {"backend": "local", "model": "m", "selected": 1,
                        "cached": 0, "judged": 0, "errors": 0, "skipped": 0,
                        "aborted": False, "entries": []}

            with mock.patch.object(qa_scan, "scan",
                                   return_value=([], [scan_finding], {"findings_total": 1})), \
                    mock.patch.object(qa_scan, "write_reports"), \
                    mock.patch.object(qa_technical, "scan", return_value=([], [], {})), \
                    mock.patch.object(qa_technical, "write_report"), \
                    mock.patch.object(qa_judge, "run", side_effect=judge), \
                    mock.patch.object(qa_repair, "run", return_value={
                        "total": 0, "accepted": 0, "rejected": 0,
                        "applied": False, "entries": []}), \
                    contextlib.redirect_stdout(io.StringIO()):
                P.run_qa(cfg, backend="local", dry_run=True, selective=True,
                         control_sample=3, seed=11)
            self.assertEqual(seen.get("select_keys"), {"k1"})
            self.assertEqual(seen.get("control_sample"), 3)
            self.assertEqual(seen.get("seed"), 11)


class DuplicateSkippingTests(BaseJudgeTest):
    def test_identical_speaker_en_uk_is_judged_once(self):
        self.write_lines([
            ("Same.", "Одне."),
            ("Other.", "Інше."),
            ("Same.", "Одне."),
            ("Third.", "Третє."),
        ])
        rows = Q.collect_rows(self.cfg)
        calls = []

        def responder(keys):
            return compact_response(
                keys, verdicts=["major"] + ["ok"] * (len(keys) - 1),
                details=[{"index": 0, "categories": ["style"],
                          "comment": "повтор", "suggested_uk": ""}])

        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, responder)):
            stats = self.run_judge(batch_size=10)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.request_keys(calls[0])), 3)
        self.assertEqual(stats["judged"], 4)
        self.assertEqual(stats["deduplicated"], 1)
        self.assertEqual(stats["llm_rows"], 3)
        records = {row["key"]: row for row in (
            json.loads(line) for line in
            self.cache.read_text(encoding="utf-8").splitlines())}
        self.assertEqual(set(records), {row["key"] for row in rows})
        duplicate_key = rows[2]["key"]
        self.assertEqual(records[rows[0]["key"]]["verdict"], "major")
        self.assertEqual(records[duplicate_key]["verdict"], "major")
        self.assertEqual(records[duplicate_key]["comment"], "повтор")

    def test_duplicate_reuses_verdict_cached_under_another_key(self):
        self.write_lines([
            ("Same.", "Одне."),
            ("Other.", "Інше."),
            ("Same.", "Одне."),
        ])
        rows = Q.collect_rows(self.cfg)
        result = {"verdict": "major", "categories": ["style"],
                  "comment": "з кешу", "suggested_uk": ""}
        Q.append_jsonl(self.cache, [Q.make_record(
            rows[0], result, "local", "test-model", Q.DEFAULT_RUBRIC_VERSION,
            Q.judge_prompt_fingerprint(self.cfg))])
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            stats = self.run_judge(batch_size=10)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.request_keys(calls[0]), [rows[1]["key"]])
        self.assertEqual((stats["cached"], stats["reused"], stats["judged"]),
                         (1, 1, 1))
        self.assertEqual(stats["deduplicated"], 0)
        self.assertEqual(len(stats["entries"]), 3)
        entry = [record for row, record in stats["entries"]
                 if row["key"] == rows[2]["key"]][0]
        self.assertEqual(entry["verdict"], "major")
        self.assertEqual(entry["comment"], "з кешу")


if __name__ == "__main__":
    unittest.main()
