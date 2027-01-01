"""GPU-free tests: фільтр банку за кількістю слів/opener-початком."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P

SHORT_EN = "Oh no"
SHORT_UK = "Ой ні"
LONG_EN = ("This is a very long story line that keeps going well beyond "
           "eight words")
LONG_UK = ("Це дуже довга сюжетна репліка, яка продовжується далеко за "
           "вісім слів")
OPENER_EN = "Now tell me exactly what happened here with your brother"
OPENER_UK = "Розкажи мені, що тут насправді сталося з твоїм братом"
OPENER_TOO_LONG_EN = OPENER_EN + " and his friends again today"
OFFICIAL_EN = "Official long ui text that is definitely much longer than eight words"
OFFICIAL_UK = "Офіційний довгий рядок інтерфейсу, який точно перевищує вісім слів"

SCRIPT = (
    'translate ukrainian start:\n\n'
    '    # e "%s"\n    e "%s"\n\n'
    '    # e "%s"\n    e "%s"\n\n'
    '    # e "%s"\n    e "%s"\n'
) % (SHORT_EN, SHORT_UK, LONG_EN, LONG_UK, OPENER_EN, OPENER_UK)


def make_profile(tmp, script=SCRIPT):
    root = Path(tmp)
    tl = root / "game/tl/ukrainian"
    tl.mkdir(parents=True)
    (tl / "script.rpy").write_text(script, encoding="utf-8")
    glossary = root / "glossary.json"
    glossary.write_text(json.dumps({"speaker_gender": {"m": ["e"]}}),
                        encoding="utf-8")
    cfg = {
        "workspace": root, "cache": root / "cache" / "translations.jsonl",
        "glossary": glossary, "build_dir": root / "build",
        "llm": {"base_url": "http://localhost/v1", "model": "m"},
    }
    return cfg, root


def enabled_cfg(cfg):
    cfg["translation_bank_filter"] = {"enabled": True}
    return cfg


def write_bank(path, rows):
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    Path(path).write_text(text, encoding="utf-8")


class WordCountTests(unittest.TestCase):
    def test_en_word_count_counts_latin_tokens_only(self):
        self.assertEqual(P.en_word_count(""), 0)
        self.assertEqual(P.en_word_count(None), 0)
        self.assertEqual(P.en_word_count("Oh no"), 2)
        self.assertEqual(P.en_word_count(LONG_EN), 14)

    def test_en_word_count_counts_placeholder_innings(self):
        # [persistent.da] contributes its latin tokens (measured on the bank).
        self.assertEqual(P.en_word_count("Visit [persistent.da] now"), 4)


class OpenerTests(unittest.TestCase):
    def test_starts_with_opener_matches_whole_token(self):
        openers = P.DEFAULT_BANK_OPENERS
        for text in ("Oh…", "Oh,", "Oh!", "Now you…", "Sure — …",
                     "okay, fine", "  Hello there", "LISTEN up"):
            self.assertTrue(P.starts_with_opener(text, openers), text)

    def test_starts_with_opener_rejects_lookalikes(self):
        openers = P.DEFAULT_BANK_OPENERS
        for text in ("Ohh", "Nowhere", "Know you", "Ohno", "", "привіт"):
            self.assertFalse(P.starts_with_opener(text, openers), text)

    def test_starts_with_opener_empty_list_never_matches(self):
        self.assertFalse(P.starts_with_opener("Oh no", ()))


class BankRowAllowedTests(unittest.TestCase):
    def setUp(self):
        self.settings = P.bank_filter_settings(
            {"translation_bank_filter": {"enabled": True}})

    def test_short_rows_pass_long_rows_fail(self):
        self.assertTrue(P.bank_row_allowed(SHORT_EN, self.settings))
        self.assertTrue(P.bank_row_allowed(OPENER_EN, self.settings))
        self.assertFalse(P.bank_row_allowed(LONG_EN, self.settings))

    def test_opener_window_is_opener_max_words(self):
        self.assertTrue(P.bank_row_allowed(OPENER_EN, self.settings))  # 10
        self.assertFalse(P.bank_row_allowed(OPENER_TOO_LONG_EN,
                                            self.settings))            # 15

    def test_official_keys_are_never_filtered(self):
        keys = frozenset({P.bank_key(LONG_EN)})
        self.assertTrue(P.bank_row_allowed(LONG_EN, self.settings, keys))
        self.assertTrue(P.bank_row_allowed(OPENER_TOO_LONG_EN,
                                           self.settings,
                                           frozenset({P.bank_key(
                                               OPENER_TOO_LONG_EN)})))

    def test_empty_openers_disable_the_opener_rule(self):
        settings = dict(self.settings, openers=())
        self.assertFalse(P.bank_row_allowed(OPENER_EN, settings))
        self.assertTrue(P.bank_row_allowed(SHORT_EN, settings))


class BankFilterSettingsTests(unittest.TestCase):
    def test_missing_or_disabled_returns_none(self):
        self.assertIsNone(P.bank_filter_settings({}))
        self.assertIsNone(P.bank_filter_settings(
            {"translation_bank_filter": {}}))
        self.assertIsNone(P.bank_filter_settings(
            {"translation_bank_filter": {"enabled": False}}))
        self.assertIsNone(P.bank_filter_settings(
            {"translation_bank_filter": True}))

    def test_defaults_and_invalid_values(self):
        settings = P.bank_filter_settings(
            {"translation_bank_filter": {"enabled": True}})
        self.assertEqual(settings["max_words"], 8)
        self.assertEqual(settings["opener_max_words"], 14)
        self.assertEqual(settings["openers"], P.DEFAULT_BANK_OPENERS)
        settings = P.bank_filter_settings(
            {"translation_bank_filter": {"enabled": True,
                                         "max_words": "x",
                                         "opener_max_words": None}})
        self.assertEqual(settings["max_words"], 8)
        self.assertEqual(settings["opener_max_words"], 14)

    def test_openers_string_and_list_are_normalized(self):
        settings = P.bank_filter_settings(
            {"translation_bank_filter": {"enabled": True,
                                         "openers": "Oh, Now"}})
        self.assertEqual(settings["openers"], ("oh", "now"))
        settings = P.bank_filter_settings(
            {"translation_bank_filter": {"enabled": True,
                                         "openers": ["OH", " now "]}})
        self.assertEqual(settings["openers"], ("oh", "now"))
        settings = P.bank_filter_settings(
            {"translation_bank_filter": {"enabled": True, "openers": []}})
        self.assertEqual(settings["openers"], ())


class OfficialKeysTests(unittest.TestCase):
    def test_missing_file_yields_empty_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "bank.jsonl"
            self.assertEqual(P.official_bank_keys(target), frozenset())

    def test_keys_file_is_read_next_to_the_bank(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "bank.jsonl"
            write_bank(target, [{"en": LONG_EN, "uk": LONG_UK, "gender": ""}])
            target.with_name("renpy_ui_bank_keys.txt").write_text(
                P.bank_key(LONG_EN) + "\n", encoding="utf-8")
            keys = P.official_bank_keys(target)
            self.assertEqual(keys, frozenset({P.bank_key(LONG_EN)}))


class SyncBankFilterTests(unittest.TestCase):
    def _bank(self, tmp):
        cfg, root = make_profile(tmp)
        return cfg, Path(tmp) / "bank.jsonl"

    def test_enabled_filter_skips_long_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, target = self._bank(tmp)
            enabled_cfg(cfg)
            stats = P.sync_bank(cfg, target)
            self.assertEqual(stats["added"], 2)          # short + opener
            self.assertEqual(stats["skipped_filter"], 1)  # long
            rows = P.load_bank(target)
            self.assertEqual(sorted(row["en"] for row in rows),
                             sorted([SHORT_EN, OPENER_EN]))

    def test_disabled_filter_keeps_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, target = self._bank(tmp)
            stats = P.sync_bank(cfg, target)
            self.assertEqual(stats["added"], 3)
            self.assertEqual(stats["skipped_filter"], 0)
            self.assertEqual(len(P.load_bank(target)), 3)

    def test_existing_official_long_row_survives_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, target = self._bank(tmp)
            enabled_cfg(cfg)
            write_bank(target, [{"en": OFFICIAL_EN, "uk": OFFICIAL_UK,
                                 "gender": ""}])
            target.with_name("renpy_ui_bank_keys.txt").write_text(
                P.bank_key(OFFICIAL_EN) + "\n", encoding="utf-8")
            stats = P.sync_bank(cfg, target)
            self.assertEqual(stats["added"], 2)   # short + opener
            self.assertEqual(stats["skipped_filter"], 1)
            rows = P.load_bank(target)
            self.assertIn(OFFICIAL_EN, [row["en"] for row in rows])


class PruneBankTests(unittest.TestCase):
    def _bank_rows(self):
        return [
            {"en": SHORT_EN, "uk": SHORT_UK, "gender": "m"},
            {"en": LONG_EN, "uk": LONG_UK, "gender": "f"},
            {"en": OPENER_EN, "uk": OPENER_UK, "gender": "m"},
            {"en": OPENER_TOO_LONG_EN, "uk": "Ще довший opener-варіант",
             "gender": ""},
            {"en": OFFICIAL_EN, "uk": OFFICIAL_UK, "gender": ""},
        ]

    def test_prune_removes_long_keeps_official_short_opener(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _root = make_profile(tmp)
            enabled_cfg(cfg)
            target = Path(tmp) / "bank.jsonl"
            write_bank(target, self._bank_rows())
            target.with_name("renpy_ui_bank_keys.txt").write_text(
                P.bank_key(OFFICIAL_EN) + "\n", encoding="utf-8")
            report = Path(tmp) / "pruned.tsv"
            stats = P.prune_bank(cfg, target, report=report)
            self.assertEqual(stats["kept"], 3)
            self.assertEqual(stats["removed"], 2)
            self.assertEqual(stats["kept_official"], 1)
            self.assertEqual(stats["kept_short"], 1)
            self.assertEqual(stats["kept_opener"], 1)
            rows = P.load_bank(target)
            self.assertEqual(sorted(row["en"] for row in rows),
                             sorted([SHORT_EN, OPENER_EN, OFFICIAL_EN]))
            lines = report.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "en\tuk\tgender\twords\treason")
            self.assertEqual(len(lines), 3)
            self.assertIn("довгий рядок", lines[1])
            self.assertIn("\t14\t", lines[1] + "\t")  # LONG_EN has 14 words

    def test_prune_without_filter_dies(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _root = make_profile(tmp)
            target = Path(tmp) / "bank.jsonl"
            write_bank(target, self._bank_rows())
            with self.assertRaises(SystemExit):
                P.prune_bank(cfg, target)

    def test_prune_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _root = make_profile(tmp)
            enabled_cfg(cfg)
            target = Path(tmp) / "bank.jsonl"
            write_bank(target, self._bank_rows())
            report = Path(tmp) / "pruned.tsv"
            first = P.prune_bank(cfg, target, report=report)
            snapshot = target.read_bytes()
            report_snapshot = report.read_bytes()
            second = P.prune_bank(cfg, target, report=report)
            self.assertEqual(second["removed"], 0)
            self.assertEqual(second["kept"], first["kept"])
            self.assertEqual(target.read_bytes(), snapshot)
            # The second report holds only removed rows — there are none.
            self.assertEqual(report.read_bytes(),
                             b"en\tuk\tgender\twords\treason\n")
            self.assertNotEqual(report_snapshot, report.read_bytes())

    def test_prune_output_format_utf8_lf_sorted_gender(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _root = make_profile(tmp)
            enabled_cfg(cfg)
            target = Path(tmp) / "bank.jsonl"
            write_bank(target, self._bank_rows())
            P.prune_bank(cfg, target)
            raw = target.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", raw)
            rows = [json.loads(line.decode("utf-8"))
                    for line in raw.splitlines()]
            self.assertEqual(rows,
                             sorted(rows, key=lambda row: (row["en"],
                                                           row["uk"])))
            short = next(row for row in rows if row["en"] == SHORT_EN)
            self.assertEqual(short["gender"], "m")


class CmdBankFilterTests(unittest.TestCase):
    def test_update_line_reports_filter_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root = make_profile(tmp)
            target = Path(tmp) / "bank.jsonl"
            cfg["translation_bank"] = target
            enabled_cfg(cfg)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_bank(cfg, SimpleNamespace(out=None, update=True,
                                                prune=False, report=None))
            self.assertIn(", фільтр 1", output.getvalue())

    def test_update_line_unchanged_when_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root = make_profile(tmp)
            target = Path(tmp) / "bank.jsonl"
            cfg["translation_bank"] = target
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_bank(cfg, SimpleNamespace(out=None, update=True,
                                                prune=False, report=None))
            printed = output.getvalue()
            self.assertIn("пропущено (власні назви) 0", printed)
            self.assertNotIn("фільтр", printed)

    def test_prune_flag_prints_counters(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root = make_profile(tmp)
            enabled_cfg(cfg)
            target = Path(tmp) / "bank.jsonl"
            cfg["translation_bank"] = target
            write_bank(target, [{"en": LONG_EN, "uk": LONG_UK, "gender": "f"},
                                {"en": SHORT_EN, "uk": SHORT_UK,
                                 "gender": "m"}])
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_bank(cfg, SimpleNamespace(out=None, update=False,
                                                prune=True, report=None))
            printed = output.getvalue()
            self.assertIn("bank: prune: залишено 1 (офіційних 0, "
                          "коротких 1, opener 0), видалено 1", printed)


if __name__ == "__main__":
    unittest.main()