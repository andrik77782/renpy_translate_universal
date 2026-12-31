"""GPU-free tests: Russianism checks (words + Russian-only letters) in the batch gate."""
import unittest
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P


class RussianismGateTests(unittest.TestCase):
    def _run(self, source, responses, cfg=None, retries=3):
        item = P.Item("k", source, "narrator", 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None):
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


if __name__ == "__main__":
    unittest.main()
