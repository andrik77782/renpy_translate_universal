"""GPU-free tests: Russianism checks (words + Russian-only letters) in the batch gate."""
import json
import unittest
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P
import qa_scan as qa


class RussianismGateTests(unittest.TestCase):
    def _run(self, source, responses, cfg=None, retries=3):
        item = P.Item("k", source, "narrator", 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append(payload)
            return responses[min(len(calls) - 1, len(responses) - 1)]

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch(cfg or {}, "", [item], [], retries, failures)
        return item, result, calls, failures

    def test_explicit_russian_word_is_rejected(self):
        item = P.Item("k", "I want to reproach you as follows.", "narrator", 0, (0, 0), "")
        errors = P.draft_gate_errors(item, "Хочу як следует докорити.", {}, "")
        self.assertTrue(any("Russianism word" in e for e in errors), errors)

    def test_russian_only_letter_is_rejected(self):
        item = P.Item("k", "I eat it every day.", "narrator", 0, (0, 0), "")
        errors = P.draft_gate_errors(item, "Я їм сыръ щодня.", {}, "")
        self.assertTrue(any("Russian-only letter" in e for e in errors), errors)

    def test_plain_ukrainian_passes(self):
        item = P.Item("k", "I want to reproach you as follows.", "narrator", 0, (0, 0), "")
        self.assertEqual(
            P.draft_gate_errors(item, "Хочу як слід докорити.", {}, ""), [])

    def test_new_russianism_words_are_detected(self):
        for word in ("нужно", "тоже", "всегда", "какой", "такая", "самые",
                     "подожди", "посмотри", "нет", "мне", "она", "они"):
            item = P.Item("k", "Some English source line.", "narrator", 0, (0, 0), "")
            errors = P.draft_gate_errors(
                item, "Текст зі словом %s.." % word, {}, "")
            self.assertTrue(any("Russianism word" in e for e in errors),
                            (word, errors))

    def test_retry_carries_russianism_note_and_accepts_fix(self):
        responses = [
            {"0": "Хочу як следует докорити."},   # russianism -> gate rejects
            {"0": "Хочу як слід докорити."},      # Ukrainian -> accepted
        ]
        item, result, calls, failures = self._run(
            "I want to reproach you as follows.", responses)
        self.assertEqual(len(calls), 2)
        note = calls[1]["lines"][0].get("note", "")
        self.assertIn("Russianism", note)
        self.assertEqual(result["k"], "Хочу як слід докорити.")
        self.assertEqual(failures, [])

    def test_ukrainian_budem_is_not_a_russianism(self):
        item = P.Item("k", "We will be there tomorrow.", "narrator", 0, (0, 0), "")
        self.assertEqual(
            P.draft_gate_errors(item, "Ми завтра будемо там.", {}, ""), [])
        self.assertEqual(
            P.draft_gate_errors(item, "Ну, будем.", {}, ""), [])

    def test_tokens_are_ignored_by_russianism_word_check(self):
        item = P.Item("k", "Say {b}this{/b} now.", "narrator", 0, (0, 0), "")
        self.assertEqual(
            P.draft_gate_errors(item, "Кажи {b}це{/b} зараз.", {}, ""), [])

    def test_new_russianism_words_dolzhno_and_pronouns_are_rejected(self):
        for word in ("должно", "можно", "тебя"):
            item = P.Item("k", "Some English source line.", "narrator", 0, (0, 0), "")
            errors = P.draft_gate_errors(
                item, "Текст зі словом %s." % word, {}, "")
            self.assertTrue(any("Russianism word" in e for e in errors),
                            (word, errors))

    def test_ukrainian_mozhna_potribno_tebe_pass(self):
        item = P.Item("k", "Some English source line.", "narrator", 0, (0, 0), "")
        for word in ("можна", "потрібно", "тебе"):
            errors = P.draft_gate_errors(
                item, "Текст зі словом %s." % word, {}, "")
            self.assertEqual(errors, [], (word, errors))


class InterjectionTransliterationTests(unittest.TestCase):
    def _run(self, source, responses, cfg=None, retries=3):
        item = P.Item("k", source, "narrator", 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append(payload)
            return responses[min(len(calls) - 1, len(responses) - 1)]

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch(cfg or {}, "", [item], [], retries, failures)
        return item, result, calls, failures

    def test_transliteration_tokens_are_rejected(self):
        cases = [("Ngh...", "Нгх..."), ("Nh...", "Нг..."), ("Nh...", "Нх..."),
                 ("Mh...", "Мх..."), ("Mgh...", "Мгх..."), ("Mnngh-", "Мнґх-"),
                 ("Nhh...", "Ннх..."), ("Gkh-", "Гх-"), ("Hn...", "Хн..."),
                 ("Hnghr...", "Нгх..."), ("Ngh...", "Нхх...")]
        for source, uk in cases:
            details = qa.interjection_transliteration(source, uk)
            self.assertTrue(details, (source, uk))
            self.assertTrue(
                all(d.startswith("транслітерація вигуку: ") for d in details),
                (source, uk, details))

    def test_hyphenated_transliterations_are_rejected(self):
        cases = [("Nh...", "Н-н..."), ("Mgh...", "Мм-м..."),
                 ("Mnn...", "Ммм-м..."), ("Hnn...mpffff...", "Ух... мф-мф..."),
                 ("Ngh...", "М-мг..."), ("Nh...", "Н-м..."), ("Mgh...", "М-н..."),
                 ("Agh...", "Гм-м..."), ("Agh...", "М-ф..."),
                 ("Hnn...", "Мф-мф...")]
        for source, uk in cases:
            details = qa.interjection_transliteration(source, uk)
            self.assertTrue(details, (source, uk))
            self.assertTrue(
                all(d.startswith("транслітерація вигуку: ") for d in details),
                (source, uk, details))

    def test_hyphenated_m_only_tokens_pass(self):
        # «М-м»/«М-м-м» — природні українські стогони, не транслітерації.
        for source, uk in [("Mh...", "М-м..."), ("Mh...", "М-м-м..."),
                           ("Mm...", "мм"), ("He groaned.", "М-м-м...")]:
            self.assertEqual(qa.interjection_transliteration(source, uk), [],
                             (source, uk))

    def test_ordinary_hyphenated_words_pass(self):
        for word in ("пів-Європи", "будь-що", "коли-небудь"):
            self.assertEqual(
                qa.interjection_transliteration("Ngh...", word), [], word)

    def test_exact_detail_message(self):
        self.assertEqual(
            qa.interjection_transliteration("Ngh...", "Нгх..."),
            ["транслітерація вигуку: нгх"])

    def test_transliteration_inside_tags_is_detected(self):
        self.assertEqual(
            qa.interjection_transliteration("Ngh...", "{i}Нгх...{/i}"),
            ["транслітерація вигуку: нгх"])

    def test_normal_interjections_and_words_pass(self):
        cases = [("Ngh...", "Ах..."), ("Nh...", "М-м..."), ("Hmm.", "Хм."),
                 ("Mh...", "мм..."), ("Mnngh-", "ммм..."),
                 ("He groaned.", "мм..."),
                 ("The door creaked.", "Двері скрипіли."),
                 ("Ngh...", "Він ніг не зрушив з місця."),
                 ("Ngh...", "Сміх і мхи ніг не чіпали.")]
        for source, uk in cases:
            self.assertEqual(qa.interjection_transliteration(source, uk), [],
                             (source, uk))

    def test_gate_rejects_transliteration_candidate(self):
        item = P.Item("k", "Ngh...", "narrator", 0, (0, 0), "")
        errors = P.draft_gate_errors(item, "Нгх...", {}, "")
        self.assertTrue(any("транслітерація вигуку" in e for e in errors), errors)

    def test_transliteration_retry_note_and_fix(self):
        responses = [
            {"0": "Нгх..."},   # transliteration -> gate rejects
            {"0": "Ах..."},    # Ukrainian interjection -> accepted
        ]
        item, result, calls, failures = self._run("Ngh...", responses)
        self.assertEqual(len(calls), 2)
        note = calls[1]["lines"][0].get("note", "")
        self.assertIn("транслітерація вигуку", note)
        self.assertEqual(result["k"], "Ах...")
        self.assertEqual(failures, [])

    def test_hyphenated_transliteration_retry_note_and_fix(self):
        responses = [
            {"0": "Він стогне... Н-н..."},   # hyphenated -> gate rejects
            {"0": "Він стогне... Ах..."},    # Ukrainian interjection -> accepted
        ]
        item, result, calls, failures = self._run("He groans... Ngh...", responses)
        self.assertEqual(len(calls), 2)
        note = calls[1]["lines"][0].get("note", "")
        self.assertIn("транслітерація вигуку", note)
        self.assertEqual(result["k"], "Він стогне... Ах...")
        self.assertEqual(failures, [])


class PridurokBanTests(unittest.TestCase):
    """«придурок» — заборонений росіянізм: RUSSIAN_WORDS + forbidden_uk з en: ""."""

    GLOSSARY = json.dumps({"forbidden_uk": [
        {"en": "", "uk": "(?i)придур",
         "note": "придурок — росіянізм: дурень/дурню/ідіот/покидьок (не «придурок»)"}]},
        ensure_ascii=False)

    def _run(self, source, responses, glossary=""):
        item = P.Item("k", source, "narrator", 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append(payload)
            return responses[min(len(calls) - 1, len(responses) - 1)]

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch({}, glossary, [item], [], 3, failures)
        return item, result, calls, failures

    def test_russianism_word_catches_pridurok_forms(self):
        for word in ("придурок", "придурку", "придурка", "придурком",
                     "придурків", "придурками", "придуркам"):
            self.assertTrue(qa.russianism_word("Оце ще один %s." % word), word)

    def test_ukrainian_equivalents_are_not_russianisms(self):
        for word in ("дурень", "дурню", "дурнів", "дурнем", "ідіот", "покидьок"):
            self.assertEqual(qa.russianism_word("Оце ще один %s." % word), [], word)

    def test_draft_gate_rejects_pridurok_without_glossary(self):
        item = P.Item("k", "You are such an idiot.", "narrator", 0, (0, 0), "")
        for word in ("придурок", "придурків", "придурком"):
            errors = P.draft_gate_errors(item, "Ти ж справжній %s." % word, {}, "")
            self.assertTrue(any("Russianism word" in e for e in errors),
                            (word, errors))

    def test_draft_gate_forbidden_uk_rule_with_empty_en(self):
        item = P.Item("k", "You are such an idiot.", "narrator", 0, (0, 0), "")
        errors = P.draft_gate_errors(
            item, "Ти ж справжній придурок.", {}, self.GLOSSARY)
        self.assertTrue(any("росіянізм: дурень/дурню" in e for e in errors), errors)

    def test_translate_batch_retry_rejects_pridurok_and_accepts_fix(self):
        responses = [
            {"0": "Ти ж справжній придурок."},   # russianism -> gate rejects
            {"0": "Ти ж справжній дурень."},      # Ukrainian -> accepted
        ]
        item, result, calls, failures = self._run(
            "You are such an idiot.", responses)
        self.assertEqual(len(calls), 2)
        note = calls[1]["lines"][0].get("note", "")
        self.assertIn("Russianism", note)
        self.assertEqual(result["k"], "Ти ж справжній дурень.")
        self.assertEqual(failures, [])

    def test_translate_batch_retry_forbidden_uk_empty_en_note(self):
        responses = [
            {"0": "Ти ж справжній придурок."},   # forbidden_uk rule -> rejects
            {"0": "Ти ж справжній дурень."},      # accepted
        ]
        item, result, calls, failures = self._run(
            "You are such an idiot.", responses, glossary=self.GLOSSARY)
        self.assertEqual(len(calls), 2)
        note = calls[1]["lines"][0].get("note", "")
        self.assertIn("росіянізм: дурень/дурню", note)
        self.assertEqual(result["k"], "Ти ж справжній дурень.")
        self.assertEqual(failures, [])



class NeudurnyiBanTests(unittest.TestCase):
    """«недурний» — заборонений росіянізм: RUSSIAN_WORDS + forbidden_uk з en: ""."""

    GLOSSARY = json.dumps({"forbidden_uk": [
        {"en": "", "uk": "(?i)недурн",
         "note": "недурний — росіянізм: непоганий/гарний (не «недурний»)"}]},
        ensure_ascii=False)

    def _run(self, source, responses, glossary=""):
        item = P.Item("k", source, "narrator", 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append(payload)
            return responses[min(len(calls) - 1, len(responses) - 1)]

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch({}, glossary, [item], [], 3, failures)
        return item, result, calls, failures

    def test_russianism_word_catches_neudurnyi_forms(self):
        for word in ("недурний", "недурна", "недурне", "недурні",
                     "недурного", "недурних"):
            details = qa.russianism_word("А твоє й %s." % word)
            self.assertTrue(details, word)
            self.assertTrue(any(word in d for d in details), (word, details))

    def test_all_specified_forms_in_russian_words(self):
        for word in ("недурний", "недурна", "недурне", "недурні", "недурну",
                     "недурного", "недурної", "недурному", "недурній",
                     "недурним", "недурними", "недурних"):
            self.assertIn(word, qa.RUSSIAN_WORDS, word)

    def test_ukrainian_equivalents_are_not_russianisms(self):
        for word in ("непоганий", "непогане", "гарний", "поганенький", "добрий"):
            self.assertEqual(
                qa.russianism_word("А твоє теж %s." % word), [], word)

    def test_draft_gate_catches_neudurne_without_glossary(self):
        item = P.Item("k", "Your's isn't bad either...", "narrator", 0, (0, 0), "")
        errors = P.draft_gate_errors(item, "А твоє й недурне...", {}, "")
        self.assertTrue(any("Russianism word" in e for e in errors), errors)

    def test_draft_gate_forbidden_uk_rule_with_empty_en(self):
        item = P.Item("k", "Your's isn't bad either...", "narrator", 0, (0, 0), "")
        errors = P.draft_gate_errors(
            item, "А твоє й недурне...", {}, self.GLOSSARY)
        self.assertTrue(any("непоганий/гарний" in e for e in errors), errors)

    def test_translate_batch_retry_rejects_neudurne_and_accepts_fix(self):
        responses = [
            {"0": "А твоє й недурне..."},     # russianism -> gate rejects
            {"0": "А твоє теж непогане..."},   # Ukrainian -> accepted
        ]
        item, result, calls, failures = self._run(
            "Your's isn't bad either...", responses)
        self.assertEqual(len(calls), 2)
        note = calls[1]["lines"][0].get("note", "")
        self.assertIn("Russianism", note)
        self.assertEqual(result["k"], "А твоє теж непогане...")
        self.assertEqual(failures, [])

    def test_translate_batch_retry_forbidden_uk_empty_en_note(self):
        responses = [
            {"0": "А твоє й недурне..."},     # forbidden_uk rule -> rejects
            {"0": "А твоє теж непогане..."},   # accepted
        ]
        item, result, calls, failures = self._run(
            "Your's isn't bad either...", responses, glossary=self.GLOSSARY)
        self.assertEqual(len(calls), 2)
        note = calls[1]["lines"][0].get("note", "")
        self.assertIn("непоганий/гарний", note)
        self.assertEqual(result["k"], "А твоє теж непогане...")
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
