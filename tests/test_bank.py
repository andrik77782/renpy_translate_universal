"""GPU-free tests: спільний банк перекладів (renpy_tl/bank.py + інтеграція)."""
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P

SCRIPT = (
    'translate ukrainian start:\n\n'
    '    # e "Please leave the room"\n'
    '    e "Будь ласка, залиш кімнату"\n\n'
    '    # e "The room is quiet now"\n'
    '    e "Кімната тепер тиха"\n'
)


def make_profile(tmp, script=SCRIPT):
    """Minimal profile with a filled-in tl file and a glossary."""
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


def item_keys(root):
    script = root / "game/tl/ukrainian/script.rpy"
    return [item.key for item in P.parse(script.read_text(encoding="utf-8"))[1]]


class PathAndKeyTests(unittest.TestCase):
    def test_bank_path_disabled_when_missing_or_bool(self):
        self.assertIsNone(P.bank_path({}))
        self.assertIsNone(P.bank_path({"translation_bank": ""}))
        self.assertIsNone(P.bank_path({"translation_bank": True}))
        self.assertIsNone(P.bank_path({"translation_bank": False}))

    def test_bank_path_returns_configured_path(self):
        self.assertEqual(P.bank_path({"translation_bank": "shared/bank.jsonl"}),
                         Path("shared/bank.jsonl"))

    def test_bank_key_collapses_whitespace_and_strips(self):
        self.assertEqual(P.bank_key("  Hello   there \n"), "Hello there")
        self.assertEqual(P.bank_key("a\tb\tc"), "a b c")
        # Case is preserved; a literal backslash-n stays two characters.
        self.assertEqual(P.bank_key("Hello THERE"), "Hello THERE")
        self.assertEqual(P.bank_key("line1\\nline2"), "line1\\nline2")
        self.assertEqual(P.bank_key(None), "")


class ProperNameTests(unittest.TestCase):
    def test_capital_mid_sentence_is_a_name(self):
        self.assertTrue(P.has_proper_name("Hello, Zaton."))
        self.assertTrue(P.has_proper_name("Привіт, Затоне."))
        self.assertTrue(P.has_proper_name("Do not tell Zahra about it."))

    def test_sentence_initial_capital_is_not_a_name(self):
        self.assertFalse(P.has_proper_name("She is here."))
        self.assertFalse(P.has_proper_name("The room is quiet now."))

    def test_pronoun_whitelist_passes(self):
        self.assertFalse(P.has_proper_name("Yes, I know."))
        self.assertFalse(P.has_proper_name("Я знаю це."))
        self.assertFalse(P.has_proper_name("I'm fine, she says."))

    def test_dash_after_first_capital_counts(self):
        self.assertTrue(P.has_proper_name("Zeta — a city-state."))

    def test_markup_and_placeholders_are_cut(self):
        self.assertFalse(P.has_proper_name("{i}Hello{/i} there."))
        self.assertFalse(P.has_proper_name("Visit [persistent.da] now."))
        self.assertFalse(P.has_proper_name("*sigh* the room is quiet."))


class LoadBankTests(unittest.TestCase):
    def test_missing_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(P.load_bank(Path(tmp) / "absent.jsonl"), [])

    def test_broken_lines_and_bad_shapes_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bank.jsonl"
            good_rows = (
                json.dumps({"en": "Gender test", "uk": "ок", "gender": "x"})
                + "\n"
                + json.dumps({"en": "Hello", "uk": "Привіт", "gender": "m"})
                + "\n"
            )
            path.write_bytes(
                b'{"en": "", "uk": "x"}\n'        # empty en -> skipped
                b'{"en": "x", "uk": "   "}\n'     # blank uk -> skipped
                b'\xef\xbb\xbfnonsense\n'         # BOM + bad JSON -> skipped
                b'[1, 2, 3]\n'                    # non-dict -> skipped
                b'\xff\xfe broken utf8\n'         # bad UTF-8 -> skipped
                + good_rows.encode("utf-8"))
            rows = P.load_bank(path)
            # Invalid gender normalizes to ""; valid rows survive in order.
            self.assertEqual(rows, [
                {"en": "Gender test", "uk": "ок", "gender": ""},
                {"en": "Hello", "uk": "Привіт", "gender": "m"},
            ])


