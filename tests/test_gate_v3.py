"""GPU-free tests for batch gate v3: hygiene, empty/unchanged, length ratio,
glossary do_not_translate, max_line_chars_rules and context_after look-ahead."""
import json, unittest
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P


def _item(source, key="k", speaker="narrator"):
    return P.Item(key, source, speaker, 0, (0, 0), "")


class HygieneTests(unittest.TestCase):
    def test_collapse_spaces_and_punctuation(self):
        self.assertEqual(P.hygiene_text("Привіт   світ ,як   справи?"),
                         "Привіт світ,як справи?")
        self.assertEqual(P.hygiene_text("звичайний   текст ."), "звичайний текст.")
        self.assertEqual(P.hygiene_text("йшов(!)   далі ;   стоїть :   тихо"),
                         "йшов(!) далі; стоїть: тихо")

    def test_parentheses_whitespace_removed(self):
        self.assertEqual(P.hygiene_text("( текст )"), "(текст)")
        self.assertEqual(P.hygiene_text("слово ( у дужках )"), "слово (у дужках)")

    def test_tags_placeholders_and_newlines_untouched(self):
        text = ("Прикінець {i}  жирний  текст {/i} далі [persistent.da] щось"
                " {color=#ff0000}  червоне  {/color}рядок\\nще")
        # Whitespace outside tags collapses; tag/placeholder contents stay byte-identical.
        self.assertEqual(
            P.hygiene_text(text),
            "Прикінець {i} жирний текст {/i} далі [persistent.da] щось"
            " {color=#ff0000} червоне {/color}рядок\\nще")

    def test_translate_batch_applies_hygiene(self):
        item = _item("Say something.")
        failures = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            return {"0": "Скажи   щось , будь ласка ."}

        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch({}, "", [item], [], 2, failures)
        self.assertEqual(result["k"], "Скажи щось, будь ласка.")
        self.assertEqual(failures, [])


class EmptyUnchangedTests(unittest.TestCase):
    def test_empty_translation_is_rejected(self):
        item = _item("Hello there.")
        errors = P.draft_gate_errors(item, "   ", {}, "")
        self.assertTrue(any("Empty translation" in e for e in errors), errors)

    def test_unchanged_translation_is_rejected(self):
        item = _item("The door is locked.")
        errors = P.draft_gate_errors(item, "The door is locked.", {}, "")
        self.assertTrue(any("unchanged" in e for e in errors), errors)

    def test_lines_without_letters_are_not_flagged(self):
        self.assertEqual(P.draft_gate_errors(_item("..."), "...", {}, ""), [])
        # Tags must match between source and translation; unchanged non-letter line passes.
        self.assertEqual(P.draft_gate_errors(_item("{i}...{/i}"), "{i}...{/i}", {}, ""), [])


class LengthRatioTests(unittest.TestCase):
    SOURCE = "The old house stands silent above the river."

    def test_too_long_translation_is_rejected(self):
        cfg = {"max_length_ratio": 2.2, "length_ratio_min_chars": 20}
        long_uk = ("Стара садиба мовчки стоїть на пагорбі над самою річкою, "
                   "і навколо неї тиша, яку вже давно ніхто не порушував.")
        self.assertGreater(len(long_uk) / len(self.SOURCE), 2.2)
        errors = P.draft_gate_errors(_item(self.SOURCE), long_uk, cfg, "")
        self.assertTrue(any("ratio" in e for e in errors), errors)

    def test_within_ratio_passes(self):
        cfg = {"max_length_ratio": 2.2, "length_ratio_min_chars": 20}
        ok = "Стара садиба стоїть над річкою."
        self.assertEqual(P.draft_gate_errors(_item(self.SOURCE), ok, cfg, ""), [])

    def test_short_source_ignored(self):
        cfg = {"max_length_ratio": 2.2, "length_ratio_min_chars": 20}
        long_uk = ("Од-ний-дуже-довгий-український-рядок-який-значно-довший-за-"
                   "оригінал-і-мусе-бути-відхилений-суддею-довжини.")
        errors = P.draft_gate_errors(_item("Short line."), long_uk, cfg, "")
        self.assertEqual([e for e in errors if "ratio" in e], [])

    def test_min_ratio_works_when_enabled(self):
        cfg = {"min_length_ratio": 1.0, "length_ratio_min_chars": 10}
        errors = P.draft_gate_errors(_item(self.SOURCE), "Так.", cfg, "")
        self.assertTrue(any("ratio" in e and "too short" in e for e in errors), errors)
        ok = ("Стара садиба мовчки стоїть на пагорбі над самою річкою, і навколо "
              "неї тиша, яку вже давно ніхто не порушував.")
        self.assertEqual(P.draft_gate_errors(_item(self.SOURCE), ok, cfg, ""), [])

    def test_disabled_by_default(self):
        long_uk = ("Од-ний-дуже-довгий-український-рядок-який-значно-довший-за-"
                   "оригінал-і-мусе-бути-пропущений.")
        self.assertEqual(P.draft_gate_errors(_item(self.SOURCE), long_uk, {}, ""), [])


