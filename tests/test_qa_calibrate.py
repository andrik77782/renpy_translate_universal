"""GPU-free tests for qa-calibrate: sampling, judgements prefill, metrics, CLI."""
import argparse
import contextlib
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P
from qa import qa_calibrate


def make_cfg(root, count=30):
    """Minimal profile cfg with a synthetic translated game (GPU-free)."""
    tl = root / "game" / "tl" / "ukrainian"
    tl.mkdir(parents=True)
    parts = []
    for i in range(count):
        parts.append(
            'translate ukrainian start_%02d:\n\n'
            '    # e "source line %d."\n'
            '    e "\u043f\u0435\u0440\u0435\u043a\u043b\u0430\u0434 %d."\n'
            % (i, i, i))
    (tl / "script.rpy").write_text("\n".join(parts), encoding="utf-8")
    return {"workspace": root, "cache": root / "cache" / "translations.jsonl",
            "build_dir": root / "build", "glossary": root / "glossary.json"}


def read_tsv(path):
    with open(path, encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def args_namespace(**kwargs):
    base = {"make_sample": None, "seed": None, "judgements": None, "out": None,
            "gold": None, "out_json": None, "force": False,
            "strata": None, "allow_stale": False}
    base.update(kwargs)
    return argparse.Namespace(**base)


class SampleTests(unittest.TestCase):
    def test_same_seed_gives_same_sample_and_count_is_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(Path(tmp))
            rows_a = qa_calibrate.sample_rows(cfg, 10, seed=20261231)
            rows_b = qa_calibrate.sample_rows(cfg, 10, seed=20261231)
            self.assertEqual([row["key"] for row in rows_a],
                             [row["key"] for row in rows_b])
            self.assertEqual(len(rows_a), 10)
            rows_all = qa_calibrate.sample_rows(cfg, 100, seed=1)
            self.assertEqual(len(rows_all), 30)
            with self.assertRaises(ValueError):
                qa_calibrate.sample_rows(cfg, 0)

    def test_existing_file_kept_without_force_and_overwritten_with_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_cfg(root)
            gold = root / "gold.tsv"
            with contextlib.redirect_stdout(io.StringIO()):
                target, written = qa_calibrate.make_sample(cfg, 5, out_path=gold)
            self.assertTrue(written)
            self.assertTrue(target.is_file())
            gold.write_text(gold.read_text(encoding="utf-8") + "HUMAN\n",
                            encoding="utf-8")
            before = gold.read_bytes()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                _target, written = qa_calibrate.make_sample(cfg, 5, out_path=gold)
            self.assertFalse(written)
            self.assertIn("не перезаписано", out.getvalue())
            self.assertEqual(gold.read_bytes(), before)
            with contextlib.redirect_stdout(io.StringIO()):
                _target, written = qa_calibrate.make_sample(
                    cfg, 5, out_path=gold, force=True)
            self.assertTrue(written)
            self.assertNotIn(b"HUMAN", gold.read_bytes())

    def test_default_target_is_build_dir_gold_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_cfg(root)
            with contextlib.redirect_stdout(io.StringIO()):
                target, _written = qa_calibrate.make_sample(cfg, 3)
            self.assertEqual(target, root / "build" / "qa_gold_sample.tsv")
            self.assertTrue(target.is_file())

    def test_judgements_prefill_uses_last_record_and_ignores_uk_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = make_cfg(root)
            rows = qa_calibrate.sample_rows(cfg, 5, seed=7)
            k1, k2, k3 = (row["key"] for row in rows[:3])
            bad_sha = hashlib.sha1("\u0456\u043d\u0448\u0438\u0439".encode("utf-8")).hexdigest()
            sha = qa_calibrate.judge_prompt_sha(cfg)
            self.assertTrue(sha)
            records = [
                {"key": k1, "verdict": "major", "model": "m1",
                 "categories": ["gender", "style"], "comment": "c1",
                 "uk_sha1": bad_sha, "prompt_sha": sha},
                {"key": k1, "verdict": "minor", "model": "m2",
                 "categories": ["grammar"], "comment": "c2",
                 "prompt_sha": sha},
                {"key": k2, "verdict": "ok", "model": "m3",
                 "categories": ["style"], "comment": "c3", "uk": rows[1]["uk"],
                 "prompt_sha": sha},
                {"key": k3, "verdict": "major", "model": "m4",
                 "uk": "\u0445\u0435\u0431\u043d\u0438\u0439 \u0442\u0435\u043a\u0441\u0442",
                 "prompt_sha": sha},
                {"key": "unknown-key", "verdict": "major"},
                {"no-key": True},
            ]
            judgements = root / "judgements.jsonl"
            judgements.write_text(
                "\n".join(json.dumps(item, ensure_ascii=False)
                          for item in records) + "\n", encoding="utf-8")
            gold = root / "gold.tsv"
            with contextlib.redirect_stdout(io.StringIO()):
                qa_calibrate.make_sample(cfg, 5, seed=7, out_path=gold,
                                         judgements_path=judgements)
            table = read_tsv(gold)
            by_key = {row["key"]: row for row in table}
            first = by_key[k1]
            self.assertEqual(first["judge_verdict"], "minor")
            self.assertEqual(first["judge_model"], "m2")
            self.assertEqual(first["judge_categories"], "grammar")
            self.assertEqual(first["judge_comment"], "c2")
            second = by_key[k2]
            self.assertEqual(second["judge_verdict"], "ok")
            self.assertEqual(second["judge_categories"], "style")
            third = by_key[k3]
            self.assertEqual(third["judge_verdict"], "")
            self.assertEqual(third["judge_categories"], "")
            self.assertEqual(third["judge_model"], "")
            for row in table:
                self.assertEqual(row["human_verdict"], "")
                self.assertEqual(row["human_categories"], "")
                self.assertEqual(row["human_note"], "")


def gold_row(key, human, judge):
    return {
        "key": key, "file": "script.rpy", "line": "1", "speaker": "e",
        "en": "source", "uk": "\u043f\u0435\u0440\u0435\u043a\u043b\u0430\u0434",
        "judge_model": "m", "judge_verdict": judge,
        "judge_categories": "", "judge_comment": "",
        "human_verdict": human, "human_categories": "", "human_note": "",
    }


def write_gold(path, rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(qa_calibrate.TSV_COLUMNS),
                            delimiter="\t", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    path.write_text(output.getvalue(), encoding="utf-8")


class MetricTests(unittest.TestCase):
    def gold_rows(self):
        rows = []
        counter = 0

        def add(human, judge, count):
            nonlocal counter
            for _ in range(count):
                counter += 1
                rows.append(gold_row("k%d" % counter, human, judge))

        add("ok", "ok", 3)
        add("ok", "minor", 1)
        add("ok", "", 1)            # judge_missing
        add("minor", "minor", 2)
        add("minor", "major", 1)
        add("major", "major", 2)
        add("major", "ok", 1)       # false negative
        add("major", "minor", 1)    # false negative
        add("", "", 2)              # unlabeled
        add("PERFECT", "ok", 1)     # invalid human verdict
        add("  OK  ", "OK ", 1)     # normalized -> agreement
        return rows

    def test_metrics_on_synthetic_gold_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            gold = Path(tmp) / "gold.tsv"
            write_gold(gold, self.gold_rows())
            stats = qa_calibrate.evaluate_gold(gold)
            self.assertEqual(stats["total"], 16)
            self.assertEqual(stats["unlabeled"], 2)
            self.assertEqual(stats["invalid"], 1)
            self.assertEqual(stats["labeled"], 13)
            self.assertEqual(stats["judge_missing"], 1)
            agreement = stats["agreement"]
            self.assertEqual(agreement["compared"], 12)
            self.assertEqual(agreement["pairs_equal"], 8)
            self.assertAlmostEqual(agreement["percent"], 100.0 * 8 / 12)
            confusion = stats["confusion"]
            self.assertEqual(confusion["ok"], {"ok": 4, "minor": 1, "major": 0})
            self.assertEqual(confusion["minor"], {"ok": 0, "minor": 2, "major": 1})
            self.assertEqual(confusion["major"], {"ok": 1, "minor": 1, "major": 2})
            per_class = stats["per_class"]
            ok = per_class["ok"]
            self.assertAlmostEqual(ok["precision"], 4 / 5)
            self.assertAlmostEqual(ok["recall"], 4 / 5)
            self.assertAlmostEqual(ok["f1"], 4 / 5)
            self.assertEqual(ok["support"], 5)
            minor = per_class["minor"]
            self.assertAlmostEqual(minor["precision"], 0.5)
            self.assertAlmostEqual(minor["recall"], 2 / 3)
            self.assertAlmostEqual(minor["f1"], 4 / 7)
            self.assertEqual(minor["support"], 3)
            major = per_class["major"]
            self.assertAlmostEqual(major["precision"], 2 / 3)
            self.assertAlmostEqual(major["recall"], 0.5)
            self.assertAlmostEqual(major["f1"], 4 / 7)
            self.assertEqual(major["support"], 4)
            macro = sum(per_class[name]["f1"]
                        for name in ("ok", "minor", "major")) / 3
            self.assertAlmostEqual(per_class["macro_f1"], macro)
            binary = stats["major_binary"]
            self.assertEqual(binary["true_positives"], 2)
            self.assertEqual(binary["false_positives"], 1)
            self.assertEqual(binary["false_negatives"], 2)
            self.assertEqual(binary["true_negatives"], 7)
            self.assertAlmostEqual(binary["precision"], 2 / 3)
            self.assertAlmostEqual(binary["recall"], 0.5)
            self.assertAlmostEqual(binary["f1"], 4 / 7)

    def test_report_and_out_json_and_low_accuracy_still_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gold = root / "gold.tsv"
            write_gold(gold, self.gold_rows())
            out_json = root / "calibration.json"
            cfg = {"workspace": root, "build_dir": root / "build"}
            args = args_namespace(gold=str(gold), out_json=str(out_json))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                returned = qa_calibrate.cmd_qa_calibrate(cfg, args)
            self.assertEqual(returned, qa_calibrate.evaluate_gold(gold))
            text = out.getvalue()
            self.assertIn("\u041c\u0430\u0442\u0440\u0438\u0446\u044f", text)
            self.assertIn("Macro F1", text)
            self.assertTrue(out_json.is_file())
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(set(data), {"total", "labeled", "unlabeled",
                                         "invalid", "judge_missing", "confusion",
                                         "per_class", "major_binary", "agreement",
                                         "weighted", "strata"})
            self.assertFalse(data["weighted"]["applied"])
            self.assertEqual(data["strata"], {})

    def test_missing_file_missing_columns_and_zero_labeled_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                qa_calibrate.evaluate_gold(root / "nope.tsv")
            broken = root / "broken.tsv"
            broken.write_text("key\tfile\n1\tscript.rpy\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                qa_calibrate.evaluate_gold(broken)
            empty = root / "empty.tsv"
            write_gold(empty, [gold_row("k1", "", "")])
            with self.assertRaises(ValueError):
                qa_calibrate.evaluate_gold(empty)

    def test_cmd_qa_calibrate_exits_on_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {"workspace": root, "build_dir": root / "build"}
            with self.assertRaises(SystemExit):
                qa_calibrate.cmd_qa_calibrate(
                    cfg, args_namespace(gold=str(root / "nope.tsv")))
            with self.assertRaises(SystemExit):
                qa_calibrate.cmd_qa_calibrate(cfg, args_namespace())


def write_judgements(path, rows, verdicts, prompt_sha):
    """Write a judge-cache JSONL: verdicts maps key -> verdict."""
    lines = []
    for row in rows:
        verdict = verdicts.get(row["key"])
        if verdict is None:
            continue
        lines.append(json.dumps({
            "key": row["key"], "verdict": verdict, "model": "m",
            "categories": [], "comment": "", "uk": row["uk"],
            "prompt_sha": prompt_sha,
        }, ensure_ascii=False))
    path.write_text("\n".join(lines) + ("\n" if lines else ""),
                    encoding="utf-8")


class StratifiedSampleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cfg = make_cfg(self.root)
        self.rows = qa_calibrate.sample_rows(self.cfg, 100)
        self.sha = qa_calibrate.judge_prompt_sha(self.cfg)
        # 6 major, 10 minor, 14 ok
        self.verdicts = {}
        for index, row in enumerate(self.rows):
            if index < 6:
                self.verdicts[row["key"]] = "major"
            elif index < 16:
                self.verdicts[row["key"]] = "minor"
            else:
                self.verdicts[row["key"]] = "ok"
        self.judgements = self.root / "judgements.jsonl"
        write_judgements(self.judgements, self.rows, self.verdicts, self.sha)

    def tearDown(self):
        self._tmp.cleanup()

    def test_parse_strata_valid_and_invalid(self):
        self.assertEqual(qa_calibrate.parse_strata("major=100, minor=5,ok=0"),
                         {"major": 100, "minor": 5, "ok": 0})
        self.assertEqual(qa_calibrate.parse_strata("unjudged=3"), {"unjudged": 3})
        for bad in ("", "   ", "major", "major=x", "major=-1", "boom=2",
                    "major=1,major=2", "major=0"):
            with self.assertRaises(ValueError, msg=bad):
                qa_calibrate.parse_strata(bad)

    def test_stratified_quotas_deterministic_and_disjoint(self):
        strata = {"major": 3, "minor": 4, "ok": 5}
        first = qa_calibrate.sample_rows(
            self.cfg, None, seed=11, strata=strata,
            judgements_path=self.judgements, prompt_sha=self.sha)
        second = qa_calibrate.sample_rows(
            self.cfg, None, seed=11, strata=strata,
            judgements_path=self.judgements, prompt_sha=self.sha)
        self.assertEqual([r["key"] for r in first], [r["key"] for r in second])
        self.assertEqual(len(first), 12)
        keys = [r["key"] for r in first]
        self.assertEqual(len(set(keys)), 12)
        counts = {}
        for row in first:
            counts[self.verdicts[row["key"]]] = counts.get(
                self.verdicts[row["key"]], 0) + 1
        self.assertEqual(counts, strata)
        # different seed changes the picks (but keeps quotas)
        other = qa_calibrate.sample_rows(
            self.cfg, None, seed=12, strata=strata,
            judgements_path=self.judgements, prompt_sha=self.sha)
        self.assertNotEqual(keys, [r["key"] for r in other])

    def test_quota_larger_than_population_takes_whole_stratum(self):
        rows = qa_calibrate.sample_rows(
            self.cfg, None, seed=5, strata={"major": 50},
            judgements_path=self.judgements, prompt_sha=self.sha)
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(self.verdicts[r["key"]] == "major" for r in rows))

    def test_tsv_stratum_and_weight_columns(self):
        gold = self.root / "gold.tsv"
        with contextlib.redirect_stdout(io.StringIO()):
            qa_calibrate.make_sample(
                self.cfg, 100, seed=3, out_path=gold,
                judgements_path=self.judgements,
                strata={"major": 3, "minor": 4, "ok": 5})
        table = read_tsv(gold)
        self.assertEqual(len(table), 12)
        for row in table:
            self.assertEqual(row["judge_verdict"],
                             self.verdicts[row["key"]])
            self.assertEqual(row["stratum"], row["judge_verdict"])
        expected = {"major": 6 / 3, "minor": 10 / 4, "ok": 14 / 5}
        for row in table:
            self.assertAlmostEqual(float(row["weight"]),
                                   expected[row["stratum"]], places=4)
        # unjudged rows carry empty stratum/weight in legacy uniform mode
        gold2 = self.root / "uniform.tsv"
        with contextlib.redirect_stdout(io.StringIO()):
            qa_calibrate.make_sample(self.cfg, 4, seed=3, out_path=gold2)
        for row in read_tsv(gold2):
            self.assertEqual(row["stratum"], "")
            self.assertEqual(row["weight"], "")

    def test_stale_prompt_sha_rows_count_as_unjudged(self):
        stale = self.root / "stale.jsonl"
        write_judgements(stale, self.rows, self.verdicts, "deadbeef")
        records = [json.loads(line) for line in
                   stale.read_text(encoding="utf-8").splitlines() if line]
        for record in records:
            record.pop("prompt_sha")
        records.append(dict(records[0], key="another-key", prompt_sha=""))
        stale.write_text("\n".join(json.dumps(item, ensure_ascii=False)
                                   for item in records) + "\n", encoding="utf-8")
        gold = self.root / "stale.tsv"
        with contextlib.redirect_stdout(io.StringIO()):
            qa_calibrate.make_sample(
                self.cfg, 100, seed=3, out_path=gold,
                judgements_path=stale, strata={"major": 3})
        self.assertEqual(read_tsv(gold), [])
        with contextlib.redirect_stdout(io.StringIO()):
            qa_calibrate.make_sample(
                self.cfg, 100, seed=3, out_path=gold, force=True,
                judgements_path=stale, strata={"unjudged": 5})
        table = read_tsv(gold)
        self.assertEqual(len(table), 5)
        for row in table:
            self.assertEqual(row["stratum"], "unjudged")
            self.assertEqual(row["judge_verdict"], "")
            self.assertAlmostEqual(float(row["weight"]), 30 / 5, places=4)
        # --allow-stale restores the old behaviour
        gold2 = self.root / "allow.tsv"
        with contextlib.redirect_stdout(io.StringIO()):
            qa_calibrate.make_sample(
                self.cfg, 100, seed=3, out_path=gold2,
                judgements_path=stale, strata={"major": 3}, allow_stale=True)
        table = read_tsv(gold2)
        self.assertEqual(len(table), 3)
        self.assertTrue(all(self.verdicts[r["key"]] == "major" for r in table))

    def test_cmd_accepts_strata_without_make_sample(self):
        gold = self.root / "cmd.tsv"
        args = args_namespace(
            strata="major=2,ok=3", out=str(gold),
            judgements=str(self.judgements), seed=4)
        with contextlib.redirect_stdout(io.StringIO()):
            returned = qa_calibrate.cmd_qa_calibrate(self.cfg, args)
        self.assertEqual(returned, gold)
        table = read_tsv(gold)
        self.assertEqual(len(table), 5)
        self.assertEqual(sorted(r["stratum"] for r in table),
                         ["major", "major", "ok", "ok", "ok"])
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stdout(io.StringIO()):
                qa_calibrate.cmd_qa_calibrate(
                    self.cfg, args_namespace(strata="major=x"))


class WeightedMetricTests(unittest.TestCase):
    def write(self, path, rows):
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=list(qa_calibrate.TSV_COLUMNS),
                                delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        path.write_text(output.getvalue(), encoding="utf-8")

    def weighted_rows(self):
        rows = []
        for index in range(8):
            rows.append(dict(gold_row("ok%d" % index, "ok", "ok"),
                             stratum="ok", weight="30.000000"))
        for index in range(2):
            rows.append(dict(gold_row("fn%d" % index, "major", "ok"),
                             stratum="ok", weight="30.000000"))
        for index in range(5):
            rows.append(dict(gold_row("tp%d" % index, "major", "major"),
                             stratum="major", weight="10.000000"))
        for index in range(5):
            rows.append(dict(gold_row("fp%d" % index, "ok", "major"),
                             stratum="major", weight="10.000000"))
        return rows

    def test_weighted_confusion_and_strata_breakdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            gold = Path(tmp) / "gold.tsv"
            self.write(gold, self.weighted_rows())
            stats = qa_calibrate.evaluate_gold(gold)
            self.assertEqual(stats["labeled"], 20)
            self.assertEqual(stats["confusion"]["ok"]["major"], 5)
            weighted = stats["weighted"]
            self.assertTrue(weighted["applied"])
            self.assertAlmostEqual(weighted["confusion"]["ok"]["ok"], 240.0)
            self.assertAlmostEqual(weighted["confusion"]["ok"]["major"], 50.0)
            self.assertAlmostEqual(weighted["confusion"]["major"]["ok"], 60.0)
            self.assertAlmostEqual(weighted["confusion"]["major"]["major"], 50.0)
            self.assertAlmostEqual(weighted["major_binary"]["precision"], 0.5)
            self.assertAlmostEqual(weighted["major_binary"]["recall"], 50 / 110)
            self.assertAlmostEqual(weighted["agreement"]["compared"], 400.0)
            self.assertAlmostEqual(weighted["agreement"]["pairs_equal"], 290.0)
            self.assertAlmostEqual(weighted["per_class"]["ok"]["precision"],
                                   240 / 300)
            strata = stats["strata"]
            self.assertEqual(set(strata), {"ok", "major"})
            self.assertEqual(strata["ok"]["sampled"], 10)
            self.assertEqual(strata["ok"]["labeled"], 10)
            self.assertEqual(strata["ok"]["human"]["major"], 2)
            self.assertAlmostEqual(strata["ok"]["major_share"], 0.2)
            self.assertAlmostEqual(strata["ok"]["weight"], 30.0)
            self.assertEqual(strata["major"]["human"]["major"], 5)
            self.assertAlmostEqual(strata["major"]["major_share"], 0.5)
            self.assertAlmostEqual(strata["major"]["weight"], 10.0)
            text = qa_calibrate.format_report(stats)
            self.assertIn("\u0417\u0432\u0430\u0436\u0435\u043d\u043e", text)
            self.assertIn("major_share", text)

    def test_unweighted_tsv_has_no_weighted_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            gold = Path(tmp) / "gold.tsv"
            self.write(gold, [dict(gold_row("k%d" % i, "major", "major"),
                                   stratum="", weight="") for i in range(3)])
            stats = qa_calibrate.evaluate_gold(gold)
            self.assertFalse(stats["weighted"]["applied"])
            self.assertAlmostEqual(stats["weighted"]["confusion"]["major"]["major"], 3.0)
            self.assertEqual(stats["strata"], {})


class CliTests(unittest.TestCase):
    def test_qa_calibrate_registered_in_commands(self):
        self.assertIn("qa-calibrate", P.COMMANDS)

    def test_help_mentions_qa_calibrate(self):
        env = dict(os.environ, PYTHONIOENCODING="cp1251")
        completed = subprocess.run(
            [sys.executable, "-b", "pipeline.py", "--help"], cwd=str(ROOT),
            capture_output=True, timeout=30, env=env)
        self.assertEqual(completed.returncode, 0,
                         completed.stderr.decode("utf-8", "replace"))
        self.assertIn("qa-calibrate", completed.stdout.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()
