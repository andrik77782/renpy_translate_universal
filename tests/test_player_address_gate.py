"""GPU-free tests for the narrator player_address (informal «ти») batch gate."""
import json, unittest
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P

INFORMAL = json.dumps({"player_address": "informal"})


class PlayerAddressGateTests(unittest.TestCase):
    def _errors(self, source, uk, glossary=INFORMAL, speaker="narrator"):
        item = P.Item("k", source, speaker, 0, (0, 0), "")
        return P.draft_gate_errors(item, uk, {}, glossary)

    def test_formal_you_in_narration_is_rejected(self):
        errors = self._errors(
            "You head to the bench and sit down...",
            "Ви підходите до лави й сідаєте...")
        self.assertTrue(errors, errors)
        joined = " ".join(errors).lower()
        self.assertIn("informal", joined)
        self.assertIn("ви", joined)  # the offending word is named in the message

    def test_informal_address_passes(self):
        self.assertEqual(self._errors(
            "You head to the bench and sit down...",
            "Ти підходиш до лави й сідаєш..."), [])

    def test_dative_vas_is_rejected_and_tobe_passes(self):
        errors = self._errors(
            "She hesitantly crawls over to you...",
            "Вона невпевнено підповзає до вас...")
        self.assertTrue(errors, errors)
        self.assertIn("вас", " ".join(errors).lower())
        self.assertEqual(self._errors(
            "She hesitantly crawls over to you...",
            "Вона невпевнено підповзає до тебе..."), [])

    def test_plural_you_source_passes(self):
        self.assertEqual(self._errors(
            "You guys, come here!",
            "Хлопці, ідіть сюди! Ви, ну нарешті!"), [])

    def test_non_narrator_speaker_passes(self):
        self.assertEqual(self._errors(
            "You head to the bench and sit down...",
            "Ви підходите до лави й сідаєте...", speaker="Z"), [])

    def test_missing_or_empty_player_address_disables_check(self):
        for glossary in ("", "{}", json.dumps({"player_address": ""}),
                         json.dumps({"player_address": "formal"}),
                         json.dumps({"player_address": 42})):
            errors = self._errors(
                "You head to the bench and sit down...",
                "Ви підходите до лави й сідаєте...", glossary=glossary)
            self.assertEqual(errors, [], "glossary=%r" % glossary)

    def test_cyrillic_and_latin_values_also_enable_check(self):
        for value in ("ти", "TY", "Informal", "  ти  "):
            errors = self._errors(
                "You head to the bench and sit down...",
                "Ви підходите до лави й сідаєте...",
                glossary=json.dumps({"player_address": value}))
            self.assertTrue(errors, value)

    def test_translate_batch_retries_with_note_and_previous_uk(self):
        responses = [
            {"0": "Ви підходите до лави й сідаєте..."},   # formal -> gate rejects
            {"0": "Ти підходиш до лави й сідаєш..."},      # informal -> accepted
        ]
        item = P.Item("k", "You head to the bench and sit down...",
                      "narrator", 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append(payload)
            return responses[min(len(calls) - 1, len(responses) - 1)]

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch({}, INFORMAL, [item], [], 2, failures)
        self.assertEqual(len(calls), 2)
        retry_line = calls[1]["lines"][0]
        self.assertIn("informal", retry_line.get("note", ""))
        self.assertIn("Ви", retry_line.get("previous_uk", ""))
        self.assertEqual(result["k"], "Ти підходиш до лави й сідаєш...")
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