class DoNotTranslateTests(unittest.TestCase):
    GLOSSARY = json.dumps({"do_not_translate": ["EPB", {"term": "DX"}, 42, "",
                                                ["x"], {"nope": 1}]})

    def test_kept_terms_pass(self):
        item = _item("Press EPB and hold DX to continue.")
        self.assertEqual(P.draft_gate_errors(
            item, "Натисни EPB і тримай DX, щоб продовжити.", {}, self.GLOSSARY), [])

    def test_dropped_term_is_rejected(self):
        item = _item("Press EPB and hold DX to continue.")
        errors = P.draft_gate_errors(
            item, "Натисни й тримай, щоб продовжити.", {}, self.GLOSSARY)
        self.assertTrue(any("EPB" in e and "do_not_translate" in e for e in errors),
                        errors)
        self.assertTrue(any("DX" in e and "do_not_translate" in e for e in errors),
                        errors)

    def test_term_only_in_uk_is_not_an_error(self):
        item = _item("Press the button.")
        errors = P.draft_gate_errors(item, "Натисни кнопку EPB.", {}, self.GLOSSARY)
        self.assertEqual([e for e in errors if "do_not_translate" in e], [])

    def test_malformed_entries_are_ignored(self):
        glossary = json.dumps({"do_not_translate": [7, None, {"term": ""}, 3.5]})
        self.assertEqual(P.draft_gate_errors(_item("Anything."), "Що завгодно.",
                                             {}, glossary), [])


class LineCharRulesTests(unittest.TestCase):
    RULES = [{"file": "day1.rpy", "contains": "run", "max": 10},
             {"file": "*.rpy", "max": 1000}]
    UK = "Занадто довгий текст."  # 21 visible characters

    def _errors(self, cfg, rel, source="Run now please."):
        glossary = '{"x": 1}\nCurrent script file: ' + rel
        return P.draft_gate_errors(_item(source), self.UK, cfg, glossary)

    def test_rule_match_overrides_global(self):
        errors = self._errors({"max_line_chars": 100, "max_line_chars_rules": self.RULES},
                              "scripts/day1.rpy")
        self.assertTrue(any("dialogue window" in e for e in errors), errors)

    def test_contains_miss_falls_to_next_rule(self):
        errors = self._errors(
            {"max_line_chars": 12, "max_line_chars_rules": self.RULES},
            "scripts/day1.rpy", source="Walk now please.")
        self.assertEqual([e for e in errors if "dialogue window" in e], [])

    def test_file_mismatch_falls_to_next_rule(self):
        errors = self._errors(
            {"max_line_chars": 12, "max_line_chars_rules": self.RULES},
            "scripts/day9.rpy")
        self.assertEqual([e for e in errors if "dialogue window" in e], [])

    def test_global_fallback_when_no_rule_matches(self):
        errors = self._errors(
            {"max_line_chars": 12, "max_line_chars_rules": [{"file": "zzz.rpy", "max": 5}]},
            "scripts/day9.rpy")
        self.assertTrue(any("dialogue window" in e for e in errors), errors)

    def test_first_matching_rule_wins(self):
        rules = [{"file": "*.rpy", "max": 5}, {"file": "day1.rpy", "max": 1000}]
        errors = self._errors({"max_line_chars_rules": rules}, "scripts/day1.rpy")
        self.assertTrue(any("dialogue window" in e for e in errors), errors)

    def test_bare_name_mask_matches(self):
        rules = [{"file": "day1.rpy", "max": 10}]
        errors = self._errors({"max_line_chars_rules": rules}, "day1.rpy")
        self.assertTrue(any("dialogue window" in e for e in errors), errors)


class ContextAfterTests(unittest.TestCase):
    def _run(self, items, context_after=None, fail_full_twice=False):
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append(payload)
            if fail_full_twice and len(payload["lines"]) == len(items) and len(calls) <= 2:
                raise ValueError("count mismatch")
            return {row["id"]: "новий текст" for row in payload["lines"]}

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            P.translate_batch({}, "", items, [], 3, failures,
                              context_after=context_after)
        return calls

    def test_context_after_reaches_payload(self):
        item = _item("Hello there.")
        ca = [{"speaker": "narrator", "en": "Next line.", "uk": ""}]
        calls = self._run([item], context_after=ca)
        self.assertEqual(calls[0].get("context_after"), ca)

    def test_absent_when_disabled(self):
        item = _item("Hello there.")
        calls = self._run([item], context_after=None)
        self.assertNotIn("context_after", calls[0])
        calls = self._run([item], context_after=[])
        self.assertNotIn("context_after", calls[0])

    def test_recursive_split_preserves_context_after(self):
        items = [_item("Bad %d." % i, key=str(i)) for i in range(4)]
        ca = [{"speaker": "narrator", "en": "Next line.", "uk": ""}]
        calls = self._run(items, context_after=ca, fail_full_twice=True)
        self.assertEqual(calls[0].get("context_after"), ca)
        self.assertTrue(all("context_after" in call for call in calls), calls)


if __name__ == "__main__":
    unittest.main()
