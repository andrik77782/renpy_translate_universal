"""GPU-free tests: previous_uk retry payload and llm.retry_temperature."""
import contextlib, io, json, unittest
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P

INTERP_GLOSSARY = json.dumps({
    "interpolations": {
        "persistent.mom": {"uk": "дочка", "gender": "f"},
    },
})


class PreviousUkPayloadTests(unittest.TestCase):
    def test_retry_payload_carries_previous_uk_and_note(self):
        items = [
            P.Item("bad", "Your [persistent.mom] is here.", "narrator", 0, (0, 0), ""),
            P.Item("good", "They walked.", "narrator", 1, (0, 0), ""),
        ]
        responses = [
            {"0": "Твоєю [[VAR_0]] тут.", "1": "Він пішов."},
            {"0": "[[VAR_0]] — тут."},
        ]
        payloads, temps = [], []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            payloads.append(payload)
            temps.append(temperature)
            response = responses[min(len(payloads) - 1, len(responses) - 1)]
            return {row["id"]: response[row["id"]] for row in payload["lines"]}

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask):
            result = P.translate_batch({}, INTERP_GLOSSARY, items, [], 3, failures)
        # First attempt: no previous_uk anywhere; good line accepted at once.
        self.assertNotIn("previous_uk", payloads[0]["lines"][0])
        self.assertNotIn("previous_uk", payloads[0]["lines"][1])
        # Second attempt: only the rejected line, with previous_uk + note.
        self.assertEqual(len(payloads[1]["lines"]), 1)
        retry_line = payloads[1]["lines"][0]
        self.assertIn("Твоєю", retry_line["previous_uk"])
        self.assertIn("[persistent.mom]", retry_line["previous_uk"])
        self.assertIn("uninflected noun", retry_line["note"])
        # The good line never sees previous_uk and stays in the result.
        self.assertEqual(result["good"], "Він пішов.")
        self.assertEqual(result["bad"], "[persistent.mom] — тут.")
        self.assertEqual(failures, [])
        # Retries ask for the default retry temperature.
        self.assertIsNone(temps[0])
        self.assertEqual(temps[1], 0.7)

    def test_always_bad_candidate_fails_with_previous_uk(self):
        item = P.Item("k", "Hello there.", "narrator", 0, (0, 0), "")
        payloads = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            payloads.append(payload)
            return {"0": "Перший варіант"}

        def fake_restore(translated, *_args):
            raise ValueError("зламаний синтаксис")

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask), \
                mock.patch.object(P, "restore", side_effect=fake_restore):
            result = P.translate_batch({}, "", [item], [], 2, failures)
        self.assertEqual(result, {})
        self.assertEqual(len(payloads), 2)
        self.assertNotIn("previous_uk", payloads[0]["lines"][0])
        self.assertEqual(payloads[1]["lines"][0]["previous_uk"], "Перший варіант")
        self.assertIn("зламаний синтаксис", payloads[1]["lines"][0]["note"])
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0][0].key, "k")

    def test_recursive_split_preserves_previous_uk(self):
        items = [P.Item(str(i), "Bad %d." % i, "narrator", i, (0, 0), "")
                 for i in range(4)]
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            calls.append((payload, temperature))
            if len(payload["lines"]) == 4:
                if len(calls) in (1, 3):
                    raise ValueError("count mismatch")
                return {row["id"]: "старий текст" for row in payload["lines"]}
            return {row["id"]: "новий текст" for row in payload["lines"]}

        def fake_restore(translated, *_args):
            if translated == "старий текст":
                raise ValueError("зламаний синтаксис")
            return translated

        failures = []
        with mock.patch.object(P, "ask_llm", side_effect=fake_ask), \
                mock.patch.object(P, "restore", side_effect=fake_restore):
            result = P.translate_batch({}, "", items, [], 3, failures)
        # Halves must carry previous_uk for the rejected keys.
        half_calls = [(payload, temperature) for payload, temperature in calls
                      if len(payload["lines"]) == 2]
        self.assertEqual(len(half_calls), 2)
        for payload, _temperature in half_calls:
            for row in payload["lines"]:
                self.assertEqual(row["previous_uk"], "старий текст")
        self.assertEqual(set(result), {"0", "1", "2", "3"})
        self.assertEqual(set(result.values()), {"новий текст"})
        self.assertEqual(failures, [])


