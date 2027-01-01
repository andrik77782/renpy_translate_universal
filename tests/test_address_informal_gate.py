"""GPU-free tests for the glossary.address_informal_speakers batch gate."""
import json
import unittest

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P

GLOSS = json.dumps({"address_informal_speakers": ["E", "Ew", "F", "Fw"]})


class AddressInformalGateTests(unittest.TestCase):
    def _errors(self, source, uk, glossary=GLOSS, speaker="F"):
        item = P.Item("k", source, speaker, 0, (0, 0), "")
        return P.draft_gate_errors(item, uk, {}, glossary)

    def test_disabled_when_missing_empty_or_not_list(self):
        for glossary in ("", "{}", json.dumps({"address_informal_speakers": []}),
                         json.dumps({"address_informal_speakers": ""}),
                         json.dumps({"address_informal_speakers": 42}),
                         json.dumps({"address_informal_speakers": ["", "  "]})):
            errors = self._errors("You look comfortable, Master.",
                                  "Ви виглядаєш розслаблено, Господарю.",
                                  glossary=glossary)
            self.assertEqual(errors, [], "glossary=%r" % glossary)

    def test_unlisted_speaker_passes(self):
        self.assertEqual(self._errors(
            "You look comfortable, Master.",
            "Ви виглядаєш розслаблено, Господарю.", speaker="Z"), [])

    def test_narrator_is_not_checked_by_this_gate(self):
        errors = self._errors(
            "You look comfortable, Master.",
            "Ви виглядаєш розслаблено, Господарю.",
            glossary=json.dumps({"address_informal_speakers": ["E", "F", "narrator"]}),
            speaker="narrator")
        self.assertFalse(any("address_informal_speakers" in e for e in errors), errors)

    def test_formal_forms_are_rejected(self):
        cases = [
            ("Do you like it, Master?", "Вам подобається, Господарю?"),
            ("Yes, Master, as you ordered.", "Так, Господарю, як ви веліли."),
            ("I have been listening to the women of your house, Master.",
             "Я слухала жінок вашого дому, Господарю."),
            ("Thank you for allowing me to massage you today...",
             "Дякую, що дозволили мені помасажувати вас сьогодні..."),
            ("It should not concern you, Master.",
             "Це вас не стосується, Господарю."),
            ("Master, would you like...-", "Господарю... ви хочете...-"),
            ("Yes, Master. We took good care of her, as you commanded.",
             "Так, Господарю. Ми до неї добре поставилися, як Ви веліли."),
        ]
        for source, uk in cases:
            errors = self._errors(source, uk)
            self.assertTrue(errors, "%r / %r" % (source, uk))
            joined = " ".join(errors)
            self.assertIn("address_informal_speakers", joined)
            self.assertIn("informal", joined.lower())
            self.assertIn("F", joined)

    def test_emilia_code_is_checked_too(self):
        errors = self._errors("Where would you like me to start, Master?",
                              "З чого ви хочете, щоб я почала, Господарю?", speaker="E")
        self.assertTrue(errors, errors)
        self.assertIn("'E'", " ".join(errors))
        self.assertIn("ви", " ".join(errors))

    def test_informal_word_passes(self):
        for source, uk in [
            ("You look comfortable, Master.", "Ти виглядаєш розслаблено, Господарю."),
            ("It should not concern you, Master.", "Це тебе не стосується, Господарю."),
            ("Yes, Master. I am yours.", "Так, Господарю. Я твоя."),
        ]:
            self.assertEqual(self._errors(source, uk), [], uk)

    def test_plural_source_cues_pass(self):
        cases = [
            ("You two, come here.", "Ви двоє, ходіть сюди."),
            ("You guys, come here!", "Ви, хлопці, ходіть сюди!"),
            ("You should entertain each other.", "Вам варто розважити одна одну."),
            ("Both of you, listen.", "Ви обидва, слухайте."),
            ("You and [persistent.mom] will stay.", "[persistent.mom] і ви залишитесь."),
            ("Between you, I saw something.", "Між вами я дещо бачив."),
            ("You people are crazy.", "Ви, люди, божевільні."),
        ]
        for source, uk in cases:
            self.assertEqual(self._errors(source, uk), [], "%r / %r" % (source, uk))

    def test_source_without_you_passes(self):
        self.assertEqual(self._errors(
            "I am always available, Master.",
            "Я завжди до ваших послуг, Господарю."), [])

    def test_speaker_code_case_insensitive(self):
        errors = self._errors(
            "You look comfortable, Master.",
            "Ви виглядаєш розслаблено, Господарю.",
            glossary=json.dumps({"address_informal_speakers": ["f"]}), speaker="F")
        self.assertTrue(errors, errors)

    def test_unlisted_speaker_same_line_has_no_gate_error(self):
        errors = self._errors(
            "You look comfortable, Master.",
            "Ви виглядаєш розслаблено, Господарю.", speaker="Z")
        self.assertFalse(any("address_informal_speakers" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