class ExactIndexTests(unittest.TestCase):
    def test_last_duplicate_wins(self):
        rows = [{"en": "Hello", "uk": "Старе", "gender": ""},
                {"en": "hello   there", "uk": "Привіт", "gender": "m"},
                {"en": "Hello", "uk": "Нове", "gender": "f"}]
        index = P.exact_index(rows)
        self.assertEqual(index["Hello"]["uk"], "Нове")
        self.assertEqual(index["hello there"]["uk"], "Привіт")
        self.assertEqual(index["Hello"]["gender"], "f")


FEWSHOT_ROWS = [
    {"en": "Please leave the room quickly",
     "uk": "Будь ласка, залиш кімнату швидко", "gender": "f"},
    {"en": "Leave your room now",
     "uk": "Залиш свою кімнату зараз", "gender": "m"},
    {"en": "Please leave the room quickly",
     "uk": "Дублікат не повинен бути обраний", "gender": ""},
]


class RetrieveTests(unittest.TestCase):
    def setUp(self):
        P._BANK_ROWS.clear()
        self.rows = FEWSHOT_ROWS
        self.index = P.build_token_index(self.rows)

    def test_token_index_skips_short_tokens_and_stopwords(self):
        index = P.build_token_index([{"en": "the abc your quickly"}])
        self.assertEqual(sorted(next(iter(index.values()))), [0])
        self.assertIn("quickly", index)
        self.assertNotIn("the", index)
        self.assertNotIn("your", index)
        self.assertNotIn("abc", index)

    def test_retrieve_scores_sorts_and_deduplicates(self):
        picked = P.retrieve(self.rows, self.index,
                            ["Please leave the room", "quickly please"],
                            k=3, min_score=2)
        # The en duplicate is collapsed; the top scorer comes first.
        self.assertEqual(len(picked), 2)
        self.assertEqual(picked[0]["uk"], "Будь ласка, залиш кімнату швидко")
        self.assertEqual(picked[1]["uk"], "Залиш свою кімнату зараз")

    def test_min_score_and_k_limits(self):
        # Only one shared token -> below the default threshold.
        self.assertEqual(P.retrieve(self.rows, self.index, ["quickly"],
                                    k=3, min_score=2), [])
        # Stopword-only query carries no tokens at all.
        self.assertEqual(P.retrieve(self.rows, self.index, ["the and you"],
                                    k=3, min_score=1), [])
        self.assertEqual(len(P.retrieve(self.rows, self.index,
                                        ["Please leave the room quickly"],
                                        k=1, min_score=1)), 1)
        self.assertEqual(P.retrieve(self.rows, self.index, ["x"], k=0), [])
        self.assertEqual(P.retrieve([], self.index, ["x"]), [])


class FewShotBlockTests(unittest.TestCase):
    def setUp(self):
        self.rows = FEWSHOT_ROWS
        self.index = P.build_token_index(self.rows)
        self.lines = ["Please leave the room", "quickly please"]

    def test_empty_and_disabled_return_blank(self):
        self.assertEqual(P.few_shot_block({}, [], self.index, self.lines), "")
        self.assertEqual(
            P.few_shot_block({"bank_few_shot": 0}, self.rows, self.index,
                             self.lines), "")
        self.assertEqual(
            P.few_shot_block({}, self.rows, self.index, ["zzz zzz"]), "")

    def test_block_contains_header_examples_and_gender(self):
        block = P.few_shot_block({}, self.rows, self.index, self.lines)
        self.assertTrue(block.startswith(P._FEWSHOT_HEADER))
        self.assertIn("EN: Please leave the room quickly", block)
        self.assertIn("UK: Будь ласка, залиш кімнату швидко", block)
        self.assertIn("(gender: f)", block)
        self.assertIn("(gender: m)", block)
        # The deduplicated en never appears twice.
        self.assertEqual(block.count("EN: "), 2)

    def test_max_chars_skips_examples_that_do_not_fit(self):
        tight = len(P._FEWSHOT_HEADER) + 5
        block = P.few_shot_block({"bank_few_shot_max_chars": tight},
                                 self.rows, self.index, self.lines)
        # Header alone does not make a block; with the tight budget nothing
        # fits after the header, so the result is empty.
        self.assertEqual(block, "")
        roomy = len(P._FEWSHOT_HEADER) + 120
        block = P.few_shot_block({"bank_few_shot_max_chars": roomy},
                                 self.rows, self.index, self.lines)
        self.assertGreaterEqual(block.count("EN: "), 1)


