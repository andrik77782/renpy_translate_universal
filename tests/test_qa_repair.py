import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P
import qa_judge as Q
import qa_repair as R


class QARepairTests(unittest.TestCase):
    def test_default_judgement_paths_match_across_cwd(self):
        self.assertTrue(Q.DEFAULT_CACHE.is_absolute())
        self.assertEqual(Q.DEFAULT_CACHE, R.DEFAULT_JUDGEMENTS)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tl = self.root / "workspace" / "game" / "tl" / "ukrainian"
        self.tl.mkdir(parents=True)
        self.cache_dir = self.root / "cache"
        self.cache_dir.mkdir()
        self.glossary = self.root / "glossary.json"
        self.glossary.write_text("{}", encoding="utf-8")
        self.cfg = {
            "workspace": self.root / "workspace",
            "cache": self.cache_dir / "translations.jsonl",
            "glossary": self.glossary,
            "llm": {"base_url": "http://127.0.0.1:1/v1", "model": "test"},
            "batch_size": 2,
            "retries": 1,
            "gender": {"enabled": False},
        }
        self.judgements = self.root / "qa_judgements.jsonl"
        self.manual = self.cache_dir / "manual.jsonl"
        self.out = self.root / "build" / "qa_repairs.tsv"
        self.keys = self.root / "build" / "qa_repair_keys.txt"
        self.rpy = self.tl / "a.rpy"

    def write_tl(self, source, current):
        source_literal = json.dumps(source, ensure_ascii=False)
        current_literal = json.dumps(current, ensure_ascii=False)
        self.rpy.write_text(
            "translate ukrainian test:\n\n    # Qiu %s\n    Qiu %s\n"
            % (source_literal, current_literal), encoding="utf-8")

    def row(self):
        rows = Q.collect_rows(self.cfg)
        self.assertEqual(len(rows), 1)
        return rows[0]

    @staticmethod
    def judgement(row, suggested, uk_sha1=None, verdict="major"):
        return {
            "key": row["key"], "file": row["file"], "line": row["line"],
            "speaker": row["speaker"], "origin": "cache",
            "uk_sha1": uk_sha1 or row["uk_sha1"], "judge": "gemini",
            "model": "test-model", "rubric_version": "v1",
            "prompt_sha": "p" * 64, "verdict": verdict,
            "categories": [], "comment": "test comment", "suggested_uk": suggested,
            "ts": "2026-01-01T00:00:00+00:00",
        }

    def write_judgements(self, records):
        self.judgements.write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
            encoding="utf-8")

    def prepare_single(self, source, current, suggested, uk_sha1=None, verdict="major"):
        self.write_tl(source, current)
        row = self.row()
        self.write_judgements([self.judgement(row, suggested, uk_sha1, verdict)])
        return row

    def run_single(self, source, current, suggested, dry_run=True, apply=False,
                   uk_sha1=None, verdict="major", **kwargs):
        self.prepare_single(source, current, suggested, uk_sha1, verdict)
        options = {
            "judgements_path": self.judgements, "manual_path": self.manual,
            "out_path": self.out, "keys_out": self.keys,
            "dry_run": dry_run, "apply": apply, "verdicts": verdict,
        }
        options.update(kwargs)
        return R.run(self.cfg, **options), Q.collect_rows(self.cfg)[0]

    def test_accepts_quote_suggestion_and_writes_expected_tsv(self):
        stats, row = self.run_single(
            "Hello, friend.", "Старий переклад.", 'Привіт, "друже".',
            dry_run=False)
        self.assertEqual((stats["total"], stats["accepted"], stats["rejected"]), (1, 1, 0))
        entry = stats["entries"][0]
        self.assertEqual(entry["status"], "accepted")
        self.assertIn('\\"', entry["candidate"])
        with self.out.open(encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            self.assertEqual(reader.fieldnames, list(R.TSV_COLUMNS))
            report = list(reader)
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0]["key"], row["key"])
        self.assertEqual(report[0]["status"], "accepted")
        self.assertEqual(report[0]["new_uk"], entry["candidate"])
        self.assertEqual(report[0]["model"], "test-model")

    def test_rejection_reasons(self):
        cases = [
            ("same", "Hello.", "Привіт.", "Привіт.", "same"),
            ("empty", "Hello.", "Старий.", "", "empty"),
            ("length", "Hello.", "Дуже довгий старий переклад.", "Коротко.", "length"),
            ("no_cyrillic", "Hello.", "Старий.", "Goodbye.", "no_cyrillic"),
            ("validator", "Hello [qiu.name].", "Старий.", "Привіт.", "validator:"),
        ]
        for name, source, current, suggested, expected in cases:
            with self.subTest(name=name):
                stats, _ = self.run_single(source, current, suggested)
                self.assertEqual(stats["total"], 1)
                entry = stats["entries"][0]
                self.assertEqual(entry["status"], "rejected")
                if expected.endswith(":"):
                    self.assertTrue(entry["reason"].startswith(expected), entry["reason"])
                else:
                    self.assertEqual(entry["reason"], expected)

    def test_stale_uk_sha1_is_ignored(self):
        stats, _ = self.run_single(
            "Hello.", "Старий.", "Привіт.", uk_sha1="0" * 40)
        self.assertEqual(stats["total"], 0)
        self.assertEqual(stats["entries"], [])

    def test_dry_run_writes_no_files_and_does_not_apply(self):
        self.prepare_single("Hello.", "Старий.", "Привіт.")
        before = self.rpy.read_bytes()
        stats = R.run(
            self.cfg, judgements_path=self.judgements, manual_path=self.manual,
            out_path=self.out, keys_out=self.keys, dry_run=True, apply=True)
        self.assertEqual(stats["accepted"], 1)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.keys.exists())
        self.assertFalse(self.manual.exists())
        self.assertEqual(self.rpy.read_bytes(), before)

    def test_apply_updates_rpy_without_llm_and_is_idempotent(self):
        row = self.prepare_single("Hello.", "Старий.", "Привіт.")
        with mock.patch.object(P, "ask_llm") as ask:
            first = R.run(
                self.cfg, judgements_path=self.judgements, manual_path=self.manual,
                out_path=self.out, keys_out=self.keys, apply=True)
        ask.assert_not_called()
        self.assertEqual(first["accepted"], 1)
        self.assertEqual(first["manual_added"], 1)
        manual_rows = [json.loads(line) for line in self.manual.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(manual_rows, [{"key": row["key"], "uk": "Привіт."}])
        self.assertIn("Привіт.", self.rpy.read_text(encoding="utf-8"))
        self.assertEqual(self.keys.read_text(encoding="utf-8").strip(), manual_rows[0]["key"])
        manual_before, rpy_before = self.manual.read_bytes(), self.rpy.read_bytes()
        R.run(
            self.cfg, judgements_path=self.judgements, manual_path=self.manual,
            out_path=self.out, keys_out=self.keys, apply=True)
        self.assertEqual(self.manual.read_bytes(), manual_before)
        self.assertEqual(self.rpy.read_bytes(), rpy_before)
        self.assertEqual(len(self.manual.read_text(encoding="utf-8").splitlines()), 1)

    def test_apply_honors_arbitrary_manual_path_without_llm(self):
        row = self.prepare_single("Hello.", "Старий.", "Привіт.")
        custom_manual = self.root / "custom" / "review.jsonl"
        with mock.patch.object(P, "ask_llm", side_effect=AssertionError("LLM called")) as ask:
            stats = R.run(
                self.cfg, judgements_path=self.judgements, manual_path=custom_manual,
                out_path=self.out, keys_out=self.keys, apply=True)
        ask.assert_not_called()
        self.assertEqual(stats["manual_added"], 1)
        manual_rows = [
            json.loads(line)
            for line in custom_manual.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(manual_rows, [{"key": row["key"], "uk": "Привіт."}])
        self.assertIn("Привіт.", self.rpy.read_text(encoding="utf-8"))

    def test_tsv_contains_rejected_status(self):
        self.run_single("Hello.", "Старий.", "", dry_run=False)
        with self.out.open(encoding="utf-8", newline="") as stream:
            report = list(csv.DictReader(stream, delimiter="\t"))
        self.assertEqual(report[0]["status"], "rejected")
        self.assertEqual(report[0]["reason"], "empty")

    def test_limit_is_applied_after_verdict_selection(self):
        rows = [
            {"key": "ok", "uk_sha1": "a"},
            {"key": "major", "uk_sha1": "b"},
        ]
        records = {}
        for row, verdict in zip(rows, ("ok", "major")):
            record = self.judgement(
                {"key": row["key"], "file": "a.rpy", "line": 1, "speaker": "narrator",
                 "uk_sha1": row["uk_sha1"]}, "Привіт.", row["uk_sha1"], verdict)
            records[(row["key"], row["uk_sha1"], "gemini", "v1")] = record
        selected = R.select_candidates(rows, records, limit=1)
        self.assertEqual([row["key"] for row, _ in selected], ["major"])

    def test_generate_minor_empty_uses_pipeline_item_context_and_note(self):
        with mock.patch.object(P, "translate_batch") as translate:
            translate.side_effect = lambda cfg, glossary, batch, context, retries, failures, notes=None: {
                batch[0].key: "Привіт."}
            stats, row = self.run_single(
                "Hello.", "Старий.", "", verdict="minor",
                generate=True, dry_run=False)
        self.assertEqual((stats["accepted"], stats["rejected"]), (1, 0))
        entry = stats["entries"][0]
        self.assertEqual(entry["candidate"], "Привіт.")
        args = translate.call_args.args
        item = args[2][0]
        self.assertEqual((item.key, item.source, item.speaker, item.line),
                         (row["key"], row["en"], row["speaker"], row["line"]))
        self.assertIsNone(item.span)
        self.assertEqual(item.current, row["uk"])
        self.assertEqual(args[3][-1]["uk"], row["uk"])
        self.assertEqual(translate.call_args.kwargs["notes"][item.key], "empty")
        self.assertIn("Current script file: a.rpy", args[1])
        self.assertFalse(self.manual.exists())
        with self.out.open(encoding="utf-8", newline="") as stream:
            report = list(csv.DictReader(stream, delimiter="\t"))
        self.assertEqual(report[0]["status"], "accepted")

    def test_generate_restores_quotes_placeholders_and_ukg(self):
        self.cfg["gender"] = {"enabled": True}
        with mock.patch.object(P, "ask_llm") as ask:
            ask.return_value = {
                "0": 'Привіт, "друже" [qiu.name] {ukg=пішов|пішла|пішло}.'}
            stats, row = self.run_single(
                "Hello [qiu.name].", "Старий [qiu.name].", "", verdict="minor",
                generate=True, dry_run=False, min_ratio=0.1, max_ratio=10)
        self.assertEqual(stats["accepted"], 1, stats["entries"])
        expected = ('Привіт, ' + chr(92) + '"друже' + chr(92) + '" '
                    + '[qiu.name] {ukg=пішов|пішла|пішло}.')
        self.assertEqual(stats["entries"][0]["candidate"], expected)
        payload = ask.call_args.args[2]
        self.assertEqual(payload["lines"][0]["note"], "empty")
        self.assertEqual(payload["context"][-1]["uk"], row["uk"])

    def test_generate_rejects_length(self):
        with mock.patch.object(P, "translate_batch") as translate:
            translate.side_effect = lambda cfg, glossary, batch, context, retries, failures, notes=None: {
                batch[0].key: "Коротко."}
            stats, _ = self.run_single(
                "Hello.", "Дуже довгий старий переклад.", "", verdict="minor",
                generate=True, dry_run=False)
        entry = stats["entries"][0]
        self.assertEqual(entry["status"], "rejected")
        self.assertEqual(entry["reason"], "generate: length")
        self.assertEqual(entry["candidate"], "Коротко.")

    def test_generate_rejects_validator_and_does_not_write_manual(self):
        with mock.patch.object(P, "translate_batch") as translate:
            translate.side_effect = lambda cfg, glossary, batch, context, retries, failures, notes=None: {
                batch[0].key: "Привіт."}
            stats, _ = self.run_single(
                "Hello [qiu.name].", "Старий.", "", verdict="minor",
                generate=True, dry_run=False, apply=True)
        entry = stats["entries"][0]
        self.assertEqual(entry["status"], "rejected")
        self.assertTrue(entry["reason"].startswith("generate/validator:"), entry)
        self.assertFalse(self.manual.exists())

    def test_generate_system_exit_preserves_earlier_result_in_tsv(self):
        self.write_tl("Hello.", "Старий.")
        second = self.tl / "b.rpy"
        second.write_text(
            "translate ukrainian test:\n\n    # Qiu %s\n    Qiu %s\n"
            % (json.dumps("Goodbye.", ensure_ascii=False),
               json.dumps("Старий другий.", ensure_ascii=False)),
            encoding="utf-8")
        rows = Q.collect_rows(self.cfg)
        self.assertEqual(len(rows), 2)
        self.write_judgements([
            self.judgement(row, "", verdict="minor") for row in rows
        ])
        calls = []

        def generate(cfg, glossary, batch, context, retries, failures, notes=None):
            calls.append(batch[0].key)
            if len(calls) == 1:
                return {batch[0].key: "Привіт."}
            raise SystemExit(2)

        with mock.patch.object(P, "translate_batch", side_effect=generate):
            with self.assertRaises(SystemExit) as raised:
                R.run(
                    self.cfg, judgements_path=self.judgements,
                    manual_path=self.manual, out_path=self.out, keys_out=self.keys,
                    generate=True, verdicts="minor")
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(len(calls), 2)
        with self.out.open(encoding="utf-8", newline="") as stream:
            report = list(csv.DictReader(stream, delimiter="\t"))
        self.assertEqual(len(report), 2)
        self.assertEqual(report[0]["status"], "accepted")
        self.assertEqual(report[0]["new_uk"], "Привіт.")
        self.assertEqual(report[1]["status"], "rejected")
        self.assertEqual(report[1]["reason"], "generate: LLM exit 2")

    def test_generate_dry_run_has_no_http_or_writes(self):
        self.prepare_single("Hello.", "Старий.", "", verdict="minor")
        before = self.rpy.read_bytes()
        with mock.patch.object(P, "translate_batch") as translate, \
                mock.patch.object(P, "ask_llm") as ask:
            stats = R.run(
                self.cfg, judgements_path=self.judgements, manual_path=self.manual,
                out_path=self.out, keys_out=self.keys, dry_run=True, apply=True,
                generate=True, verdicts="minor")
        translate.assert_not_called()
        ask.assert_not_called()
        self.assertEqual(stats["rejected"], 1)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.keys.exists())
        self.assertFalse(self.manual.exists())
        self.assertEqual(self.rpy.read_bytes(), before)

    def test_generate_apply_is_idempotent_with_arbitrary_manual(self):
        row = self.prepare_single("Hello.", "Старий.", "", verdict="minor")
        custom_manual = self.root / "custom" / "review.jsonl"
        with mock.patch.object(P, "translate_batch") as translate, \
                mock.patch.object(P, "ask_llm") as ask:
            translate.side_effect = lambda cfg, glossary, batch, context, retries, failures, notes=None: {
                batch[0].key: "Привіт."}
            first = R.run(
                self.cfg, judgements_path=self.judgements, manual_path=custom_manual,
                out_path=self.out, keys_out=self.keys, apply=True, generate=True,
                verdicts="minor")
            self.assertEqual(first["accepted"], 1)
            manual_before = custom_manual.read_bytes()
            rpy_before = self.rpy.read_bytes()
            second = R.run(
                self.cfg, judgements_path=self.judgements, manual_path=custom_manual,
                out_path=self.out, keys_out=self.keys, apply=True, generate=True,
                verdicts="minor")
        self.assertEqual(second["total"], 0)
        ask.assert_not_called()
        self.assertEqual(translate.call_count, 1)
        self.assertEqual(custom_manual.read_bytes(), manual_before)
        self.assertEqual(self.rpy.read_bytes(), rpy_before)
        manual_rows = [
            json.loads(line)
            for line in custom_manual.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(manual_rows, [{"key": row["key"], "uk": "Привіт."}])


if __name__ == "__main__":
    unittest.main()