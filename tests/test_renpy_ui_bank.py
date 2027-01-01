"""GPU-free tests: tools/renpy_ui_bank.py (засівання банку з UI Ren'Py)."""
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

import renpy_ui_bank as R

STRINGS_RPY = '''translate ukrainian strings:

    old "Start"
    new "Початок"

    old "bar"
    new "bar"

    old "Hello, Zaton"
    new "Привіт, Затоне"

    old "Save game"
    new "Зберегти гро"

    old "Save game"
    new "Зберігати гу"
'''

DIALOG_RPY = '''translate ukrainian start:

    # e "Open the door"
    e "Відчинь двері"

    # e "Please leave the room"
    e "Будь ласка, залиш кімнату"
'''

TUTORIAL_DUP = DIALOG_RPY + '''
translate ukrainian strings:

    old "Save game"
    new "Зберігати гу (тутор)"
'''


def make_src(tmp, launcher=STRINGS_RPY, tutorial=DIALOG_RPY):
    root = Path(tmp)
    lat = root / "src" / "launcher" / "game" / "tl" / "ukrainian"
    lat.mkdir(parents=True)
    (lat / "common.rpy").write_text(launcher, encoding="utf-8")
    tut = root / "src" / "tutorial" / "game" / "tl" / "ukrainian"
    tut.mkdir(parents=True)
    (tut / "basetutor.rpy").write_text(tutorial, encoding="utf-8")
    return root / "src"


def make_config(tmp, bank="bank.jsonl", genders=None, with_bank_key=True):
    root = Path(tmp)
    cfg = {}
    if with_bank_key:
        cfg["translation_bank"] = bank
    if genders is not None:
        (root / "glossary.json").write_text(
            json.dumps({"speaker_gender": genders}), encoding="utf-8")
        cfg["glossary"] = "glossary.json"
    cfg_path = root / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path


def run_main(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = R.main(argv)
    return code, buf.getvalue()


def read_rows(path):
    return [json.loads(line.decode("utf-8"))
            for line in Path(path).read_bytes().splitlines()]


class ParsingTests(unittest.TestCase):
    def test_parses_strings_and_dialog_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp)
            bank = Path(tmp) / "bank.jsonl"
            run_main(["--src", str(src), "--config", str(cfg)])
            rows = read_rows(bank)
            by_en = {row["en"]: row for row in rows}
            self.assertEqual(by_en["Start"],
                             {"en": "Start", "uk": "Початок", "gender": ""})
            self.assertEqual(by_en["Open the door"],
                             {"en": "Open the door", "uk": "Відчинь двері",
                              "gender": ""})
            # "bar"->"bar" (no cyrillic) and "Hello, Zaton" (proper name) are out.
            self.assertNotIn("bar", by_en)
            self.assertNotIn("Hello, Zaton", by_en)

    def test_proper_names_skipped_and_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp)
            bank = Path(tmp) / "bank.jsonl"
            report = Path(tmp) / "report.tsv"
            code, out = run_main(["--src", str(src), "--config", str(cfg),
                                  "--report", str(report)])
            self.assertEqual(code, 0)
            rows = read_rows(bank)
            self.assertNotIn("Hello, Zaton", [row["en"] for row in rows])
            lines = report.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "reason\tfile\ten\tuk")
            proper = [line for line in lines if line.startswith("proper_name\t")]
            self.assertEqual(len(proper), 1)
            self.assertIn("Hello, Zaton", proper[0])
            self.assertIn("власні назви 1", out)

    def test_no_cyrillic_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp)
            bank = Path(tmp) / "bank.jsonl"
            report = Path(tmp) / "report.tsv"
            _code, out = run_main(["--src", str(src), "--config", str(cfg),
                                   "--report", str(report)])
            rows = read_rows(bank)
            self.assertNotIn("bar", [row["en"] for row in rows])
            lines = report.read_text(encoding="utf-8").splitlines()
            nocyr = [line for line in lines if line.startswith("no_cyrillic\t")]
            self.assertEqual(len(nocyr), 1)
            self.assertIn("\tbar\tbar", nocyr[0])
            self.assertIn("без кирилиці 1", out)

    def test_duplicate_conflict_first_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp)
            bank = Path(tmp) / "bank.jsonl"
            report = Path(tmp) / "report.tsv"
            _code, out = run_main(["--src", str(src), "--config", str(cfg),
                                   "--report", str(report)])
            rows = read_rows(bank)
            by_en = {row["en"]: row for row in rows}
            self.assertEqual(by_en["Save game"]["uk"], "Зберегти гро")
            lines = report.read_text(encoding="utf-8").splitlines()
            conflicts = [line for line in lines if line.startswith("conflict\t")]
            self.assertEqual(len(conflicts), 2)
            # Accepted variant first, rejected second.
            self.assertIn("Зберегти гро", conflicts[0])
            self.assertIn("Зберігати гу", conflicts[1])
            self.assertIn("конфліктів 1", out)

    def test_launcher_order_wins_over_tutorial(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp, tutorial=TUTORIAL_DUP)
            cfg = make_config(tmp)
            bank = Path(tmp) / "bank.jsonl"
            run_main(["--src", str(src), "--config", str(cfg)])
            rows = read_rows(bank)
            by_en = {row["en"]: row for row in rows}
            # Both files carry "Save game"; the launcher file comes first.
            self.assertEqual(by_en["Save game"]["uk"], "Зберегти гро")
            self.assertNotIn("Зберігати гу (тутор)",
                             [row["uk"] for row in rows])


