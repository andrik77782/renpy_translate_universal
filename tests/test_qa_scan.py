import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P
import qa_scan as qa


class QAScanTests(unittest.TestCase):
    def test_russianism_letter_positive_and_negative(self):
        self.assertTrue(qa.russianism_letter("з фырканням"))
        self.assertTrue(qa.russianism_letter("не казала бы"))
        self.assertFalse(qa.russianism_letter("з пихканням"))

    def test_russianism_word_list_and_shared_words(self):
        self.assertTrue(qa.russianism_word("не казала бы"))
        self.assertTrue(qa.russianism_word("пожалуйста"))
        self.assertFalse(qa.russianism_word("моя твоя так"))
        self.assertFalse(qa.russianism_word("[p.name] {i}моя{/i}"))

    def test_ukrainian_words_are_not_russianisms(self):
        for text in ("Уже прийшов.", "Маленький кот.", "Ви будете спати.", "Но я прийшов."):
            self.assertFalse(qa.russianism_word(text), text)
        self.assertTrue(qa.russianism_letter("з фырканням"))
        self.assertTrue(qa.russianism_word("не казала бы"))

    def test_quote_unbalanced_pairs_and_ascii(self):
        self.assertTrue(qa.quote_unbalanced("«Не "))
        self.assertTrue(qa.quote_unbalanced('Сирі "лапки'))
        self.assertFalse(qa.quote_unbalanced("«…»"))
        self.assertFalse(qa.quote_unbalanced("„…“"))
        self.assertFalse(qa.quote_unbalanced("“”"))
        self.assertFalse(qa.quote_unbalanced('"…"'))

    def test_empty_branch_detects_missing_translated_branch(self):
        details = qa.empty_branch(
            "{if=x}Yes{else}No{/else}", "{if=x}Так{else}{/else}")
        self.assertTrue(any("else" in detail for detail in details))
        # Compact source form used by the audit is handled too.
        self.assertTrue(qa.empty_branch("Yes{else}No", "{if=x}Так{else}{/else}"))
        self.assertTrue(qa.empty_branch("{if=x}Yes{else}{/else}", "{if=x}Так{/if}"))

    def test_empty_branch_same_empty_branches_are_accepted(self):
        self.assertFalse(qa.empty_branch(
            "{if=x}{else}{/else}", "{if=x}{else}{/else}"))
        self.assertFalse(qa.empty_branch(
            "{if=x}Yes{else}No{/else}",
            "{if=x}{ukg=Так|так|тاک}{else}{ukg=Ні|ні|ні}{/else}"))
        self.assertFalse(qa.empty_branch("{if=x}[p.name]{/if}", "{if=x}[p.name]{/if}"))
        self.assertFalse(qa.empty_branch("Простий текст", "Простий текст"))

    def test_truncation_short_ratio(self):
        en = "This is a deliberately long English sentence for the ratio check."
        self.assertTrue(qa.truncation_short(en, "Так"))
        self.assertFalse(qa.truncation_short(en, "Це досить довгий український переклад того ж тексту."))
        self.assertFalse(qa.truncation_short("Коротко.", "Так"))

    def test_truncation_sentence(self):
        self.assertTrue(qa.truncation_sentence("One. Two?", "Один."))
        self.assertFalse(qa.truncation_sentence("One. Two?", "Один. Два?"))

    def test_number_mismatch(self):
        self.assertTrue(qa.number_mismatch("You have 2 cats and 3 dogs.", "У тебе 2 коти."))
        self.assertTrue(qa.number_mismatch("You have 2 cats.", "У тебе дві коти."))
        self.assertFalse(qa.number_mismatch("You have 2 cats and 3 dogs.", "У тебе 3 собаки і 2 коти."))
        self.assertFalse(qa.number_mismatch("No digits here.", "Текст без цифр."))

    def test_latin_leftover_ignores_renpy_tokens(self):
        self.assertFalse(qa.latin_leftover("Привіт [p.name] {i}світ{/i}"))
        detail = qa.latin_leftover("Hello Привіт and good bye")[0]
        self.assertIn("Hello", detail)
        self.assertIn("good", detail)

    def test_lost_question(self):
        self.assertTrue(qa.lost_question("Are you ready?", "Ти готовий"))
        self.assertFalse(qa.lost_question("Are you ready?", "Ти готовий?"))

    def test_end_punctuation(self):
        self.assertTrue(qa.end_punctuation("Ready.", "Готовий"))
        self.assertFalse(qa.end_punctuation("Ready.", "Готовий."))
        self.assertFalse(qa.end_punctuation("Ready?", "Готовий!"))
        # Punctuation inside a closing quote still terminates the sentence.
        self.assertFalse(qa.end_punctuation(
            'He said: "No."', "Він сказав: «Ні.»"))
        self.assertTrue(qa.end_punctuation(
            'He said: "No."', "Він сказав: «Ні»"))

    def test_russianism_does_not_flag_colloquial_budem(self):
        self.assertFalse(qa.russianism_word("Ми завтра будемо там."))
        # Ukrainian colloquial "будем" is accepted; Russian-only words stay.
        self.assertFalse(qa.russianism_word("Ну, будем."))
        self.assertTrue(qa.russianism_word("Сделай пожалуйста."))

    def test_speaker_gender_skips_znov_adverb(self):
        details = qa.speaker_gender_details(
            {"speaker": "S", "uk": "Я знов тут."}, {"S": "f"})
        self.assertEqual(details, [])

    def test_duplicate_uk_group(self):
        rows = [
            {"key": "a", "file": "b.rpy", "line": 4, "speaker": "", "origin": "cache", "en": "One", "uk": "Однаково"},
            {"key": "b", "file": "a.rpy", "line": 2, "speaker": "", "origin": "manual", "en": "Two", "uk": "Однаково"},
            {"key": "c", "file": "c.rpy", "line": 8, "speaker": "", "origin": "cache", "en": "One", "uk": "Однаково"},
            {"key": "d", "file": "d.rpy", "line": 1, "speaker": "", "origin": "cache", "en": "Other", "uk": "Інше"},
        ]
        findings = qa.duplicate_uk(rows)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["file"], "ALL")
        self.assertEqual(findings[0]["line"], 0)
        self.assertEqual(findings[0]["key"], "")
        self.assertIn("→", findings[0]["detail"])
        self.assertLessEqual(findings[0]["detail"].count("→"), 3)

    def test_manual_origin_and_heuristic_manual(self):
        item = P.Item("key", "Source", "narrator", 0, (0, 0), "Переклад")
        cfg = {"cache": "cache/translations.jsonl"}
        with mock.patch.object(qa.P, "tl_files", return_value=[(Path("x"), "x.rpy")]), \
                mock.patch.object(qa.P, "read_text", return_value=""), \
                mock.patch.object(qa.P, "parse", return_value=([], [item])), \
                mock.patch.object(qa.P, "load_manual", return_value={"key": "Переклад"}), \
                mock.patch.object(qa.P, "line_errors", return_value=["помилка"]):
            rows, findings, summary = qa.scan(cfg)
        self.assertEqual(rows[0]["origin"], "manual")
        heuristic = [f for f in findings if f["category"] == "heuristic_manual"]
        self.assertEqual(len(heuristic), 1)
        self.assertEqual(heuristic[0]["origin"], "manual")
        self.assertEqual(summary["total_filled"], 1)

    def test_summary_examples_are_capped(self):
        rows = [{"uk": "x"}]
        findings = [
            {"file": "x", "line": i, "category": "latin_leftover", "severity": "candidate",
             "key": "", "origin": "cache", "speaker": "", "en": "", "uk": "x", "detail": str(i)}
            for i in range(7)
        ]
        summary = qa.make_summary(rows, findings)
        self.assertEqual(summary["findings_total"], 7)
        self.assertEqual(len(summary["examples"]["latin_leftover"]), 5)


