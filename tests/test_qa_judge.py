import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import qa_judge as Q


class QAJudgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.tl = self.root / "workspace" / "game" / "tl" / "ukrainian"
        self.tl.mkdir(parents=True)
        self.cache = self.root / "cache" / "qa_judgements.jsonl"
        self.out = self.root / "logs" / "qa_report.tsv"
        self.errors = self.root / "logs" / "qa_judge_errors.jsonl"
        self.cfg = {
            "workspace": str(self.root / "workspace"),
            "cache": str(self.root / "cache" / "translations.jsonl"),
            "glossary": {
                "style": "жива українська",
                "address": "на ти",
                "terms": {"Golden Grove": "Голден-Гроув"},
                "characters": {"Qiu": {"uk": "Цю", "gender": "чоловіча"}},
            },
            "llm": {
                "base_url": "http://127.0.0.1:10109/v1",
                "model": "test-model",
                "api_key": "configured-key",
                "timeout": 1,
                "min_interval_seconds": 0,
                "rate_limit_retries": 2,
                "rate_limit_wait": 60,
            },
            "retries": 2,
        }
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "Hello."
    Qiu "Привіт."
""")

    def write_tl(self, rel, text):
        path = self.tl / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def run_judge(self, **kwargs):
        options = {
            "backend": "local", "model": "test-model",
            "cache_path": self.cache, "out_path": self.out,
            "errors_path": self.errors,
        }
        options.update(kwargs)
        return Q.run(self.cfg, **options)

    @staticmethod
    def response(keys, content=None, verdict="ok"):
        if content is None:
            results = [{
                "key": key, "verdict": verdict, "categories": [],
                "comment": "ок", "suggested_uk": "",
            } for key in keys]
            content = json.dumps({"results": results}, ensure_ascii=False)
        return {"choices": [{"message": {"content": content}}]}

    @staticmethod
    def request_keys(payload):
        user = json.loads(payload["messages"][1]["content"])
        return [line["id"] for line in user["lines"]]

    def transport(self, calls, responder=None):
        def fake(url, payload, api_key, timeout, opener=None):
            calls.append({"url": url, "payload": payload, "key": api_key,
                          "timeout": timeout, "opener": opener})
            keys = self.request_keys(payload)
            if responder is not None:
                return responder(calls, keys)
            return self.response(keys)
        return fake

    def test_valid_response_writes_cache_and_tsv_then_uses_cache(self):
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            stats = self.run_judge()
        self.assertEqual((stats["selected"], stats["judged"]), (1, 1))
        self.assertTrue(self.cache.is_file())
        self.assertTrue(self.out.is_file())
        cache_rows = [json.loads(line) for line in self.cache.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(cache_rows), 1)
        self.assertEqual(cache_rows[0]["judge"], "local")
        self.assertEqual(len(cache_rows[0]["uk_sha1"]), 40)
        with self.out.open(encoding="utf-8", newline="") as stream:
            report = list(csv.reader(stream, delimiter="\t"))
        self.assertEqual(report[0], list(Q.TSV_COLUMNS))
        self.assertEqual(report[1][0], cache_rows[0]["key"])
        self.assertEqual(report[1][Q.TSV_COLUMNS.index("model")], cache_rows[0]["model"])
        with mock.patch.object(Q, "_http_post", side_effect=AssertionError("HTTP was called")) as http:
            second = self.run_judge()
        http.assert_not_called()
        self.assertEqual((second["cached"], second["todo"], second["judged"]), (1, 0, 0))

    def test_force_and_changed_uk_are_reevaluated(self):
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            self.run_judge()
            forced = self.run_judge(force=True)
        self.assertEqual(forced["cached"], 0)
        self.assertEqual(len(calls), 2)
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "Hello."
    Qiu "Привіт, друже."
""")
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            changed = self.run_judge()
        self.assertEqual((changed["cached"], changed["todo"], changed["judged"]), (0, 1, 1))
        self.assertEqual(len(calls), 3)

    def test_invalid_batch_retries_splits_and_logs_each_key(self):
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "One."
    Qiu "Один."
    # Qiu "Two."
    Qiu "Два."
    # Qiu "Three."
    Qiu "Три."
    # Qiu "Four."
    Qiu "Чотири."