class GenderTests(unittest.TestCase):
    def test_gender_from_glossary_and_ui_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp, genders={"m": ["e"], "f": ["narrator"]})
            bank = Path(tmp) / "bank.jsonl"
            run_main(["--src", str(src), "--config", str(cfg)])
            rows = read_rows(bank)
            by_en = {row["en"]: row for row in rows}
            self.assertEqual(by_en["Open the door"]["gender"], "m")
            # UI strings never get a gender.
            self.assertEqual(by_en["Start"]["gender"], "")


class MergeTests(unittest.TestCase):
    def test_existing_bank_rows_have_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp)
            bank = Path(tmp) / "bank.jsonl"
            bank.write_text(json.dumps(
                {"en": "Start", "uk": "Старт", "gender": ""},
                ensure_ascii=False) + "\n", encoding="utf-8")
            _code, out = run_main(["--src", str(src), "--config", str(cfg)])
            rows = read_rows(bank)
            by_en = {row["en"]: row for row in rows}
            self.assertEqual(by_en["Start"]["uk"], "Старт")
            self.assertIn("вже було 1 (без змін 0)", out)
            # added counts only the three genuinely new keys.
            self.assertIn("додано 3", out)

    def test_idempotent_second_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp)
            bank = Path(tmp) / "bank.jsonl"
            run_main(["--src", str(src), "--config", str(cfg)])
            first = bank.read_bytes()
            _code, out = run_main(["--src", str(src), "--config", str(cfg)])
            self.assertIn("додано 0", out)
            self.assertIn("без змін 4", out)
            self.assertEqual(bank.read_bytes(), first)

    def test_format_utf8_lf_sorted(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp)
            bank = Path(tmp) / "bank.jsonl"
            run_main(["--src", str(src), "--config", str(cfg)])
            raw = bank.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", raw)
            rows = [json.loads(line.decode("utf-8")) for line in raw.splitlines()]
            self.assertEqual(
                rows, sorted(rows, key=lambda row: (row["en"], row["uk"])))

    def test_sync_bank_keeps_imported_rows(self):
        import pipeline as P
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = make_src(tmp)
            cfg_path = make_config(tmp)
            bank = root / "bank.jsonl"
            run_main(["--src", str(src), "--config", str(cfg_path)])
            imported = read_rows(bank)
            # A profile whose tl carries nothing related must not drop imports.
            game = root / "game" / "tl" / "ukrainian"
            game.mkdir(parents=True)
            (game / "script.rpy").write_text(
                'translate ukrainian strings:\n\n    old "Other"\n    new "Інше"\n',
                encoding="utf-8")
            glossary = root / "glossary.json"
            glossary.write_text("{}", encoding="utf-8")
            profile_cfg = {
                "workspace": root, "cache": root / "cache" / "translations.jsonl",
                "glossary": glossary, "build_dir": root / "build",
                "llm": {"base_url": "http://localhost/v1", "model": "m"},
            }
            stats = P.sync_bank(profile_cfg, bank)
            self.assertEqual(stats["added"], 1)
            after = read_rows(bank)
            self.assertEqual(len(after), len(imported) + 1)
            for row in imported:
                self.assertIn(row, after)


class CliTests(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp)
            bank = Path(tmp) / "bank.jsonl"
            report = Path(tmp) / "report.tsv"
            code, out = run_main(["--src", str(src), "--config", str(cfg),
                                  "--out", str(bank), "--report", str(report),
                                  "--dry-run"])
            self.assertEqual(code, 0)
            self.assertIn("додано 4", out)
            self.assertFalse(bank.exists())
            self.assertFalse(report.exists())

    def test_missing_translation_bank_dies(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = make_src(tmp)
            cfg = make_config(tmp, with_bank_key=False)
            with self.assertRaises(SystemExit):
                run_main(["--src", str(src), "--config", str(cfg)])

    def test_missing_source_dir_dies(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(tmp)
            with self.assertRaises(SystemExit):
                run_main(["--src", str(Path(tmp) / "absent"),
                          "--config", str(cfg)])


if __name__ == "__main__":
    unittest.main()