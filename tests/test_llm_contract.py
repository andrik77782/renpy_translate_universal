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


def _response(texts, usage=None, legacy=None):
    """Fake response body. Default: {"translations": {id: text}} keyed by the
    exact line id (new anti-shift contract); legacy="array" keeps the older
    ordered string array; legacy=True keeps the oldest {"id", "uk"} rows; a
    dict passed as texts is used verbatim so tests can inject broken key sets."""
    if legacy is True:
        rows = [{"id": str(i), "uk": text} for i, text in enumerate(texts)]
    elif legacy:
        rows = list(texts)
    elif isinstance(texts, dict):
        rows = texts
    else:
        rows = {str(i): text for i, text in enumerate(texts)}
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

    def test_schema_requests_object_keyed_by_line_id(self):
        payload = {"lines": [{"id": "0", "en": "Hi"}, {"id": "1", "en": "Bye"}]}
        got, body, _out = self._ask([_response(["Привіт", "Бувай"])], payload)
        self.assertEqual(got, {"0": "Привіт", "1": "Бувай"})
        schema = body["response_format"]["json_schema"]["schema"]
        items = schema["properties"]["translations"]
        self.assertEqual(items["type"], "object")
        self.assertEqual(items["required"], ["0", "1"])
        self.assertEqual(items["properties"],
                         {"0": {"type": "string"}, "1": {"type": "string"}})
        self.assertFalse(items["additionalProperties"])
        self.assertNotIn("enum", json.dumps(body["response_format"]))

    def test_legacy_id_rows_are_still_accepted(self):
        payload = {"lines": [{"id": "0", "en": "Hi"}, {"id": "1", "en": "Bye"}]}
        got, _body, _out = self._ask([_response(["Привіт", "Бувай"], legacy=True)], payload)
        self.assertEqual(got, {"0": "Привіт", "1": "Бувай"})

    def test_legacy_string_array_still_accepted(self):
        payload = {"lines": [{"id": "0", "en": "Hi"}, {"id": "1", "en": "Bye"}]}
        got, _body, _out = self._ask(
            [_response(["Привіт", "Бувай"], legacy="array")], payload)
        self.assertEqual(got, {"0": "Привіт", "1": "Бувай"})

    def test_object_with_missing_or_extra_key_raises(self):
        payload = {"lines": [{"id": "0", "en": "Hi"}, {"id": "1", "en": "Bye"}]}
        for rows in ({"0": "Привіт"},
                     {"0": "Привіт", "1": "Бувай", "2": "лишок"}):
            with self.assertRaises(ValueError):
                with mock.patch.object(P.urllib.request, "build_opener") as build:
                    build.return_value.open.side_effect = [_response(rows)]
                    with contextlib.redirect_stdout(io.StringIO()):
                        P.ask_llm(_cfg(), "{}", payload)

    def test_row_count_mismatch_raises(self):
        payload = {"lines": [{"id": "0", "en": "Hi"}, {"id": "1", "en": "Bye"}]}
        with self.assertRaises(ValueError):
            with mock.patch.object(P.urllib.request, "build_opener") as build:
                build.return_value.open.side_effect = [_response(["Привіт"])]
                with contextlib.redirect_stdout(io.StringIO()):
                    P.ask_llm(_cfg(), "{}", payload)

    def test_system_prompt_declares_object_answer(self):
        self.assertIn('{"translations": {"0": "translation 1", "1": "translation 2"}}',
                      P.SYSTEM)
        self.assertNotIn('{"translations": ["translation 1", "translation 2"]}', P.SYSTEM)
        self.assertIn('exactly the ids of "lines" as keys', P.SYSTEM)

    def test_system_prompt_keeps_placeholders_nominative(self):
        self.assertIn("[persistent.da]", P.SYSTEM)
        self.assertIn("nominative case", P.SYSTEM)
        self.assertIn("never use them as the object of a verb", P.SYSTEM)
        self.assertIn("nominative subject", P.SYSTEM)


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
