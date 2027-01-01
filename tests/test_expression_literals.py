"""GPU-free regressions for literals inside Ren'Py interpolation tokens."""
import unittest
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P


TOKEN = "['first' if _return[1]==0 else 'second' if _return[1]==1 else 'last']"
TRANSLATED = "['перше' if _return[1]==0 else 'друге' if _return[1]==1 else 'останнє']"


class ExpressionLiteralTests(unittest.TestCase):
    def test_nested_expression_literals_and_replacement(self):
        literals = P.expression_literals(TOKEN)
        self.assertEqual([entry[3] for entry in literals], ["first", "second", "last"])
        for start, end, _quote, content in literals:
            self.assertEqual(TOKEN[start:end], content)
        replaced = P.replace_expression_literals(TOKEN, {
            "first": "перше", "second": "друге", "last": "останнє",
        })
        self.assertEqual(replaced, TRANSLATED)
        self.assertEqual(P._expression_skeleton(TOKEN), P._expression_skeleton(replaced))

    def test_quotes_empty_and_non_letter_literals(self):
        token = '["last" if flag else \'\' if other else \'123\']'
        self.assertEqual([entry[3] for entry in P.expression_literals(token)], ["last"])
        self.assertEqual(
            P.replace_expression_literals(token, {"last": "останнє"}),
            '["останнє" if flag else \'\' if other else \'123\']',
        )

    def test_double_open_bracket_escape_is_untouched(self):
        token = "[[qiu.they]"
        self.assertEqual(P.expression_literals(token), [])
        self.assertEqual(P.replace_expression_literals(token, {"qiu.they": "вони"}), token)

    def test_punctuation_guard_and_escape_false_positive(self):
        source = "We lived with [opal.name] in [hometown]."
        bad = "Ми з [opal.name] довго жили в [hometown] ."
        good = "Ми з [opal.name] довго жили в [hometown]."
        errors = P.line_errors(source, bad, manual=True)
        self.assertTrue(any("пробіл перед пунктуацією" in error for error in errors), errors)
        self.assertEqual(P.line_errors(source, good, manual=True), [])
        _masked, tokens = P.protect(source)
        with self.assertRaisesRegex(ValueError, "пробіл перед пунктуацією"):
            P.restore(bad, source, tokens)
        escaped_source = "Example, [[qiu.they] will output they"
        escaped_uk = "Наприклад, [[qiu.they] виведе they"
        self.assertEqual(P.line_errors(escaped_source, escaped_uk, manual=True), [])

    def test_translate_batch_uses_separate_literal_request(self):
        source = "Place " + TOKEN + " here."
        item = P.Item("expr", source, "narrator", 0, (0, 0), "")
        calls = []

        def fake_ask(_cfg, _glossary, payload, **kwargs):
            calls.append(payload)
            if payload.get("expression_literals"):
                self.assertEqual([row["en"] for row in payload["lines"]],
                                 ["first", "second", "last"])
                return {"0": "перше", "1": "друге", "2": "останнє"}
            return {"0": "Місце [[VAR_0]] тут."}

        failures, notes = [], {}
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch({}, "", [item], [], 1, failures, notes=notes)
        self.assertEqual(len(calls), 2)
        self.assertEqual(failures, [])
        self.assertIn(TRANSLATED, result["expr"])
        self.assertEqual(P.line_errors(source, result["expr"], manual=True), [])

    def test_apostrophe_in_literal_is_escaped(self):
        token = "[p.term('child')]"
        replaced = P.replace_expression_literals(token, {"child": "м'яч"})
        self.assertEqual(replaced, "[p.term('м\\'яч')]")
        self.assertEqual(P._expression_skeleton(token), P._expression_skeleton(replaced))
        compile(replaced[1:-1], "<renpy-expression>", "eval")

    def test_literal_request_failure_keeps_token_and_note(self):
        source = "Place " + TOKEN + " here."
        item = P.Item("expr", source, "narrator", 0, (0, 0), "")

        def fake_ask(_cfg, _glossary, payload, **kwargs):
            if payload.get("expression_literals"):
                raise ValueError("literal backend unavailable")
            return {"0": "Місце [[VAR_0]] тут."}

        failures, notes = [], {}
        main_notes = []
        original_fake_ask = fake_ask
        def recording_ask(cfg, glossary, payload, **kwargs):
            if not payload.get("expression_literals"):
                main_notes.append(payload["lines"][0].get("note", ""))
            return original_fake_ask(cfg, glossary, payload)
        with mock.patch.object(P, "ask_llm", side_effect=recording_ask):
            result = P.translate_batch({}, "", [item], [], 1, failures, notes=notes)
        self.assertEqual(result, {})
        self.assertEqual(len(failures), 1)
        self.assertIs(failures[0][0], item)
        self.assertIn("literal backend unavailable", failures[0][1])
        self.assertNotIn(item.key, result)
        self.assertIn("literal backend unavailable", main_notes[0])


if __name__ == "__main__":
    unittest.main()