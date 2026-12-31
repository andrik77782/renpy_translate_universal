"""GPU-free tests for the translation request contract and per-request stats."""
import contextlib
import io
import itertools
import json
import unittest
from unittest import mock

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from tests import _bootstrap  # noqa: F401

import pipeline as P


def _response(texts, usage=None, legacy=False):
    rows = ([{"id": str(i), "uk": text} for i, text in enumerate(texts)]
            if legacy else list(texts))
    payload = {"translations": rows}
    obj = {"choices": [{"message": {"content": json.dumps(payload)}}]}
    if usage is not None:
        obj["usage"] = usage
    return io.BytesIO(json.dumps(obj).encode("utf-8"))


def _cfg(retries=1):
    return {"retries": retries, "llm": {
        "base_url": "http://local/v1", "model": "primary", "json_schema": True}}


class RequestContractTests(unittest.TestCase):
    def _ask(self, responses, payload, cfg=None):
        opener = mock.Mock()
        opener.open.side_effect = responses
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            got = P.ask_llm(cfg or _cfg(), "{}", payload)
        body = json.loads(opener.open.call_args.args[0].data.decode("utf-8"))
        return got, body, out.getvalue()

    def test_schema_requests_ordered_array_of_strings(self):
        payload = {"lines": [{"id": "0", "en": "Hi"}, {"id": "1", "en": "Bye"}]}
        got, body, _out = self._ask([_response(["Привіт", "Бувай"])], payload)
        self.assertEqual(got, {"0": "Привіт", "1": "Бувай"})
        schema = body["response_format"]["json_schema"]["schema"]
        items = schema["properties"]["translations"]
        self.assertEqual(items["items"], {"type": "string"})
        self.assertEqual(items["minItems"], 2)
        self.assertEqual(items["maxItems"], 2)
        self.assertNotIn("enum", json.dumps(body["response_format"]))

    def test_legacy_id_rows_are_still_accepted(self):
        payload = {"lines": [{"id": "0", "en": "Hi"}, {"id": "1", "en": "Bye"}]}
        got, _body, _out = self._ask([_response(["Привіт", "Бувай"], legacy=True)], payload)
        self.assertEqual(got, {"0": "Привіт", "1": "Бувай"})

    def test_row_count_mismatch_raises(self):
        payload = {"lines": [{"id": "0", "en": "Hi"}, {"id": "1", "en": "Bye"}]}
        with self.assertRaises(ValueError):
            with mock.patch.object(P.urllib.request, "build_opener") as build:
                build.return_value.open.side_effect = [_response(["Привіт"])]
                with contextlib.redirect_stdout(io.StringIO()):
                    P.ask_llm(_cfg(), "{}", payload)

    def test_system_prompt_declares_array_answer(self):
        self.assertIn('{"translations": ["translation 1", "translation 2"]}', P.SYSTEM)
        self.assertNotIn('"id": "1", "uk"', P.SYSTEM)


class StatsLineTests(unittest.TestCase):
    def test_stats_line_reports_tokens_and_attempts(self):
        usage = {"prompt_tokens": 300, "completion_tokens": 120}
        opener = mock.Mock()
        opener.open.side_effect = [
            P.urllib.error.HTTPError("http://local", 500, "err", {}, io.BytesIO(b"boom")),
            _response(["Привіт"], usage=usage),
        ]
        payload = {"lines": [{"id": "0", "en": "Hi"}]}
        # Coarse Windows clock can report 0.0 s; a fake clock keeps tok/s deterministic.
        ticks = itertools.count(0, 1.0)
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep"), \
                mock.patch.object(P.time, "monotonic", side_effect=lambda: next(ticks)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            P.ask_llm(_cfg(retries=2), "{}", payload)
        line = [row for row in out.getvalue().splitlines() if row.startswith("LLM primary:")][0]
        self.assertIn("рядків 1", line)
        self.assertIn("prompt 300", line)
        self.assertIn("completion 120", line)
        self.assertIn("ток/с", line)
        self.assertIn("спроб 2", line)

    def test_stats_line_without_usage_still_written(self):
        payload = {"lines": [{"id": "0", "en": "Hi"}]}
        opener = mock.Mock()
        opener.open.side_effect = [_response(["Привіт"])]
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            P.ask_llm(_cfg(), "{}", payload)
        line = [row for row in out.getvalue().splitlines() if row.startswith("LLM primary:")][0]
        self.assertIn("рядків 1", line)
        self.assertNotIn("prompt", line)
        self.assertNotIn("спроб", line)

    def test_format_stats_line_uses_completion_speed(self):
        line = P.format_stats_line("m", 40, 2.0, {"prompt_tokens": 1000,
                                                "completion_tokens": 400}, 1)
        self.assertEqual(line, "LLM m: рядків 40 2.0 с prompt 1000 completion 400 200.0 ток/с")


if __name__ == "__main__":
    unittest.main()
