"""GPU-free tests for the deterministic batch gate in translate_batch."""
import json, unittest
from io import BytesIO
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P

INTERP_GLOSSARY = json.dumps({
    "interpolations": {
        "persistent.mom": {"uk": "дочка", "gender": "f"},
        "persistent.dad": {"uk": "батько", "gender": "m"},
    },
})


class BatchGateTests(unittest.TestCase):
    def _run(self, source, responses, glossary="", cfg=None, speaker="narrator",
             retries=3):
        item = P.Item("k", source, speaker, 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append(payload)
            return responses[min(len(calls) - 1, len(responses) - 1)]

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch(cfg or {}, glossary, [item], [], retries, failures)
        return item, result, calls, failures

    def test_declined_modifier_before_placeholder_is_rejected_then_fixed(self):
        responses = [
            {"0": "Твоєю [[VAR_0]] тут."},   # declined pronoun -> gate rejects
            {"0": "[[VAR_0]] — тут."},        # nominative -> accepted
        ]
        item, result, calls, failures = self._run(
            "Your [persistent.mom] is here.", responses, glossary=INTERP_GLOSSARY)
        self.assertEqual(len(calls), 2)
        note = calls[1]["lines"][0].get("note", "")
        self.assertIn("uninflected noun", note)
        self.assertIn("[persistent.mom]", note)
        self.assertEqual(result["k"], "[persistent.mom] — тут.")
        self.assertEqual(failures, [])

    def test_preposition_before_placeholder_is_rejected(self):
        item = P.Item("k", "From your [persistent.dad].", "narrator", 0, (0, 0), "")
        errors = P.draft_gate_errors(
            item, "від [persistent.dad].", {}, json.dumps(
                {"interpolations": {"persistent.dad": "батько"}}))
        self.assertTrue(any("preposition" in e for e in errors), errors)
        # A bare/nominative use is fine.
        self.assertEqual(P.draft_gate_errors(
            item, "[persistent.dad] — це він.", {},
            json.dumps({"interpolations": {"persistent.dad": "батько"}})), [])

    def test_nominative_forms_pass_without_extra_retry(self):
        responses = [{"0": "Твоя [[VAR_0]] тут."}]
        item, result, calls, failures = self._run(
            "Your [persistent.mom] is here.", responses, glossary=INTERP_GLOSSARY)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["k"], "Твоя [persistent.mom] тут.")
        self.assertEqual(failures, [])

    def test_forbidden_uk_rejects_wrong_word_and_retry_fixes_it(self):
        glossary = json.dumps({"forbidden_uk": [
            {"en": "cum", "uk": "пісн", "note": "cum = сперма, не «пісня»"}]})
        responses = [{"0": "Ось іде пісня."}, {"0": "Ось іде сперма."}]
        item, result, calls, failures = self._run("Here comes cum.", responses,
                                                  glossary=glossary)
        self.assertEqual(len(calls), 2)
        self.assertIn("сперма", calls[1]["lines"][0].get("note", ""))
        self.assertEqual(result["k"], "Ось іде сперма.")

    def test_forbidden_uk_bad_regex_is_ignored_and_absent_en_applies(self):
        glossary = json.dumps({"forbidden_uk": [
            {"en": "[невалід", "uk": "хтось"},          # invalid regex -> skipped
            {"uk": "заборонене слово"}]})                # no en -> applies to uk
        item = P.Item("k", "Any source.", "narrator", 0, (0, 0), "")
        errors = P.draft_gate_errors(item, "заборонене слово тут", {}, glossary)
        self.assertTrue(errors)
        self.assertEqual(P.draft_gate_errors(item, "звичайний текст", {}, glossary), [])

    def test_speaker_gender_mismatch_is_rejected(self):
        glossary = '{"speaker_gender": {"f": ["S"]}}'
        responses = [{"0": "я запитав."}, {"0": "я запитала."}]
        item, result, calls, failures = self._run(
            "I asked.", responses, glossary=glossary, speaker="S")
        self.assertEqual(len(calls), 2)
        self.assertIn("Speaker gender", calls[1]["lines"][0].get("note", ""))
        self.assertEqual(result["k"], "я запитала.")

    def test_unknown_speaker_code_is_not_blocked(self):
        glossary = '{"speaker_gender": {"f": ["S"]}}'
        item, result, calls, failures = self._run(
            "I asked.", [{"0": "я запитав."}], glossary=glossary, speaker="X")
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["k"], "я запитав.")

    def test_max_line_chars_rejects_long_and_accepts_short(self):
        cfg = {"max_line_chars": 12}
        responses = [
            {"0": "Довгий текст, що не влазить у вікно діалогу."},
            {"0": "Коротко."},
        ]
        item, result, calls, failures = self._run("Say something.", responses, cfg=cfg)
        self.assertEqual(len(calls), 2)
        self.assertIn("dialogue window", calls[1]["lines"][0].get("note", ""))
        self.assertEqual(result["k"], "Коротко.")

    def test_max_line_chars_zero_disables_and_tags_do_not_count(self):
        item = P.Item("k", "Say {b}something{/b} now.", "narrator", 0, (0, 0), "")
        cfg = {"max_line_chars": 8}
        self.assertTrue(P.draft_gate_errors(
            item, "Кажи {b}довгий текст{/b} зараз.", cfg, ""))
        self.assertEqual(P.draft_gate_errors(item, "Кажи {b}ок{/b}", cfg, ""), [])
        self.assertEqual(P.draft_gate_errors(
            item, "Кажи {b}довгий текст{/b}", {"max_line_chars": 0}, ""), [])

    def test_mixed_script_token_is_rejected(self):
        responses = [{"0": "квіuіuє."}, {"0": "цвіте."}]
        item, result, calls, failures = self._run("The flower blooms.", responses)
        self.assertEqual(len(calls), 2)
        self.assertIn("Mixed-script", calls[1]["lines"][0].get("note", ""))
        self.assertEqual(result["k"], "цвіте.")

    def test_pure_latin_token_is_not_flagged(self):
        item = P.Item("k", "Play EPB now.", "narrator", 0, (0, 0), "")
        self.assertEqual(
            P.draft_gate_errors(item, "Грайте EPB.", {}, ""), [])

    def test_latin_garbage_token_is_rejected_then_fixed(self):
        responses = [
            {"0": "lines_count_check_fix_logic_not_needed_but_following_rules"},
            {"0": "Продовжуй."},
        ]
        item, result, calls, failures = self._run("Continue.", responses)
        self.assertEqual(len(calls), 2)
        note = calls[1]["lines"][0].get("note", "")
        self.assertIn("Latin", note)
        self.assertIn("lines_count_check", note)
        self.assertEqual(result["k"], "Продовжуй.")
        self.assertEqual(failures, [])

    def test_pure_latin_name_from_source_passes(self):
        item = P.Item("k", "Shani!!", "narrator", 0, (0, 0), "")
        # A name kept from the source is fine as long as the line is translated.
        self.assertEqual(P.draft_gate_errors(item, "Ось іде Shani!", {}, ""), [])

    def test_latin_word_present_in_source_is_not_flagged(self):
        item = P.Item("k", "Play EPB now.", "narrator", 0, (0, 0), "")
        self.assertEqual(P.draft_gate_errors(item, "Грайте EPB зараз.", {}, ""), [])

    def test_latin_tokens_inside_tags_and_placeholders_are_ignored(self):
        item = P.Item("k", "Continue {i}[qiu.name]{/i}.", "narrator", 0, (0, 0), "")
        self.assertEqual(
            P.draft_gate_errors(item, "Продовж {i}[qiu.name]{/i}.", {}, ""), [])

    def test_interpolation_v2_wider_case_check(self):
        glossary = json.dumps({"interpolations": {"persistent.da": "дочка",
                                                  "persistent.mom": "мати"}})
        da_item = P.Item("k1", "Your [persistent.da] is here.", "narrator", 0, (0, 0), "")
        mom_item = P.Item("k2", "Your [persistent.mom] is here.", "narrator", 1, (0, 0), "")

        def da_errors(uk):
            return P.draft_gate_errors(da_item, uk, {}, glossary)

        def mom_errors(uk):
            return P.draft_gate_errors(mom_item, uk, {}, glossary)

        # Noun in instrumental case before the placeholder -> reject.
        self.assertTrue(any("поведінкою" in e for e in
                            da_errors("дивна поведінкою [persistent.da].")))
        # Explicit unsafe plural forms -> reject.
        self.assertTrue(any("мої" in e for e in da_errors("мої [persistent.da].")))
        # Existing declined form (already covered, must stay rejected).
        self.assertTrue(any("твоєю" in e for e in
                            mom_errors("твоєю [persistent.mom].")))
        # Nominative and safe particles pass.
        self.assertEqual(mom_errors("твоя [persistent.mom]."), [])
        self.assertEqual(mom_errors("як [persistent.mom]."), [])
        self.assertEqual(mom_errors("одна [persistent.mom]."), [])

    def test_interpolation_window_separators_and_relative_after(self):
        glossary = json.dumps({"interpolations": {
            "persistent.da": {"uk": "дочка", "gender": "f"}}})
        item = P.Item("k", "Visit your [persistent.da].", "narrator", 0, (0, 0), "")

        def errors(uk):
            return P.draft_gate_errors(item, uk, {}, glossary)

        # Declined adjective before the placeholder separated by a dash.
        pre = errors("Відвідати старшу — [persistent.da].")
        self.assertTrue(any("старшу" in e for e in pre), pre)
        # Declined relative pronoun right after the placeholder.
        post = errors("Ігноруючи [persistent.da], яку я любила.")
        self.assertTrue(any("після" in e and "яку" in e for e in post), post)
        # «що його»/«що її» after the placeholder are declined too.
        self.assertTrue(errors("[persistent.da], що його видно здалеку."))
        self.assertTrue(errors("[persistent.da], що її шукають."))
        # An infinitive before the placeholder may start a new clause.
        self.assertEqual(errors("Відвідати [persistent.da] — вона старша."), [])
        # Nominative relative pronoun after the placeholder is fine.
        self.assertEqual(errors("[persistent.da], яка тут."), [])

    def test_interpolation_gate_no_false_positives(self):
        glossary = json.dumps({"interpolations": {
            "persistent.da": {"uk": "дочка", "gender": "f"},
            "persistent.dad": {"uk": "батько", "gender": "m"},
            "persistent.mom": {"uk": "мати", "gender": "f"}}})

        def errors(item, uk):
            return P.draft_gate_errors(item, uk, {}, glossary)

        # «дякую» (a verb ending in -ю) before a placeholder must pass.
        dad_item = P.Item("k1", "Thanks, [persistent.dad]. See you!",
                          "narrator", 0, (0, 0), "")
        self.assertEqual(
            errors(dad_item, "Дякую, [persistent.dad]. До зустрічі!"), [])
        # A plain past-tense verb before the placeholder passes too.
        da_item = P.Item("k2", "Have you seen [persistent.da]?",
                         "narrator", 0, (0, 0), "")
        self.assertEqual(errors(da_item, "Ти бачив [persistent.da]?"), [])
        # The -шу suffix rule still catches declined adjectives.
        self.assertTrue(any("старшу" in e for e in
                            errors(da_item, "Відвідати старшу — [persistent.da].")))
        # A declined pronoun with an «ою» ending is still rejected.
        mom_item = P.Item("k3", "With your [persistent.mom].",
                          "narrator", 0, (0, 0), "")
        self.assertTrue(any("твоєю" in e for e in
                            errors(mom_item, "з твоєю [persistent.mom].")))
        # Short declined forms from the explicit set are rejected.
        self.assertTrue(any("цю" in e for e in
                            errors(da_item, "цю [persistent.da].")))

    def test_unrendered_glyphs_are_rejected(self):
        item = P.Item("k", "Hello.", "narrator", 0, (0, 0), "")
        self.assertTrue(any("U+FFFD" in e for e in
                            P.draft_gate_errors(item, "Привіт\ufffd", {}, "")))
        self.assertTrue(any("□" in e for e in
                            P.draft_gate_errors(item, "Привіт □□", {}, "")))
        self.assertEqual(P.draft_gate_errors(item, "Привіт.", {}, ""), [])

    def test_persistent_failure_goes_to_failures_not_result(self):
        responses = [{"0": "Твоєю [[VAR_0]] тут."}]
        item, result, calls, failures = self._run(
            "Your [persistent.mom] is here.", responses,
            glossary=INTERP_GLOSSARY, retries=2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result, {})
        self.assertEqual(len(failures), 1)
        self.assertIn("uninflected noun", failures[0][1])

    def test_successful_batch_does_not_retry(self):
        item, result, calls, failures = self._run(
            "Your [persistent.mom] is here.", [{"0": "[[VAR_0]] — тут."}],
            glossary=INTERP_GLOSSARY)
        self.assertEqual(len(calls), 1)
        self.assertEqual(failures, [])
        self.assertIn("persistent.mom", result["k"])