class QAScanDefaultOutputTests(unittest.TestCase):
    """--out/--summary default to the profile build dir, not the CWD."""

    SCRIPT = (
        "translate ukrainian strings:\n\n"
        '    old "Hello"\n'
        '    new "Привіт"\n'
    )

    def _make_profile(self, tmp):
        profile = tmp / "profiles" / "demo"
        tl = profile / "workspace" / "game" / "tl" / "ukrainian"
        tl.mkdir(parents=True)
        (tl / "script.rpy").write_text(self.SCRIPT, encoding="utf-8")
        (profile / "config.json").write_text(json.dumps({
            "workspace": str(profile / "workspace"),
            "cache": str(profile / "cache.jsonl"),
            "glossary": str(profile / "glossary.json"),
            "build_dir": "build",
        }, ensure_ascii=False), encoding="utf-8")
        return profile

    def _run_main(self, tmp, argv):
        old_cwd = os.getcwd()
        os.chdir(tmp)
        try:
            return qa.main(argv)
        finally:
            os.chdir(old_cwd)

    def test_reports_go_into_profile_build_dir(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            profile = self._make_profile(tmp)
            summary = self._run_main(tmp, ["--profile", "demo"])
            self.assertEqual(summary["total_filled"], 1)
            self.assertTrue((profile / "build" / "qa_findings.jsonl").is_file())
            self.assertTrue((profile / "build" / "qa_summary.json").is_file())
            self.assertFalse((tmp / "build").exists())

    def test_explicit_out_flag_still_wins(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            profile = self._make_profile(tmp)
            custom = tmp / "custom.jsonl"
            self._run_main(tmp, ["--profile", "demo", "--out", str(custom)])
            self.assertTrue(custom.is_file())
            # The summary keeps its build-dir default; only --out was given.
            self.assertTrue((profile / "build" / "qa_summary.json").is_file())


if __name__ == "__main__":
    unittest.main()