class RetryTemperatureTests(unittest.TestCase):
    def _run(self, llm):
        cfg = {"llm": llm}
        temps = []

        def fake_ask(_cfg, _glossary, payload, temperature=None, **kwargs):
            temps.append(temperature)
            return {"0": "bad"}

        with mock.patch.object(P, "ask_llm", side_effect=fake_ask), \
                mock.patch.object(P, "restore",
                                  side_effect=ValueError("зламаний синтаксис")):
            P.translate_batch(cfg, "", [P.Item("k", "Hello.", "narrator", 0,
                                               (0, 0), "")], [], 2, [])
        return temps

    def test_missing_retry_temperature_defaults_to_0_7(self):
        temps = self._run({"base_url": "http://localhost/v1", "model": "m"})
        self.assertEqual(temps, [None, 0.7])

    def test_explicit_zero_retry_temperature_is_honoured(self):
        temps = self._run({"base_url": "http://localhost/v1", "model": "m",
                           "retry_temperature": 0})
        self.assertEqual(temps, [None, 0])

    def test_custom_retry_temperature_is_honoured(self):
        temps = self._run({"base_url": "http://localhost/v1", "model": "m",
                           "retry_temperature": 0.5})
        self.assertEqual(temps, [None, 0.5])

    def test_ask_llm_forwards_temperature_to_model(self):
        cfg = {"llm": {"base_url": "http://localhost/v1", "model": "m",
                       "temperature": 0.3}}
        payload = {"lines": [{"id": "0"}]}
        with mock.patch.object(P, "_ask_llm_model",
                               return_value={"0": "ок"}) as model:
            P.ask_llm(cfg, "{}", payload)
            self.assertIsNone(model.call_args.kwargs["temperature"])
            P.ask_llm(cfg, "{}", payload, temperature=0.7)
            self.assertEqual(model.call_args.kwargs["temperature"], 0.7)

    def test_model_body_uses_override_and_default_temperature(self):
        response = json.dumps({"choices": [{"message": {"content": json.dumps(
            {"translations": ["ок"]})}}]}).encode("utf-8")
        opener = mock.Mock()
        opener.open.side_effect = [io.BytesIO(response), io.BytesIO(response)]
        cfg = {"retries": 1, "llm": {"base_url": "http://local/v1", "model": "m",
                                     "temperature": 0.3, "json_schema": False}}
        payload = {"lines": [{"id": "0"}]}
        with mock.patch.object(P.urllib.request, "build_opener",
                               return_value=opener), \
                mock.patch.object(P, "_last_request", 0.0), \
                contextlib.redirect_stdout(io.StringIO()):
            P.ask_llm(cfg, "{}", payload)
            default_body = json.loads(opener.open.call_args.args[0].data)
            P.ask_llm(cfg, "{}", payload, temperature=0.7)
            override_body = json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(default_body["temperature"], 0.3)
        self.assertEqual(override_body["temperature"], 0.7)