class InterpolationRuleTests(unittest.TestCase):
    def test_rules_only_for_placeholders_present_in_payload(self):
        payload = {"lines": [{"id": "0", "en": "x [[VAR_0]] y",
                              "vars": {"[[VAR_0]]": "[persistent.mom]"}}]}
        text = P.interpolation_rules(INTERP_GLOSSARY, payload)
        self.assertIn("[persistent.mom]", text)
        self.assertNotIn("persistent.dad", text)
        self.assertIn("дочка", text)

    def test_rules_for_literal_en_and_empty_cases(self):
        payload = {"lines": [{"id": "0", "en": "x [persistent.mom] y"}]}
        self.assertIn("[persistent.mom]", P.interpolation_rules(INTERP_GLOSSARY, payload))
        self.assertEqual(P.interpolation_rules("{}", payload), "")
        nothing = {"lines": [{"id": "0", "en": "plain text"}]}
        self.assertEqual(P.interpolation_rules(INTERP_GLOSSARY, nothing), "")
        self.assertEqual(P.interpolation_rules(INTERP_GLOSSARY, {"lines": []}), "")

    def test_ask_llm_adds_rule_only_for_matching_payload(self):
        translated = {"translations": ["Привіт"]}
        response = json.dumps({"choices": [{"message": {"content":
            json.dumps(translated)}}]}).encode("utf-8")
        opener = mock.Mock()
        opener.open.side_effect = [BytesIO(response), BytesIO(response)]
        cfg = {"retries": 1, "llm": {
            "base_url": "http://local/v1", "model": "m", "json_schema": False}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P, "_last_request", 0.0):
            P.ask_llm(cfg, INTERP_GLOSSARY,
                      {"lines": [{"id": "0", "en": "x [persistent.mom] y"}]})
            P.ask_llm(cfg, INTERP_GLOSSARY, {"lines": [{"id": "0", "en": "x"}]})
        bodies = [json.loads(call.args[0].data.decode("utf-8"))
                  for call in opener.open.call_args_list]
        self.assertIn("Interpolation placeholders", bodies[0]["messages"][0]["content"])
        self.assertNotIn("Interpolation placeholders",
                         bodies[1]["messages"][0]["content"])


if __name__ == "__main__":
    unittest.main()