""")
        calls = []
        def invalid(calls, keys):
            return self.response(keys[:-1])
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, invalid)):
            stats = self.run_judge(batch_size=4)
        self.assertEqual(stats["errors"], 4)
        self.assertEqual(len(calls), 4)  # two whole-batch attempts + two halves
        error_rows = [json.loads(line) for line in self.errors.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(error_rows), 4)
        self.assertEqual({row["key"] for row in error_rows}, {row["key"] for row in Q.collect_rows(self.cfg)})

    def test_http_429_retry_after_and_api_key_rotation(self):
        keys_file = self.root / "keys.txt"
        keys_file.write_text("key-one\nkey-two\n", encoding="utf-8")
        calls = []
        def limited(calls, keys):
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    "http://localhost", 429, "rate", {"Retry-After": "0.01"},
                    io.BytesIO(b'{"error":"rate"}'))
            return self.response(keys)
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, limited)), \
                mock.patch.object(Q.time, "sleep") as sleep:
            stats = self.run_judge(api_keys_file=keys_file)
        self.assertEqual(stats["judged"], 1)
        self.assertEqual([call["key"] for call in calls], ["key-one", "key-two"])
        sleep.assert_called_once_with(0.01)

    def test_network_error_retries_with_backoff(self):
        calls = []
        def unavailable(calls, keys):
            if len(calls) == 1:
                raise urllib.error.URLError("offline")
            return self.response(keys)
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, unavailable)), \
                mock.patch.object(Q.time, "sleep") as sleep:
            stats = self.run_judge()
        self.assertEqual(stats["judged"], 1)
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(1)

    def test_api_key_env_is_used_when_env_is_set(self):
        cfg = json.loads(json.dumps(self.cfg))
        del cfg["llm"]["api_key"]
        cfg["llm"]["api_key_env"] = "QA_JUDGE_TEST_KEY"
        calls = []
        with mock.patch.dict(Q.os.environ, {"QA_JUDGE_TEST_KEY": "  env-secret  "}), \
                mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            stats = Q.run(cfg, backend="local", model="test-model",
                          cache_path=self.cache, out_path=self.out,
                          errors_path=self.errors)
        self.assertEqual(stats["judged"], 1)
        self.assertEqual(calls[0]["key"], "env-secret")

    def test_api_key_env_missing_raises_instead_of_bearer_none(self):
        cfg = json.loads(json.dumps(self.cfg))
        del cfg["llm"]["api_key"]
        cfg["llm"]["api_key_env"] = "QA_JUDGE_MISSING_KEY"
        env = {key: value for key, value in Q.os.environ.items()
               if key != "QA_JUDGE_MISSING_KEY"}
        with mock.patch.dict(Q.os.environ, env, clear=True), \
                mock.patch.object(Q, "_http_post", side_effect=AssertionError("HTTP was called")):
            with self.assertRaisesRegex(ValueError, "QA_JUDGE_MISSING_KEY"):
                Q.run(cfg, backend="local", model="test-model",
                      cache_path=self.cache, out_path=self.out,
                      errors_path=self.errors)

    def test_explicit_api_key_takes_precedence_over_api_key_env(self):
        cfg = json.loads(json.dumps(self.cfg))
        cfg["llm"]["api_key_env"] = "QA_JUDGE_TEST_KEY"
        calls = []
        with mock.patch.dict(Q.os.environ, {"QA_JUDGE_TEST_KEY": "env-secret"}), \
                mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            Q.run(cfg, backend="local", model="test-model",
                  cache_path=self.cache, out_path=self.out,
                  errors_path=self.errors)
        self.assertEqual(calls[0]["key"], "configured-key")

    def test_selection_only_keys_limit_context_and_manual_origin(self):
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "First."
    Qiu "Перший."
    # Qiu "Untranslated."
    Qiu ""
    # Qiu "Third."
    Qiu "Третій."
    # Qiu "Fourth."
    Qiu "Четвертий."
""")
        self.write_tl("b.rpy", """translate ukrainian test:
    # Qiu "Other file."
    Qiu "Інший файл."
""")
        rows = Q.collect_rows(self.cfg)
        self.assertEqual(len(rows), 4)  # three in a.rpy + one in b.rpy
        a_rows = [row for row in rows if row["file"] == "a.rpy"]
        self.assertEqual(len(a_rows), 3)
        self.assertEqual(a_rows[0]["context"], [])
        self.assertEqual(a_rows[1]["context"], [
            {"speaker": "Qiu", "en": "First.", "uk": "Перший."},
            {"speaker": "Qiu", "en": "Untranslated.", "uk": ""},
        ])
        self.assertEqual([item["en"] for item in a_rows[2]["context"]],
                         ["First.", "Untranslated.", "Third."])
        only_rows = Q.collect_rows(self.cfg, only=["a.rpy"])
        self.assertEqual({row["file"] for row in only_rows}, {"a.rpy"})
        key_rows = Q.collect_rows(self.cfg, keys=[a_rows[1]["key"]])
        self.assertEqual(len(key_rows), 1)
        manual_path = self.root / "cache" / "manual.jsonl"
        manual_path.parent.mkdir(parents=True, exist_ok=True)
        manual_path.write_text(json.dumps({"key": a_rows[0]["key"], "uk": a_rows[0]["uk"]},
                                         ensure_ascii=False) + "\n", encoding="utf-8")
        manual_rows = Q.collect_rows(self.cfg, only=["a.rpy"])
        self.assertEqual(manual_rows[0]["origin"], "manual")
        self.assertEqual(manual_rows[1]["origin"], "cache")
        with mock.patch.object(Q, "_http_post", side_effect=AssertionError("HTTP was called")):
            dry = self.run_judge(dry_run=True, limit=1, only=["a.rpy"])
        self.assertEqual((dry["selected"], dry["todo"]), (3, 1))

    def test_system_prompt_and_user_payload_contain_required_fields(self):
        row = Q.collect_rows(self.cfg)[0]
        runner = Q.JudgeRunner(self.cfg, "local", "test-model", glossary=self.cfg["glossary"])
        body = runner.body_for_batch([row])
        system = body["messages"][0]["content"]
        for category in Q.CATEGORIES:
            self.assertIn(category, system)
        for verdict in Q.VERDICTS:
            self.assertIn(verdict, system)
        self.assertIn("Голден-Гроув", system)
        self.assertIn("Цю", system)
        user = json.loads(body["messages"][1]["content"])
        self.assertEqual(user["lines"][0]["id"], row["key"])
        self.assertEqual(user["lines"][0]["speaker"], row["speaker"])
        self.assertEqual(user["lines"][0]["en"], row["en"])
        self.assertEqual(user["lines"][0]["uk"], row["uk"])
        self.assertEqual(body["temperature"], 0.0)
        schema = body["response_format"]["json_schema"]["schema"]
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        verdicts_schema = schema["properties"]["verdicts"]
        self.assertEqual(verdicts_schema["type"], "object")
        self.assertFalse(verdicts_schema["additionalProperties"])
        self.assertEqual(verdicts_schema["required"], ["0"])
        self.assertEqual(verdicts_schema["properties"]["0"]["enum"],
                         list(Q.VERDICTS))
        self.assertEqual(schema["required"], ["verdicts", "details"])

    def test_response_schema_and_category_limit(self):
        schema = Q.response_schema(20)
        self.assertEqual(sorted(schema["properties"]), ["details", "verdicts"])
        verdicts_schema = schema["properties"]["verdicts"]
        self.assertEqual(verdicts_schema["type"], "object")
        self.assertFalse(verdicts_schema["additionalProperties"])
        self.assertEqual(verdicts_schema["required"],
                         [str(index) for index in range(20)])
        self.assertEqual(set(verdicts_schema["properties"]),
                         {str(index) for index in range(20)})
        for property_schema in verdicts_schema["properties"].values():
            self.assertEqual(property_schema["enum"], list(Q.VERDICTS))
        details_schema = schema["properties"]["details"]["items"]
        self.assertEqual(details_schema["required"],
                         ["index", "categories", "comment", "suggested_uk"])
        categories_schema = details_schema["properties"]["categories"]
        self.assertEqual(categories_schema["maxItems"], 3)
        self.assertEqual(len(categories_schema["items"]["enum"]), len(Q.CATEGORIES))
        # Compact answers validate through validate_results as well.
        bad = {"verdicts": {"0": "minor"}, "details": [{"index": 0,
                "categories": ["style"] * 4, "comment": "", "suggested_uk": ""}]}
        with self.assertRaises(ValueError):
            Q.validate_results(bad, ["k"])
        bad = {"results": [{"key": "k", "verdict": "ok",
                            "categories": ["style"] * 4,
                            "comment": "", "suggested_uk": ""}]}
        with self.assertRaises(ValueError):
            Q.validate_results(bad, ["k"])

    def test_thinking_block_and_json_fence_are_accepted(self):
        content = '<think>прихований крок</think>```json\n' + json.dumps({
            "results": [{"key": "k", "verdict": "minor", "categories": ["style"],
                         "comment": "дрібниця", "suggested_uk": ""}],
        }, ensure_ascii=False) + "\n```"
        data = Q.extract_response({"choices": [{"message": {"content": content}}]})
        result = Q.validate_results(data, ["k"])
        self.assertEqual(result["k"]["verdict"], "minor")

    def test_invalid_verdict_and_missing_key_are_rejected(self):
        bad = {"results": [{"key": "k", "verdict": "bad", "categories": [],
                            "comment": "", "suggested_uk": ""}]}
        with self.assertRaises(ValueError):
            Q.validate_results(bad, ["k"])
        missing = {"results": []}
        with self.assertRaises(ValueError):
            Q.validate_results(missing, ["k"])
        with self.assertRaises(ValueError):
            Q.extract_response({"choices": [{"message": {"content": "not JSON"}}]})

    def test_workers_two_judge_all_rows_and_write_complete_report(self):
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "One."
    Qiu "Один."
    # Qiu "Two."
    Qiu "Два."
    # Qiu "Three."
    Qiu "Три."
    # Qiu "Four."
    Qiu "Чотири."
