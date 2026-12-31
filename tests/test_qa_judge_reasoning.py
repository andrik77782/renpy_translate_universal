"""GPU-free регресії: окремий reasoning_effort для QA-судді (llm.judge_reasoning_effort).

QA-суддя не має успадковувати extra_body.reasoning_effort перекладача ("none" у Qwen4):
якщо в cfg["llm"] є непорожній рядок judge_reasoning_effort, він перекриває значення
з extra_body у тілі запиту; інакше тіло лишається як раніше (зворотна сумісність).
"""
import unittest

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import qa_judge as Q


ROW = {"key": "k1", "file": "a.rpy", "line": 1, "speaker": "Qiu",
       "en": "Hello.", "uk": "Привіт."}


def body_for(llm):
    runner = Q.JudgeRunner({"llm": llm}, "local", "test-model", glossary={})
    return runner.body_for_batch([ROW])


class JudgeReasoningEffortTests(unittest.TestCase):
    def test_judge_reasoning_effort_overrides_extra_body_none(self):
        llm = {"extra_body": {"reasoning_effort": "none", "max_tokens": 4096},
               "judge_reasoning_effort": "low"}
        body = body_for(llm)
        self.assertEqual(body["reasoning_effort"], "low")
        # cfg не мутується
        self.assertEqual(llm["extra_body"], {"reasoning_effort": "none", "max_tokens": 4096})
        self.assertEqual(llm["judge_reasoning_effort"], "low")

    def test_missing_field_keeps_extra_body_value(self):
        llm = {"extra_body": {"reasoning_effort": "none"}}
        body = body_for(llm)
        self.assertEqual(body["reasoning_effort"], "none")

    def test_empty_string_field_keeps_extra_body_value(self):
        llm = {"extra_body": {"reasoning_effort": "none"},
               "judge_reasoning_effort": ""}
        body = body_for(llm)
        self.assertEqual(body["reasoning_effort"], "none")

    def test_whitespace_field_keeps_extra_body_value(self):
        llm = {"extra_body": {"reasoning_effort": "none"},
               "judge_reasoning_effort": "   "}
        body = body_for(llm)
        self.assertEqual(body["reasoning_effort"], "none")

    def test_explicit_high_value(self):
        llm = {"extra_body": {"reasoning_effort": "none"},
               "judge_reasoning_effort": "high"}
        body = body_for(llm)
        self.assertEqual(body["reasoning_effort"], "high")

    def test_value_is_stripped(self):
        llm = {"extra_body": {"reasoning_effort": "none"},
               "judge_reasoning_effort": "  low  "}
        body = body_for(llm)
        self.assertEqual(body["reasoning_effort"], "low")

    def test_judge_effort_without_extra_body(self):
        llm = {"judge_reasoning_effort": "low"}
        body = body_for(llm)
        self.assertEqual(body["reasoning_effort"], "low")

    def test_extra_body_dict_not_mutated(self):
        extra = {"reasoning_effort": "none"}
        body_for({"extra_body": extra, "judge_reasoning_effort": "low"})
        self.assertEqual(extra, {"reasoning_effort": "none"})

    def test_non_string_field_keeps_extra_body_value(self):
        llm = {"extra_body": {"reasoning_effort": "none"},
               "judge_reasoning_effort": 5}
        body = body_for(llm)
        self.assertEqual(body["reasoning_effort"], "none")


if __name__ == "__main__":
    unittest.main()
