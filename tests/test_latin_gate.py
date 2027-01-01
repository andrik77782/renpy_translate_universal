"""GPU-free tests: the latin gate catches short tokens and common English words."""
import json, unittest
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P

DNT_GLOSSARY = json.dumps({"do_not_translate": ["EPB", "DX", "QTE", "Gymnopédie"]})


def _errors(source, uk, glossary=""):
    item = P.Item("k", source, "narrator", 0, (0, 0), "")
    return P.draft_gate_errors(item, uk, {}, glossary)


class LatinGateRejectTests(unittest.TestCase):
    def test_two_letter_token_absent_from_source_is_rejected(self):
        errors = _errors("You know I do.", "Ti знаєш, що так.")
        self.assertTrue(any("Ti" in e for e in errors))

    def test_common_word_is_rejected_even_when_present_in_source(self):
        # «name» occurs in the source, but it is a common English word.
        errors = _errors(" name is ", " name — ")
        self.assertTrue(any("name" in e for e in errors))

    def test_beautiful_left_in_ukrainian_text_is_rejected(self):
        errors = _errors("Look what you did to my beautiful daughter.",
                         "Подивіться, що ви зробили з моєю Beautiful донькою.")
        self.assertTrue(any("Beautiful" in e for e in errors))

    def test_your_queen_left_in_ukrainian_text_is_rejected(self):
        errors = _errors("KNEEL BEFORE YOUR QUEEN, HERETICS!!!",
                         "СТАВАЙТЕ НА КОЛІНА ПЕРЕД YOUR QUEEN, ЄРЕТИКИ!!!")
        self.assertTrue(any("QUEEN" in e for e in errors))
        self.assertTrue(any("YOUR" in e for e in errors))

    def test_must_be_left_in_ukrainian_text_is_rejected(self):
        errors = _errors("Is that his concubine? Must be...",
                         "Це його наложниця? Must be...")
        self.assertTrue(any("Must" in e for e in errors))
        self.assertTrue(any("be" in e for e in errors))


class LatinGatePassTests(unittest.TestCase):
    def test_proper_noun_from_source_passes(self):
        self.assertEqual(
            _errors("Developed by: ZetanDS", "Розробник: ZetanDS"), [])

    def test_service_token_from_source_passes(self):
        self.assertEqual(
            _errors("Force GL2 Renderer", "Примусово GL2-рендерер"), [])

    def test_link_tag_with_translated_caption_passes(self):
        source = ("Visit {a=https://www.lemmasoft.renai.us/forums}forum{/a}")
        uk = "Відвідай {a=https://www.lemmasoft.renai.us/forums}форум{/a}"
        self.assertEqual(_errors(source, uk), [])

    def test_link_tag_caption_words_are_ignored(self):
        # Refinement: the whole {a=...}...{/a} construct (caption included) is
        # cut before scanning, so English caption words («to», ...) in credits
        # or band names do not produce false positives.
        source = "{a=https://www.youtube.com/watch?v=abc123}Aim to Head Official{/a}"
        uk_translated = ("{a=https://www.youtube.com/watch?v=abc123}"
                         "Прагніть очолити Офіційне{/a}")
        uk_same_caption = "Дивись: {a=https://www.youtube.com/watch?v=abc123}" \
                          "Aim to Head Official{/a}"
        self.assertEqual(_errors(source, uk_translated), [])
        self.assertEqual(_errors(source, uk_same_caption), [])

    def test_bare_url_is_cut_before_scanning(self):
        errors = _errors("Read https://example.com/guide now.",
                         "Читайте https://example.com/other-page зараз.")
        self.assertEqual(errors, [])

    def test_do_not_translate_term_is_exempt(self):
        # EPB occurs in the source too, but as a do_not_translate term it is
        # accepted anyway (and stays accepted even without the source match).
        self.assertEqual(_errors("EPB 11", "Натисни EPB 11.", DNT_GLOSSARY), [])
        # A term absent from the source is exempt only via the glossary.
        item = P.Item("k", "Play now.", "narrator", 0, (0, 0), "")
        self.assertTrue(P.draft_gate_errors(item, "Грайте EPB.", {}, ""))
        self.assertEqual(
            P.draft_gate_errors(item, "Грайте EPB.", {}, DNT_GLOSSARY), [])

    def test_plain_interjection_translation_passes(self):
        self.assertEqual(_errors("Ngh...", "Ах..."), [])


class LatinGateIntegrationTests(unittest.TestCase):
    def test_short_token_candidate_is_rejected_then_fixed(self):
        responses = [{"0": "Ti знаєш, що так."}, {"0": "Ти знаєш, що так."}]
        item = P.Item("k", "You know I do.", "narrator", 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append(payload)
            return responses[min(len(calls) - 1, len(responses) - 1)]

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch({}, "", [item], [], 3, failures)
        self.assertEqual(len(calls), 2)
        self.assertIn("Ti", calls[1]["lines"][0].get("note", ""))
        self.assertEqual(result["k"], "Ти знаєш, що так.")
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()