""")
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            stats = self.run_judge(workers=2, batch_size=1)
        self.assertEqual((stats["selected"], stats["judged"], stats["errors"]), (4, 4, 0))
        cache_rows = [json.loads(line) for line in self.cache.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(cache_rows), 4)
        self.assertEqual(len({row["key"] for row in cache_rows}), 4)
        with self.out.open(encoding="utf-8", newline="") as stream:
            report = list(csv.reader(stream, delimiter="\t"))
        self.assertEqual(len(report), 5)
        self.assertEqual(len({row[0] for row in report[1:]}), 4)
        expected = [row["key"] for row in Q.collect_rows(self.cfg)]
        self.assertEqual([row[0] for row in report[1:]], expected)

    def test_one_failed_batch_does_not_stop_other_batches(self):
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "One."
    Qiu "Один."
    # Qiu "Two."
    Qiu "Два."
    # Qiu "Three."
    Qiu "Три."
    # Qiu "Four."
    Qiu "Чотири."
""")
        rows = Q.collect_rows(self.cfg)
        batches = list(Q.batches_for_rows(rows, 2))
        failed_keys = {row["key"] for row in batches[0]}
        all_keys = {row["key"] for row in rows}

        def responder(calls, keys):
            if set(keys) == failed_keys:
                return self.response(keys[:-1])
            return self.response(keys)

        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, responder)):
            stats = self.run_judge(workers=2, batch_size=2)
        self.assertEqual((stats["judged"], stats["errors"]), (2, 2))
        error_rows = [json.loads(line) for line in self.errors.read_text(encoding="utf-8").splitlines()]
        self.assertEqual({row["key"] for row in error_rows}, failed_keys)
        cache_rows = [json.loads(line) for line in self.cache.read_text(encoding="utf-8").splitlines()]
        self.assertEqual({row["key"] for row in cache_rows}, all_keys - failed_keys)

    def test_dry_run_has_no_http_and_creates_no_files(self):
        with mock.patch.object(Q, "_http_post") as http:
            stats = self.run_judge(dry_run=True, limit=1, workers=2)
        http.assert_not_called()
        self.assertEqual((stats["selected"], stats["cached"], stats["todo"]), (1, 0, 1))
        self.assertGreater(stats["prompt_total_chars"], 0)
        self.assertFalse(self.cache.exists())
        self.assertFalse(self.out.exists())
        self.assertFalse(self.errors.exists())


    def test_model_pool_round_robin_and_tsv(self):
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "One."
    Qiu "Один."
    # Qiu "Two."
    Qiu "Два."
    # Qiu "Three."
    Qiu "Три."
    # Qiu "Four."
    Qiu "Чотири."