class SyncBankTests(unittest.TestCase):
    def test_adds_then_is_idempotent_and_manual_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root = make_profile(tmp)
            keys = item_keys(root)
            target = Path(tmp) / "bank.jsonl"
            stats = P.sync_bank(cfg, target)
            self.assertEqual(stats["added"], 2)
            rows = P.load_bank(target)
            self.assertEqual(sorted(row["en"] for row in rows),
                             ["Please leave the room", "The room is quiet now"])
            self.assertTrue(all(row["gender"] == "m" for row in rows))
            # Second run changes nothing (unchanged rows still claim keys).
            before = target.read_bytes()
            stats = P.sync_bank(cfg, target)
            self.assertEqual(stats, {"added": 0, "updated": 0,
                                     "unchanged": 2, "skipped": 0,
                                     "skipped_filter": 0})
            self.assertEqual(target.read_bytes(), before)
            # A manual override replaces the tl variant on the next sync.
            manual_path = Path(cfg["cache"]).parent / "manual.jsonl"
            manual_path.parent.mkdir(parents=True, exist_ok=True)
            manual_path.write_text(
                json.dumps({"key": keys[0], "uk": "Ручний варіант"}) + "\n",
                encoding="utf-8")
            stats = P.sync_bank(cfg, target)
            self.assertEqual(stats, {"added": 0, "updated": 1,
                                     "unchanged": 1, "skipped": 0,
                                     "skipped_filter": 0})
            index = P.exact_index(P.load_bank(target))
            self.assertEqual(index["Please leave the room"]["uk"],
                             "Ручний варіант")

    def test_proper_names_are_skipped_and_output_is_sorted(self):
        script = (
            'translate ukrainian start:\n\n'
            '    # e "Hello there"\n    e "Привіт"\n\n'
            '    # e "Goodbye, Zaton."\n    e "До побачення, Затоне."\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root = make_profile(tmp, script=script)
            target = Path(tmp) / "bank.jsonl"
            stats = P.sync_bank(cfg, target)
            self.assertEqual(stats["added"], 1)
            self.assertEqual(stats["skipped"], 1)
            text = target.read_bytes()
            self.assertFalse(text.startswith(b"\xef\xbb\xbf"))  # no BOM
            self.assertNotIn(b"\r\n", text)                      # LF endings
            rows = P.load_bank(target)
            self.assertEqual([row["en"] for row in rows], ["Hello there"])

    def test_bank_preexisting_rows_are_merged(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root = make_profile(tmp)
            target = Path(tmp) / "bank.jsonl"
            target.write_text(
                json.dumps({"en": "Old row", "uk": "Старий рядок",
                            "gender": ""}) + "\n", encoding="utf-8")
            stats = P.sync_bank(cfg, target)
            self.assertEqual(stats["added"], 2)
            self.assertEqual(stats["unchanged"], 0)
            rows = P.load_bank(target)
            self.assertEqual(len(rows), 3)
            self.assertIn("Old row", [row["en"] for row in rows])


class CmdBankTests(unittest.TestCase):
    def test_missing_file_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _root = make_profile(tmp)
            cfg["translation_bank"] = Path(tmp) / "absent.jsonl"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = P.cmd_bank(cfg, SimpleNamespace(out=None, update=False))
            self.assertEqual(code, 0)
            self.assertIn("bank: файл відсутній", output.getvalue())

    def test_update_syncs_then_reports_statistics(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root = make_profile(tmp)
            target = Path(tmp) / "bank.jsonl"
            cfg["translation_bank"] = target
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_bank(cfg, SimpleNamespace(out=None, update=True))
            printed = output.getvalue()
            self.assertIn("додано 2", printed)
            self.assertIn("записів 2 (m: 2, f: 0, без роду: 0)", printed)
            # --out overrides the configured path.
            other = Path(tmp) / "other.jsonl"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.cmd_bank(cfg, SimpleNamespace(out=str(other), update=True))
            self.assertTrue(other.exists())

    def test_without_bank_and_out_it_dies(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _root = make_profile(tmp)
            with self.assertRaises(SystemExit):
                P.cmd_bank(cfg, SimpleNamespace(out=None, update=False))


class BankIntegrationTests(unittest.TestCase):
    def setUp(self):
        P._BANK_ROWS.clear()
        P._BANK_DIGESTS.clear()

    def _bank_cfg(self, tmp, rows):
        cfg, root = make_profile(tmp)
        bank = Path(tmp) / "bank.jsonl"
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n"
                       for row in rows)
        bank.write_text(text, encoding="utf-8")
        cfg["translation_bank"] = bank
        return cfg, root, bank

    def test_fingerprint_includes_bank_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"llm": {"base_url": "http://localhost/v1", "model": "m"}}
            inputs = P.fingerprint_inputs(cfg, "{}")
            self.assertEqual(inputs["bank"], "")
            cfg["translation_bank"] = Path(tmp) / "bank.jsonl"
            self.assertEqual(P._bank_digest(cfg), "")  # absent file
            data = '{"en": "Hello", "uk": "Привіт"}\n'.encode("utf-8")
            cfg["translation_bank"].write_bytes(data)
            expected = hashlib.sha256(data).hexdigest()[:16]
            self.assertEqual(P._bank_digest(cfg), expected)
            self.assertEqual(P.fingerprint_inputs(cfg, "{}")["bank"], expected)
            # Empty bank file has no digest.
            cfg["translation_bank"].write_bytes(b"")
            self.assertEqual(P._bank_digest(cfg), "")

    def test_few_shot_block_reaches_ask_llm_via_translate_batch(self):
        rows = [{"en": "Please leave the room quickly",
                 "uk": "Будь ласка, залиш кімнату швидко", "gender": ""}]
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root, _bank = self._bank_cfg(tmp, rows)
            script = root / "game/tl/ukrainian/script.rpy"
            script.write_text(
                'translate ukrainian start:\n\n'
                '    # e "Please leave the room quickly"\n    e ""\n',
                encoding="utf-8")
            items = P.parse(script.read_text(encoding="utf-8"))[1]
            captured = {}

            def fake_ask(_cfg, _glossary, payload, **kwargs):
                captured["extra_system"] = kwargs.get("extra_system", "")
                return {"0": "Будь ласка, залиш кімнату швидко"}

            failures = []
            with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
                P.translate_batch(cfg, "{}", items, [], 2, failures)
            self.assertIn(P._FEWSHOT_HEADER, captured["extra_system"])
            self.assertIn("EN: Please leave the room quickly",
                          captured["extra_system"])
            # bank_few_shot: 0 disables the block entirely.
            cfg["bank_few_shot"] = 0
            captured.clear()
            with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
                P.translate_batch(cfg, "{}", items, [], 2, failures)
            self.assertEqual(captured["extra_system"], "")

    def test_cmd_translate_exact_bank_match_skips_llm(self):
        # Speaker "e" is gender m in the glossary, so the bank row must
        # carry the same gender for an exact match to apply.
        rows = [{"en": "Please leave the room",
                 "uk": "Будь ласка, залиш кімнату", "gender": "m"}]
        script = ('translate ukrainian start:\n\n'
                  '    # e "Please leave the room"\n    e ""\n')
        with tempfile.TemporaryDirectory() as tmp:
            cfg, root, _bank = self._bank_cfg(tmp, rows)
            script_path = root / "game/tl/ukrainian/script.rpy"
            script_path.write_text(script, encoding="utf-8")
            calls = []

            def fake_translate(_cfg, _glossary, batch, _context, _retries,
                               _failures, **kwargs):
                calls.append(list(batch))
                return {item.key: "LLM-варіант" for item in batch}

            output = io.StringIO()
            with mock.patch.object(P, "translate_batch",
                                   side_effect=fake_translate), \
                    contextlib.redirect_stdout(output):
                P.cmd_translate(cfg, SimpleNamespace(
                    limit=None, force=False, only=None, apply_tm=True))
            # The exact bank match replaced the only line; no LLM request.
            self.assertEqual(calls, [])
            items = P.parse(script_path.read_text(encoding="utf-8"))[1]
            self.assertEqual(items[0].current, "Будь ласка, залиш кімнату")
            # Without --apply-tm the bank match is review-only: the LLM runs.
            # (Fresh cache: the first run cached the bank variant itself.)
            script_path.write_text(script, encoding="utf-8")
            cfg["cache"] = root / "cache2" / "translations.jsonl"
            calls.clear()
            with mock.patch.object(P, "translate_batch",
                                   side_effect=fake_translate), \
                    contextlib.redirect_stdout(output):
                P.cmd_translate(cfg, SimpleNamespace(
                    limit=None, force=False, only=None))
            self.assertEqual(len(calls), 1)
            items = P.parse(script_path.read_text(encoding="utf-8"))[1]
            self.assertEqual(items[0].current, "LLM-варіант")


if __name__ == "__main__":
    unittest.main()