class RetryReasoningEffortTests(unittest.TestCase):
    """attempt > 0 піднімає reasoning_effort для reasoning-моделей."""

    def _run(self, llm):
        cfg = {"llm": llm}
        calls = []

        def fake_ask(_cfg, _glossary, payload, temperature=None,
                     reasoning_effort=None, **kwargs):
            calls.append((temperature, reasoning_effort))
            return {"0": "bad"}

        with mock.patch.object(P, "ask_llm", side_effect=fake_ask), \
                mock.patch.object(P, "restore",
                                  side_effect=ValueError("зламаний синтаксис")):
            P.translate_batch(cfg, "", [P.Item("k", "Hello.", "narrator", 0,
                                               (0, 0), "")], [], 2, [])
        return calls

    def test_qwen_style_auto_low_on_retry(self):
        # Qwen-подібний cfg: extra_body має reasoning_effort -> ретрай "low".
        calls = self._run({"base_url": "http://localhost/v1", "model": "m",
                           "extra_body": {"reasoning_effort": "none"}})
        self.assertEqual(len(calls), 2)
        # Перша спроба — без temperature/reasoning kwarg.
        self.assertEqual(calls[0], (None, None))
        self.assertEqual(calls[1], (0.7, "low"))

    def test_explicit_retry_reasoning_effort_wins(self):
        calls = self._run({"base_url": "http://localhost/v1", "model": "m",
                           "extra_body": {"reasoning_effort": "none"},
                           "retry_reasoning_effort": "high"})
        self.assertEqual(calls[1], (0.7, "high"))

    def test_empty_retry_reasoning_effort_keeps_extra_body(self):
        # "" = не перевизначати; extra_body.zначення лишається чинним.
        calls = self._run({"base_url": "http://localhost/v1", "model": "m",
                           "extra_body": {"reasoning_effort": "none"},
                           "retry_reasoning_effort": ""})
        self.assertEqual(calls[1], (0.7, None))

    def test_none_retry_reasoning_effort_is_no_override(self):
        calls = self._run({"base_url": "http://localhost/v1", "model": "m",
                           "extra_body": {"reasoning_effort": "none"},
                           "retry_reasoning_effort": None})
        self.assertEqual(calls[1], (0.7, None))

    def test_gemma_compatible_no_reasoning_kwarg(self):
        # Немає ані extra_body.reasoning_effort, ані ключа -> ретрай без kwarg.
        calls = self._run({"base_url": "http://localhost/v1", "model": "m",
                           "extra_body": {"enable_thinking": False}})
        self.assertEqual(calls[1], (0.7, None))
        calls = self._run({"base_url": "http://localhost/v1", "model": "m"})
        self.assertEqual(calls[1], (0.7, None))

    def test_first_attempt_never_gets_reasoning_kwarg(self):
        # Навіть коли retry_reasoning_effort налаштовано, перша спроба чиста.
        calls = self._run({"base_url": "http://localhost/v1", "model": "m",
                           "retry_reasoning_effort": "low"})
        self.assertEqual(calls[0], (None, None))
        self.assertEqual(calls[1], (0.7, "low"))


class AskLlmReasoningEffortTests(unittest.TestCase):
    def test_ask_llm_forwards_reasoning_effort_only_when_set(self):
        cfg = {"llm": {"base_url": "http://localhost/v1", "model": "m",
                       "temperature": 0.3}}
        payload = {"lines": [{"id": "0"}]}
        with mock.patch.object(P, "_ask_llm_model",
                               return_value={"0": "ок"}) as model:
            P.ask_llm(cfg, "{}", payload)
            self.assertNotIn("reasoning_effort", model.call_args.kwargs)
            P.ask_llm(cfg, "{}", payload, reasoning_effort="low")
            self.assertEqual(model.call_args.kwargs["reasoning_effort"], "low")

    def test_model_body_reasoning_effort_overrides_extra_body(self):
        response = json.dumps({"choices": [{"message": {"content": json.dumps(
            {"translations": ["ок"]})}}]}).encode("utf-8")
        opener = mock.Mock()
        opener.open.side_effect = [io.BytesIO(response), io.BytesIO(response)]
        cfg = {"retries": 1, "llm": {"base_url": "http://local/v1",
                                     "model": "m", "temperature": 0.3,
                                     "json_schema": False,
                                     "extra_body": {"reasoning_effort": "none",
                                                    "enable_thinking": False}}}
        extra_before = dict(cfg["llm"]["extra_body"])
        with mock.patch.object(P.urllib.request, "build_opener",
                               return_value=opener), \
                mock.patch.object(P, "_last_request", 0.0), \
                contextlib.redirect_stdout(io.StringIO()):
            P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
            plain_body = json.loads(opener.open.call_args.args[0].data)
            P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]},
                      reasoning_effort="low")
            retry_body = json.loads(opener.open.call_args.args[0].data)
        # Перша спроба — тіло як з extra_body (reasoning_effort "none").
        self.assertEqual(plain_body["reasoning_effort"], "none")
        # Override перекриває extra_body на рівні тіла запиту.
        self.assertEqual(retry_body["reasoning_effort"], "low")
        self.assertEqual(retry_body["enable_thinking"], False)
        # extra_body у конфігу не змутований.
        self.assertEqual(cfg["llm"]["extra_body"], extra_before)
        self.assertEqual(extra_before["reasoning_effort"], "none")


if __name__ == "__main__":
    unittest.main()