""")
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            stats = self.run_judge(
                backend="gemini", model=None, models="a,b",
                batch_size=1, workers=1)
        self.assertEqual((stats["selected"], stats["judged"], stats["errors"]), (4, 4, 0))
        self.assertEqual([call["payload"]["model"] for call in calls], ["a", "b", "a", "b"])
        cache_rows = [json.loads(line) for line in self.cache.read_text(encoding="utf-8").splitlines()]
        self.assertEqual({row["model"] for row in cache_rows}, {"a", "b"})
        with self.out.open(encoding="utf-8", newline="") as stream:
            report = list(csv.reader(stream, delimiter="\t"))
        model_column = Q.TSV_COLUMNS.index("model")
        self.assertEqual({row[model_column] for row in report[1:]}, {"a", "b"})

    def test_model_pool_cache_is_model_independent_unless_restricted(self):
        row = Q.collect_rows(self.cfg)[0]
        result = {"verdict": "ok", "categories": [], "comment": "ок", "suggested_uk": ""}
        prompt_sha = Q.judge_prompt_fingerprint(self.cfg)

        def record(model):
            return Q.make_record(row, result, "gemini", model,
                                 Q.DEFAULT_RUBRIC_VERSION, prompt_sha)

        # Без --cached-models запис будь-якої моделі є чинним.
        listed_cache = self.root / "cache" / "listed.jsonl"
        Q.append_jsonl(listed_cache, [record("a"), record("c")])
        listed_out = self.root / "logs" / "listed.tsv"
        with mock.patch.object(Q, "_http_post", side_effect=AssertionError("HTTP was called")) as http:
            stats = self.run_judge(
                backend="gemini", model=None, models=["a", "b"],
                cache_path=listed_cache, out_path=listed_out)
        http.assert_not_called()
        self.assertEqual((stats["cached"], stats["todo"], stats["judged"]), (1, 0, 0))
        self.assertEqual(stats["entries"][0][1]["model"], "c")

        # Явний --cached-models звужує моделі кешу до поточних і перелічених.
        other_cache = self.root / "cache" / "other.jsonl"
        other_out = self.root / "logs" / "other.tsv"
        Q.append_jsonl(other_cache, [record("c")])
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            stats = self.run_judge(
                backend="gemini", model=None, models=["a", "b"],
                cached_models=["a", "b"],
                cache_path=other_cache, out_path=other_out)
        self.assertEqual((stats["cached"], stats["todo"], stats["judged"]), (0, 1, 1))
        self.assertEqual(calls[0]["payload"]["model"], "a")
        with other_out.open(encoding="utf-8", newline="") as stream:
            report = list(csv.reader(stream, delimiter="\t"))
        self.assertEqual(report[1][Q.TSV_COLUMNS.index("model")], "a")

    def test_model_cli_options_are_exclusive_and_local_pool_is_single(self):
        cases = (
            ["--model", "a", "--models", "b"],
            ["--backend", "local", "--models", "a,b"],
        )
        for argv in cases:
            with self.subTest(argv=argv), \
                    mock.patch("sys.stdout", new=io.StringIO()), \
                    mock.patch("sys.stderr", new=io.StringIO()), \
                    mock.patch.object(Q.P, "load_config") as load_config:
                with self.assertRaises(SystemExit) as caught:
                    Q.main(argv)
                self.assertEqual(caught.exception.code, 2)
                load_config.assert_not_called()
    def test_cached_models_reuse_cache_for_known_row(self):
        row = Q.collect_rows(self.cfg)[0]
        result = {"verdict": "ok", "categories": [], "comment": "ок", "suggested_uk": ""}
        Q.append_jsonl(self.cache, [Q.make_record(
            row, result, "gemini", "a", Q.DEFAULT_RUBRIC_VERSION,
            Q.judge_prompt_fingerprint(self.cfg))])
        with mock.patch.object(Q, "_http_post", side_effect=AssertionError("HTTP was called")) as http:
            stats = self.run_judge(
                backend="gemini", model=None, models="b", cached_models="a")
        http.assert_not_called()
        self.assertEqual((stats["cached"], stats["todo"], stats["judged"]), (1, 0, 0))
        self.assertEqual(stats["cached_models"], ["a"])
        with self.out.open(encoding="utf-8", newline="") as stream:
            report = list(csv.reader(stream, delimiter="\t"))
        self.assertEqual(report[1][Q.TSV_COLUMNS.index("model")], "a")

    def test_cached_models_do_not_add_to_judging_payload(self):
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "One."
    Qiu "Один."
    # Qiu "Two."
    Qiu "Два."
""")
        rows = Q.collect_rows(self.cfg)
        result = {"verdict": "ok", "categories": [], "comment": "ок", "suggested_uk": ""}
        Q.append_jsonl(self.cache, [Q.make_record(
            rows[0], result, "gemini", "a", Q.DEFAULT_RUBRIC_VERSION,
            Q.judge_prompt_fingerprint(self.cfg))])
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            stats = self.run_judge(
                backend="gemini", model=None, models="b", cached_models="a")
        self.assertEqual((stats["cached"], stats["todo"], stats["judged"]), (1, 1, 1))
        self.assertEqual(stats["models"], ["b"])
        self.assertEqual(stats["cached_models"], ["a"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["payload"]["model"], "b")
        self.assertEqual(self.request_keys(calls[0]["payload"]), [rows[1]["key"]])

    def test_dead_server_aborts_without_splitting_batch(self):
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "One."
    Qiu "Один."
    # Qiu "Two."
    Qiu "Два."
    # Qiu "Three."
    Qiu "Три."
    # Qiu "Four."
    Qiu "Чотири."
""")
        self.cfg["judge_consecutive_errors"] = 1
        calls = []

        def offline(calls, keys):
            raise urllib.error.URLError("offline")

        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, offline)), \
                mock.patch.object(Q.time, "sleep") as sleep:
            stats = self.run_judge(batch_size=4)
        # Only the internal retries of the single batch hit the wire: a network
        # error never splits the batch into halves.
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(sleep.call_count, 0)
        self.assertTrue(stats["aborted"])
        self.assertEqual((stats["judged"], stats["errors"], stats["skipped"]), (0, 4, 0))
        error_rows = [json.loads(line) for line in self.errors.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(error_rows), 4)

    def test_daily_quota_stops_remaining_batches(self):
        self.write_tl("a.rpy", """translate ukrainian test:
    # Qiu "One."
    Qiu "Один."
    # Qiu "Two."
    Qiu "Два."
    # Qiu "Three."
    Qiu "Три."
    # Qiu "Four."
    Qiu "Чотири."
""")
        calls = []

        def daily(calls, keys):
            raise urllib.error.HTTPError(
                "http://localhost", 429, "quota", {},
                io.BytesIO(b'{"error":"Generate content requests per day limit exceeded"}'))

        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, daily)), \
                mock.patch.object(Q.time, "sleep") as sleep:
            stats = self.run_judge(batch_size=2)
        self.assertEqual(len(calls), 1)
        sleep.assert_not_called()
        self.assertTrue(stats["aborted"])
        self.assertEqual((stats["judged"], stats["errors"], stats["skipped"]), (0, 2, 2))

    def test_daily_quota_429_fails_immediately_and_logs_error(self):
        calls = []
        def daily(calls, keys):
            raise urllib.error.HTTPError(
                "http://localhost", 429, "quota", {},
                io.BytesIO(b'{"error":"Generate content requests per day limit exceeded"}'))
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, daily)), \
                mock.patch.object(Q.time, "sleep") as sleep:
            stats = self.run_judge()
        self.assertEqual(len(calls), 1)
        self.assertEqual((stats["judged"], stats["errors"]), (0, 1))
        sleep.assert_not_called()
        error_rows = [json.loads(line) for line in self.errors.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(error_rows), 1)
        self.assertIn("добова квота", error_rows[0]["error"])

    def test_regular_429_still_retries(self):
        calls = []
        def limited(calls, keys):
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    "http://localhost", 429, "rate", {"Retry-After": "0.01"},
                    io.BytesIO(b'{"error":"rateLimitExceeded"}'))
            return self.response(keys)
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls, limited)), \
                mock.patch.object(Q.time, "sleep") as sleep:
            stats = self.run_judge()
        self.assertEqual(len(calls), 2)
        self.assertEqual(stats["judged"], 1)
        sleep.assert_called_once_with(0.01)


    def test_backend_and_model_switch_reuse_cache(self):
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            first = self.run_judge(backend="local", model="test-model")
        self.assertEqual((first["cached"], first["todo"], first["judged"]), (0, 1, 1))
        self.assertRegex(first["prompt_sha"], r"^[0-9a-f]{64}$")
        with mock.patch.object(Q, "_http_post", side_effect=AssertionError("HTTP was called")) as http:
            second = self.run_judge(backend="gemini", model="gemini-3.5-flash")
        http.assert_not_called()
        self.assertEqual((second["cached"], second["todo"], second["judged"]), (1, 0, 0))
        self.assertEqual(second["prompt_sha"], first["prompt_sha"])
        self.assertEqual(second["entries"][0][1]["model"], "test-model")

    def test_prompt_fingerprint_tracks_glossary_lore_and_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            glossary = root / "glossary.json"
            glossary.write_text(json.dumps({"terms": {"A": "А"}}, ensure_ascii=False),
                                encoding="utf-8")
            lore = root / "lore.json"
            lore.write_text(json.dumps({"story": "Раз"}, ensure_ascii=False),
                            encoding="utf-8")
            cfg = {
                "workspace": str(root / "workspace"),
                "cache": str(root / "cache" / "translations.jsonl"),
                "glossary": str(glossary),
                "lore": str(lore),
                "llm": {"model": "test-model", "base_url": "http://127.0.0.1:9/v1"},
                "context_after": 0,
            }
            base = Q.judge_prompt_fingerprint(cfg)
            self.assertEqual(base, Q.judge_prompt_fingerprint(cfg))
            glossary.write_text(json.dumps({"terms": {"A": "Б"}}, ensure_ascii=False),
                                encoding="utf-8")
            changed_glossary = Q.judge_prompt_fingerprint(cfg)
            self.assertNotEqual(base, changed_glossary)
            glossary.write_text(json.dumps({"terms": {"A": "А"}}, ensure_ascii=False),
                                encoding="utf-8")
            lore.write_text(json.dumps({"story": "Два"}, ensure_ascii=False),
                            encoding="utf-8")
            changed_lore = Q.judge_prompt_fingerprint(cfg)
            self.assertNotEqual(base, changed_lore)
            lore.write_text(json.dumps({"story": "Раз"}, ensure_ascii=False),
                            encoding="utf-8")
            cfg["context_after"] = 3
            self.assertNotEqual(base, Q.judge_prompt_fingerprint(cfg))
            cfg["context_after"] = 0
            cfg["system_extra"] = "Додаткова інструкція."
            self.assertNotEqual(base, Q.judge_prompt_fingerprint(cfg))

    def test_prompt_input_changes_invalidate_cached_verdicts(self):
        glossary = self.root / "glossary.json"
        glossary.write_text(json.dumps(self.cfg["glossary"], ensure_ascii=False),
                            encoding="utf-8")
        lore = self.root / "lore.json"
        lore.write_text(json.dumps({"story": "Пустеля."}, ensure_ascii=False),
                        encoding="utf-8")
        self.cfg["glossary"] = str(glossary)
        self.cfg["lore"] = str(lore)
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            first = self.run_judge()
            self.assertEqual((first["cached"], first["todo"], first["judged"]), (0, 1, 1))
            data = json.loads(glossary.read_text(encoding="utf-8"))
            data["terms"]["Golden Grove"] = "Золотий Гай"
            glossary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            second = self.run_judge()
            self.assertEqual((second["cached"], second["todo"], second["judged"]), (0, 1, 1))
            self.assertNotEqual(second["prompt_sha"], first["prompt_sha"])
            lore.write_text(json.dumps({"story": "Інша пустеля."}, ensure_ascii=False),
                            encoding="utf-8")
            third = self.run_judge()
            self.assertEqual((third["cached"], third["todo"], third["judged"]), (0, 1, 1))
            self.assertNotEqual(third["prompt_sha"], second["prompt_sha"])
            fourth = self.run_judge()
            self.assertEqual((fourth["cached"], fourth["todo"], fourth["judged"]), (1, 0, 0))
        self.assertEqual(len(calls), 3)

    def test_legacy_record_without_prompt_sha_is_stale(self):
        row = Q.collect_rows(self.cfg)[0]
        result = {"verdict": "ok", "categories": [], "comment": "ок", "suggested_uk": ""}
        record = Q.make_record(row, result, "local", "test-model",
                               Q.DEFAULT_RUBRIC_VERSION,
                               Q.judge_prompt_fingerprint(self.cfg))
        record.pop("prompt_sha")
        Q.append_jsonl(self.cache, [record])
        calls = []
        with mock.patch.object(Q, "_http_post", side_effect=self.transport(calls)):
            stats = self.run_judge()
        self.assertEqual((stats["cached"], stats["todo"], stats["judged"]), (0, 1, 1))
        self.assertEqual(len(calls), 1)
        cache_rows = [json.loads(line) for line in
                      self.cache.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(cache_rows[-1]["prompt_sha"], stats["prompt_sha"])
        self.assertEqual(len(cache_rows[-1]["prompt_sha"]), 64)


class CompactFormatTests(unittest.TestCase):
    """Compact judge answer format: verdicts object (line number -> verdict)
    + details for non-ok only."""

    def test_valid_compact_answer_parses_to_full_records(self):
        data = {"verdicts": {"0": "ok", "1": "minor", "2": "major"},
                "details": [
                    {"index": 1, "categories": ["style"], "comment": "дрібниця",
                     "suggested_uk": ""},
                    {"index": 2, "categories": ["mistranslation", "grammar"],
                     "comment": "не той зміст", "suggested_uk": "Три."},
                ]}
        result = Q.validate_results(data, ["k1", "k2", "k3"])
        self.assertEqual(result["k1"], {"key": "k1", "verdict": "ok",
                                        "categories": [], "comment": "",
                                        "suggested_uk": ""})
        self.assertEqual(result["k2"]["verdict"], "minor")
        self.assertEqual(result["k2"]["categories"], ["style"])
        self.assertEqual(result["k2"]["comment"], "дрібниця")
        self.assertEqual(result["k3"]["suggested_uk"], "Три.")
        self.assertEqual(set(result), {"k1", "k2", "k3"})

    def test_missing_or_empty_details_are_accepted(self):
        data = {"verdicts": {"0": "ok", "1": "minor"}}
        result = Q.validate_results(data, ["k1", "k2"])
        self.assertEqual(result["k2"]["categories"], [])
        self.assertEqual(result["k2"]["comment"], "")
        data["details"] = []
        self.assertEqual(set(Q.validate_results(data, ["k1", "k2"])), {"k1", "k2"})

    def test_detail_for_ok_verdict_is_tolerated_and_dropped(self):
        # Low-effort judge models sometimes attach a detail to an ok row:
        # the entry is ignored, the rest of the answer still parses.
        data = {"verdicts": {"0": "ok", "1": "minor"},
                "details": [
                    {"index": 0, "categories": ["style"],
                     "comment": "зайвий запис", "suggested_uk": ""},
                    {"index": 1, "categories": ["grammar"],
                     "comment": "помилка", "suggested_uk": ""},
                ]}
        result = Q.validate_results(data, ["k1", "k2"])
        self.assertEqual(result["k1"], {"key": "k1", "verdict": "ok",
                                        "categories": [], "comment": "",
                                        "suggested_uk": ""})
        self.assertEqual(result["k2"]["verdict"], "minor")
        self.assertEqual(result["k2"]["categories"], ["grammar"])
        self.assertEqual(result["k2"]["comment"], "помилка")
        self.assertEqual(set(result), {"k1", "k2"})
        # A duplicated index still raises even when the verdict is ok.
        duplicated = json.loads(json.dumps(data))
        duplicated["details"].append(
            {"index": 0, "categories": [], "comment": "дубль",
             "suggested_uk": ""})
        with self.assertRaises(ValueError):
            Q.validate_results(duplicated, ["k1", "k2"])

    def test_legacy_full_format_still_parses(self):
        data = {"results": [{"key": "k", "verdict": "minor",
                             "categories": ["style"], "comment": "ок",
                             "suggested_uk": ""}]}
        result = Q.validate_results(data, ["k"])
        self.assertEqual(result["k"]["verdict"], "minor")

    def test_compact_answer_error_cases_raise_value_error(self):
        good = {"verdicts": {"0": "ok", "1": "minor", "2": "ok"},
                "details": [{"index": 1, "categories": ["style"],
                             "comment": "c", "suggested_uk": ""}]}
        bad_cases = []

        def variant(mutate):
            data = json.loads(json.dumps(good))
            mutate(data)
            return data

        bad_cases.append(variant(lambda d: d["verdicts"].pop("1")))  # відсутній ключ
        bad_cases.append(variant(lambda d: d["verdicts"].__setitem__("3", "ok")))  # зайвий ключ
        bad_cases.append(variant(lambda d: d["verdicts"].__setitem__("0", "bad")))
        bad_cases.append(variant(lambda d: d["details"].append(
            {"index": 1, "categories": [], "comment": "c", "suggested_uk": ""})))
        bad_cases.append(variant(lambda d: d["details"].__setitem__(
            0, {"index": 5, "categories": [], "comment": "c", "suggested_uk": ""})))
        bad_cases.append(variant(lambda d: d["details"].__setitem__(
            0, {"index": 1, "key": "k", "categories": [], "comment": "c",
                "suggested_uk": ""})))
        bad_cases.append(variant(lambda d: d["details"].__setitem__(
            0, {"index": 1, "categories": ["style"] * 4, "comment": "c",
                "suggested_uk": ""})))
        bad_cases.append(variant(lambda d: d["details"].__setitem__(
            0, {"index": 1, "categories": [], "comment": 5, "suggested_uk": ""})))
        bad_cases.append(variant(lambda d: d.__setitem__(
            "verdicts", ["ok", "minor", "ok"])))  # старий масивний формат
        bad_cases.append(variant(lambda d: d.__setitem__("verdicts", "x")))
        bad_cases.append(variant(lambda d: d.__setitem__("details", {})))
        for data in bad_cases:
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    Q.validate_results(data, ["k1", "k2", "k3"])

    def test_object_verdicts_must_cover_exactly_the_batch(self):
        keys = ["k%d" % index for index in range(40)]
        complete = {"verdicts": {str(index): "ok" for index in range(40)},
                    "details": []}
        result = Q.validate_results(complete, keys)
        self.assertEqual(len(result), 40)
        # 39 ключів на 40 рядків — відхиляється.
        missing = {"verdicts": {str(index): "ok" for index in range(39)},
                   "details": []}
        with self.assertRaises(ValueError):
            Q.validate_results(missing, keys)
        extra = json.loads(json.dumps(complete))
        extra["verdicts"]["40"] = "ok"
        with self.assertRaises(ValueError):
            Q.validate_results(extra, keys)

    def test_verdicts_array_is_rejected(self):
        with self.assertRaises(ValueError):
            Q.validate_results({"verdicts": ["ok", "minor"], "details": []},
                               ["k1", "k2"])

    def test_compact_answer_flows_through_run_to_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "workspace" / "game" / "tl" / "ukrainian"
            tl.mkdir(parents=True)
            (tl / "a.rpy").write_text(
                'translate ukrainian test:\n'
                '    # Qiu "One."\n    Qiu "Один."\n'
                '    # Qiu "Two."\n    Qiu "Два."\n'
                '    # Qiu "Three."\n    Qiu "Три."\n',
                encoding="utf-8")
            cfg = {
                "workspace": str(root / "workspace"),
                "cache": str(root / "cache" / "translations.jsonl"),
                "glossary": {},
                "llm": {"base_url": "http://127.0.0.1:10109/v1",
                        "model": "test-model", "api_key": "k", "timeout": 1},
                "retries": 2,
            }
            rows = Q.collect_rows(cfg)
            keys = [row["key"] for row in rows]
            cache_path = root / "cache" / "qa_judgements.jsonl"

            def compact(url, payload, api_key, timeout, opener=None):
                user = json.loads(payload["messages"][1]["content"])
                ks = [line["id"] for line in user["lines"]]
                self.assertEqual(ks, keys)
                content = json.dumps({
                    "verdicts": {"0": "ok", "1": "minor", "2": "major"},
                    "details": [
                        {"index": 1, "categories": ["style"],
                         "comment": "дрібниця", "suggested_uk": ""},
                        {"index": 2, "categories": ["mistranslation"],
                         "comment": "не той зміст", "suggested_uk": "Три."},
                    ],
                }, ensure_ascii=False)
                return {"choices": [{"message": {"content": content}}]}

            with mock.patch.object(Q, "_http_post", side_effect=compact):
                stats = Q.run(cfg, backend="local", model="test-model",
                              cache_path=cache_path,
                              out_path=root / "logs" / "qa_report.tsv",
                              errors_path=root / "logs" / "qa_errors.jsonl",
                              batch_size=3)
            self.assertEqual((stats["selected"], stats["judged"], stats["errors"]),
                             (3, 3, 0))
            cache_rows = {row["key"]: row for row in (
                json.loads(line) for line in
                cache_path.read_text(encoding="utf-8").splitlines())}
            self.assertEqual(cache_rows[keys[0]]["verdict"], "ok")
            self.assertEqual(cache_rows[keys[0]]["categories"], [])
            self.assertEqual(cache_rows[keys[0]]["comment"], "")
            self.assertEqual(cache_rows[keys[0]]["suggested_uk"], "")
            self.assertEqual(cache_rows[keys[1]]["verdict"], "minor")
            self.assertEqual(cache_rows[keys[1]]["categories"], ["style"])
            self.assertEqual(cache_rows[keys[1]]["comment"], "дрібниця")
            self.assertEqual(cache_rows[keys[2]]["verdict"], "major")
            self.assertEqual(cache_rows[keys[2]]["suggested_uk"], "Три.")

if __name__ == "__main__":
    unittest.main()