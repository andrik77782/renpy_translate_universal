"""Tests for request-level model fallback, retry fix, and translation memory."""
import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P


def _response(text):
    payload = {"translations": [{"id": "0", "uk": text}]}
    raw = json.dumps({"choices": [{"message": {"content": json.dumps(payload)}}]})
    return io.BytesIO(raw.encode("utf-8"))


class FallbackTests(unittest.TestCase):
    def test_request_falls_back_to_next_model(self):
        opener = mock.Mock()
        opener.open.side_effect = [
            P.urllib.error.HTTPError(
                "http://local/v1/chat/completions", 400, "bad", {}, io.BytesIO(b"bad model")),
            _response("Привіт"),
        ]
        cfg = {"retries": 1, "llm": {
            "base_url": "http://local/v1", "model": "primary", "json_schema": False,
            "fallback_models": ["backup"]}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            got = P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        self.assertEqual(got, {"0": "Привіт"})
        self.assertEqual(opener.open.call_count, 2)
        bodies = [json.loads(call.args[0].data.decode("utf-8"))
                  for call in opener.open.call_args_list]
        self.assertEqual([body["model"] for body in bodies], ["primary", "backup"])

    def test_daily_quota_falls_back_without_sleeping(self):
        opener = mock.Mock()
        opener.open.side_effect = [
            P.urllib.error.HTTPError(
                "http://local", 429, "limited", {},
                io.BytesIO(b"Generate content requests per day limit exceeded")),
            _response("Так"),
        ]
        cfg = {"retries": 3, "llm": {
            "base_url": "http://local/v1", "model": "primary", "json_schema": False,
            "fallback_models": ["backup"]}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep") as sleep, \
                contextlib.redirect_stdout(io.StringIO()):
            got = P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        self.assertEqual(got, {"0": "Так"})
        self.assertEqual(opener.open.call_count, 2)
        sleep.assert_not_called()

    def test_all_fallback_models_fail_with_system_exit(self):
        opener = mock.Mock()
        opener.open.side_effect = P.urllib.error.HTTPError(
            "http://local", 400, "bad", {}, io.BytesIO(b"bad"))
        cfg = {"retries": 1, "llm": {
            "base_url": "http://local/v1", "model": "primary", "json_schema": False,
            "fallback_models": ["backup"]}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit) as exc:
            P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        self.assertIn("LLM", str(exc.exception))
        self.assertEqual(opener.open.call_count, 2)

    def test_fallback_dict_can_override_endpoint_and_key(self):
        opener = mock.Mock()
        opener.open.side_effect = [
            P.urllib.error.HTTPError("http://local", 400, "bad", {}, io.BytesIO(b"bad")),
            _response("Ок"),
        ]
        cfg = {"retries": 1, "llm": {
            "base_url": "http://local/v1", "model": "primary", "json_schema": False,
            "fallback_models": [{"base_url": "http://other/v1", "model": "backup",
                                 "api_key": "secret"}]}}
        with mock.patch.object(P.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(P.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            P.ask_llm(cfg, "{}", {"lines": [{"id": "0"}]})
        second = opener.open.call_args_list[1].args[0]
        self.assertEqual(second.full_url, "http://other/v1/chat/completions")
        self.assertEqual(second.get_header("Authorization"), "Bearer secret")

    def test_expression_literal_preparation_does_not_swallow_system_exit(self):
        item = P.Item("k", "Hi [foo('bar')]", "narrator", 0, (0, 0), "")
        with mock.patch.object(P, "ask_llm", side_effect=SystemExit("stop")) as ask:
            with self.assertRaises(SystemExit):
                P.translate_batch({}, "", [item], [], 3, [])
        ask.assert_called_once()


class TranslationMemoryTests(unittest.TestCase):
    def _cfg(self, root):
        return {
            "workspace": root,
            "cache": root / "cache" / "translations.jsonl",
            "glossary": root / "glossary.json",
            "build_dir": root / "build",
            "retries": 1,
            "llm": {"base_url": "http://localhost/v1", "model": "m"},
        }

    def test_shifted_line_is_reused_by_speaker_and_original_for_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            path.write_text(
                'translate ukrainian old_block:\n\n'
                '    # e "Hello there."\n'
                '    e "Привіт там."\n\n'
                'translate ukrainian new_block:\n\n'
                '    # e "Hello there."\n'
                '    e ""\n', encoding="utf-8")
            cfg = self._cfg(root)
            args = argparse.Namespace(limit=None, only=None, force=False, keys=None, apply_tm=True)
            with mock.patch.object(P, "ask_llm") as ask, \
                    contextlib.redirect_stdout(io.StringIO()):
                P.cmd_translate(cfg, args)
            ask.assert_not_called()
            items = P.parse(path.read_text(encoding="utf-8"))[1]
            self.assertEqual([item.current for item in items], ["Привіт там.", "Привіт там."])
            review = root / "build" / "tm_review.tsv"
            text = review.read_text(encoding="utf-8")
            self.assertIn("new_block", text)
            self.assertIn("review", text)
            self.assertIn("Hello there.", text)
            self.assertEqual(items[1].key in text, True)

    def test_tm_hit_is_only_suggested_without_apply_tm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            path.write_text(
                'translate ukrainian old_block:\n\n'
                '    # e "Hello there."\n'
                '    e "Привіт там."\n\n'
                'translate ukrainian new_block:\n\n'
                '    # e "Hello there."\n'
                '    e ""\n', encoding="utf-8")
            cfg = self._cfg(root)
            args = argparse.Namespace(limit=None, only=None, force=False, keys=None)
            with mock.patch.object(P, "ask_llm", return_value={"0": "Привіт знову."}) as ask, \
                    contextlib.redirect_stdout(io.StringIO()):
                P.cmd_translate(cfg, args)
            ask.assert_called_once()
            items = P.parse(path.read_text(encoding="utf-8"))[1]
            self.assertEqual(items[1].current, "Привіт знову.")
            self.assertIn("review", (root / "build" / "tm_review.tsv").read_text(encoding="utf-8"))

    def test_same_original_with_different_speaker_is_not_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "game/tl/ukrainian"
            tl.mkdir(parents=True)
            path = tl / "script.rpy"
            path.write_text(
                'translate ukrainian old_block:\n\n'
                '    # e "Hello there."\n'
                '    e "Привіт там."\n\n'
                'translate ukrainian new_block:\n\n'
                '    # f "Hello there."\n'
                '    f ""\n', encoding="utf-8")
            cfg = self._cfg(root)
            args = argparse.Namespace(limit=None, only=None, force=False, keys=None)
            item = P.parse(path.read_text(encoding="utf-8"))[1][1]
            with mock.patch.object(P, "ask_llm", return_value={"0": "Новий переклад."}) as ask, \
                    contextlib.redirect_stdout(io.StringIO()):
                P.cmd_translate(cfg, args)
            ask.assert_called_once()
            self.assertEqual(P.parse(path.read_text(encoding="utf-8"))[1][1].current,
                             "Новий переклад.")
            self.assertEqual(item.speaker, "f")

    def test_persisted_memory_survives_without_old_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "game/tl/ukrainian").mkdir(parents=True)
            (root / "game/tl/ukrainian/script.rpy").write_text("", encoding="utf-8")
            cfg = self._cfg(root)
            path = P.translation_memory_path(cfg)
            saved = P.save_translation_memory(path, [{
                "speaker": "e", "en": "Hello.", "uk": "Привіт.",
                "key": "old", "file": "script.rpy"}])
            self.assertEqual(saved, 1)
            memory = P.build_translation_memory(cfg, manual={})
            self.assertEqual(memory[("e", "Hello.")]["uk"], "Привіт.")
            self.assertEqual(memory[("e", "Hello.")]["key"], "old")

    def test_qa_command_is_registered(self):
        self.assertIn("qa", P.COMMANDS)
        self.assertIs(P.COMMANDS["qa"], P.cmd_qa)


if __name__ == "__main__":
    unittest.main()
