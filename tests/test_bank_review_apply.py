"""GPU-free tests: tools/bank_review_apply.py (застосування вичитки банку)."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import bank_review_apply as B

SCRIPT = (
    'translate ukrainian start:\n\n'
    '    # e "Please leave the room"\n'
    '    e "Будь ласка, залиш кімнату"\n\n'
    '    # S "*{i}giggles*"\n'
    '    S "*{i}хихикає*"\n\n'
    '    # e "Hello again"\n'
    '    e "Привіт ще раз"\n'
)
DUP_SCRIPT = (
    'translate ukrainian start:\n\n'
    '    # e "Same line twice"\n'
    '    e "Однаковий рядок двічі"\n\n'
    'translate ukrainian second:\n\n'
    '    # e "Same line twice"\n'
    '    e "Однаковий рядок двічі"\n'
)


def make_profile(tmp, script=SCRIPT, bank=True):
    """Minimal profile with a filled-in tl file, glossary and config.json."""
    root = Path(tmp)
    tl = root / "game/tl/ukrainian"
    tl.mkdir(parents=True)
    (tl / "script.rpy").write_text(script, encoding="utf-8")
    glossary = root / "glossary.json"
    glossary.write_text(json.dumps({"speaker_gender": {"m": ["e"], "f": ["S"]}}),
                        encoding="utf-8")
    config = {
        "workspace": str(root),
        "cache": str(root / "cache" / "translations.jsonl"),
        "glossary": str(glossary),
        "build_dir": str(root / "build"),
        "llm": {"base_url": "http://localhost/v1", "model": "m"},
    }
    if bank:
        config["translation_bank"] = str(root / "bank.jsonl")
    config_path = root / "config.json"
    config_path.write_text(json.dumps(config, ensure_ascii=False),
                           encoding="utf-8")
    from renpy_tl.common import load_config
    return load_config(config_path), root


def verdict(rid="00001", en="Please leave the room", uk="Залиш кімнату.",
            gender="m", vtype="помилка"):
    return {"id": rid, "en": en, "uk": uk, "gender": gender, "type": vtype}


def run_main(tmp, verdicts, extra=(), script=SCRIPT, bank=True):
    """Write a review JSONL and call B.main; return (exit_code, stdout).

    Reuses an already created profile in tmp so repeated calls simulate
    consecutive runs over the same workspace.
    """
    if (Path(tmp) / "config.json").is_file():
        from renpy_tl.common import load_config
        cfg = load_config(Path(tmp) / "config.json")
        root = Path(tmp)
    else:
        cfg, root = make_profile(tmp, script=script, bank=bank)
    review = Path(tmp) / "review.jsonl"
    review.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n"
                              for row in verdicts), encoding="utf-8")
    argv = ["--review", str(review), "--config", str(root / "config.json"),
            "--tsv", str(Path(tmp) / "fix.tsv"),
            "--report", str(Path(tmp) / "report.tsv")] + list(extra)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = B.main(argv)
    return code, buf.getvalue(), cfg, root


class AcceptTests(unittest.TestCase):
    def test_accepts_error_and_suggestion_verdicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = [verdict(vtype="помилка"),
                    verdict(rid="00002", en="Hello again", uk="І знову привіт.",
                            vtype="пропозиція")]
            code, out, cfg, root = run_main(tmp, rows, ["--apply"])
            self.assertEqual(code, 0)
            tsv = Path(tmp) / "fix.tsv"
            self.assertTrue(tsv.is_file())
            import pipeline as P
            valid, rejected = P.collect_review_rows(cfg, str(tsv))
            self.assertEqual(rejected, 0)
            self.assertEqual([row["uk"] for row in valid],
                             ["Залиш кімнату.", "І знову привіт."])
            self.assertIn("accepted 2 (рядків 2)", out)

    def test_tsv_columns_file_key_en_uk(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_main(tmp, [verdict()])
            header = Path(tmp, "fix.tsv").read_text(encoding="utf-8") \
                .splitlines()[0]
            self.assertEqual(header.split("\t"),
                             ["file", "key", "en", "uk"])

    def test_duplicate_tl_lines_produce_two_tsv_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_main(tmp, [verdict(en="Same line twice",
                                   uk="Однаковий рядок (оновлено).")],
                     script=DUP_SCRIPT)
            lines = Path(tmp, "fix.tsv").read_text(encoding="utf-8") \
                .splitlines()
            self.assertEqual(len(lines), 3)  # header + 2 rows
            keys = [line.split("\t")[1] for line in lines[1:]]
            self.assertEqual(len(set(keys)), 2)
            self.assertEqual(keys[0].split(":")[0], "start")
            self.assertEqual(keys[1].split(":")[0], "second")


class SkipRejectTests(unittest.TestCase):
    def test_unknown_type_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = [verdict(vtype="ok"), verdict(rid="00002", vtype=None)]
            _code, out, _cfg, _root = run_main(tmp, rows)
            self.assertIn("skipped 2", out)
            self.assertIn("type:ok", out)

    def test_empty_uk_and_missing_en_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = [verdict(uk="   "), verdict(rid="00002", en="")]
            _code, out, _cfg, _root = run_main(tmp, rows)
            self.assertIn("rejected 2", out)
            self.assertIn("no_uk", out)
            self.assertIn("no_en", out)

    def test_no_tl_line_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            _code, out, _cfg, _root = run_main(
                tmp, [verdict(en="Line not in the game")])
            self.assertIn("rejected 1", out)
            self.assertIn("no_tl_line", out)

    def test_hard_errors_reject_verdict(self):
        # The model adds a closing tag the source does not have.
        with tempfile.TemporaryDirectory() as tmp:
            rows = [verdict(en="*{i}giggles*", uk="*{i}хихикає{/i}*",
                            gender="f", vtype="пропозиція"),
                    verdict(rid="00002")]
            _code, out, _cfg, _root = run_main(tmp, rows)
            self.assertIn("rejected 1", out)
            self.assertIn("hard_errors", out)
            self.assertIn("теги", out)
            # No TSV row was written for the rejected verdict; the TSV holds
            # only the accepted one.
            text = Path(tmp, "fix.tsv").read_text(encoding="utf-8")
            lines = text.splitlines()
            self.assertEqual(len(lines), 2)  # header + 1 accepted row
            self.assertIn("Залиш кімнату.", lines[1])
            self.assertNotIn("хихикає{/i}", text)

    def test_unchanged_verdict_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            _code, out, _cfg, _root = run_main(
                tmp, [verdict(uk="Будь ласка, залиш кімнату")])
            self.assertIn("skipped 1", out)
            self.assertIn("unchanged", out)


class DryRunTests(unittest.TestCase):
    def test_dry_run_writes_no_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root = make_profile(tmp)
            review = Path(tmp) / "review.jsonl"
            review.write_text(json.dumps(verdict(), ensure_ascii=False) + "\n",
                              encoding="utf-8")
            argv = ["--review", str(review), "--config", str(root / "config.json"),
                    "--tsv", str(Path(tmp) / "fix.tsv"),
                    "--report", str(Path(tmp) / "report.tsv"), "--dry-run"]
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                B.main(argv)
            self.assertIn("accepted 1", buf.getvalue())
            self.assertFalse(Path(tmp, "fix.tsv").exists())
            self.assertFalse(Path(tmp, "report.tsv").exists())


class ApplyAndBankTests(unittest.TestCase):
    def test_apply_updates_manual_and_tl(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, cfg, root = run_main(
                tmp, [verdict()], ["--apply"])
            self.assertEqual(code, 0)
            manual = Path(tmp) / "cache" / "manual.jsonl"
            self.assertTrue(manual.is_file())
            rows = [json.loads(line) for line in
                    manual.read_text(encoding="utf-8").splitlines() if line]
            self.assertEqual([row["uk"] for row in rows], ["Залиш кімнату."])
            script = (root / "game/tl/ukrainian/script.rpy").read_text(
                encoding="utf-8")
            self.assertIn("Залиш кімнату.", script)
            self.assertIn("import-review: imported=1 rejected=0", out)

    def test_without_apply_nothing_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_main(tmp, [verdict()])
            script = Path(tmp, "game/tl/ukrainian/script.rpy").read_text(
                encoding="utf-8")
            self.assertIn("Будь ласка, залиш кімнату", script)
            self.assertNotIn("Залиш кімнату.", script)
            self.assertFalse(Path(tmp, "cache", "manual.jsonl").exists())

    def test_update_bank_picks_new_values_then_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            bank = Path(tmp, "bank.jsonl")
            bank.write_text(json.dumps(
                {"en": "Please leave the room", "uk": "Старе значення",
                 "gender": "m"}, ensure_ascii=False) + "\n", encoding="utf-8")
            code, out, cfg, root = run_main(tmp, [verdict()],
                                            ["--apply", "--update-bank"])
            self.assertEqual(code, 0)
            self.assertIn("оновлено 1", out)
            rows = [json.loads(line) for line in
                    bank.read_text(encoding="utf-8").splitlines() if line]
            by_en = {row["en"]: row for row in rows}
            self.assertEqual(by_en["Please leave the room"]["uk"],
                             "Залиш кімнату.")
            # Repeat: every verdict is now unchanged; bank stays the same.
            before = bank.read_bytes()
            _code, out2, _cfg2, _root = run_main(
                tmp, [verdict()], ["--apply", "--update-bank"])
            self.assertIn("skipped 1", out2)
            self.assertIn("unchanged", out2)
            self.assertEqual(bank.read_bytes(), before)

    def test_report_statuses_and_reasons(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = [verdict(),
                    verdict(rid="00002", vtype="ok"),
                    verdict(rid="00003", en="*{i}giggles*",
                            uk="*{i}хихикає{/i}*", gender="f"),
                    verdict(rid="00004", en="Absent line"),
                    verdict(rid="00005", uk="")]
            run_main(tmp, rows)
            report = Path(tmp, "report.tsv").read_text(encoding="utf-8") \
                .splitlines()
            header = report[0].split("\t")
            self.assertEqual(header, ["id", "en", "type", "status", "reason",
                                      "rows"])
            data = [dict(zip(header, line.split("\t")))
                    for line in report[1:]]
            by_id = {row["id"]: row for row in data}
            self.assertEqual(by_id["00001"]["status"], "accepted")
            self.assertEqual(by_id["00001"]["rows"], "1")
            self.assertEqual(by_id["00002"]["status"], "skipped")
            self.assertEqual(by_id["00002"]["reason"], "type:ok")
            self.assertEqual(by_id["00003"]["status"], "rejected")
            self.assertIn("hard_errors", by_id["00003"]["reason"])
            self.assertEqual(by_id["00004"]["status"], "rejected")
            self.assertEqual(by_id["00004"]["reason"], "no_tl_line")
            self.assertEqual(by_id["00005"]["status"], "rejected")
            self.assertEqual(by_id["00005"]["reason"], "no_uk")


class ArgTests(unittest.TestCase):
    def test_profile_and_config_are_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            review = Path(tmp, "review.jsonl")
            review.write_text("", encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit):
                B.main(["--review", str(review)])


if __name__ == "__main__":
    unittest.main()
