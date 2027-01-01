"""GPU-free tests: вбудований quality-loop (суддя → редактор → переоцінка)."""
import contextlib, io, json, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline as P

SCRIPT = (
    'translate ukrainian start:\n\n'
    '    # e "First line"\n    e ""\n\n'
    '    # e "Second line"\n    e ""\n'
)


def make_root(tmp):
    root = Path(tmp)
    tl = root / "game/tl/ukrainian"
    tl.mkdir(parents=True)
    (tl / "script.rpy").write_text(SCRIPT, encoding="utf-8")
    return root


def make_cfg(root):
    return {
        "workspace": root, "cache": root / "cache.jsonl",
        "glossary": root / "glossary.json", "build_dir": root / "build",
        "llm": {"base_url": "http://localhost/v1", "model": "m"},
    }


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        settings = P.quality_loop_settings({})
        self.assertEqual(settings, {
            "enabled": False, "max_rounds": 2, "min_ok": 0.98,
            "judge_reasoning_effort": "high", "temperature": 0.7,
            "batch_lines": 30, "include_manual": False,
            "editor_max_tokens": 16384, "judge_max_tokens": 0,
            "include_cache_hits": False, "edit_retries": 1,
        })

    def test_enabled_only_for_truthy_and_overrides(self):
        self.assertFalse(P.quality_loop_settings({"quality_loop": {}})["enabled"])
        settings = P.quality_loop_settings({"quality_loop": {
            "enabled": True, "max_rounds": 4, "min_ok": 0.9,
            "judge_reasoning_effort": " low ", "temperature": 0.5,
            "batch_lines": 12, "include_manual": True}})
        self.assertTrue(settings["enabled"])
        self.assertEqual(settings["max_rounds"], 4)
        self.assertEqual(settings["min_ok"], 0.9)
        self.assertEqual(settings["judge_reasoning_effort"], "low")
        self.assertEqual(settings["temperature"], 0.5)
        self.assertEqual(settings["batch_lines"], 12)
        self.assertTrue(settings["include_manual"])

    def test_bad_values_fall_back(self):
        settings = P.quality_loop_settings({"quality_loop": {
            "enabled": True, "max_rounds": "x", "min_ok": None,
            "judge_reasoning_effort": "  ", "temperature": True,
            "batch_lines": 0}})
        self.assertEqual(settings["max_rounds"], 2)
        self.assertEqual(settings["min_ok"], 0.98)
        self.assertEqual(settings["judge_reasoning_effort"], "high")
        self.assertEqual(settings["temperature"], 0.7)
        self.assertEqual(settings["batch_lines"], 1)


class QualityLoopTranslateTests(unittest.TestCase):
    def _run(self, root, cfg, args, fake_translate, fake_model):
        output = io.StringIO()
        with mock.patch.object(P, "translate_batch", side_effect=fake_translate), \
                mock.patch.object(P, "_ask_llm_model", side_effect=fake_model), \
                contextlib.redirect_stdout(output):
            P.cmd_translate(cfg, args)
        return output.getvalue()

    def test_disabled_means_no_calls_no_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            cfg = make_cfg(root)
            items = P.parse((root / "game/tl/ukrainian/script.rpy")
                            .read_text(encoding="utf-8"))[1]
            keys = [item.key for item in items]

            def fake_translate(_cfg, _glossary, batch, _context, _retries, failures):
                return {item.key: "Переклад: %d" % index
                        for index, item in enumerate(batch)}

            calls = []

            def counting_model(*args, **kwargs):
                calls.append(args)
                return {}

            output = self._run(root, cfg,
                               SimpleNamespace(limit=None, only=None, force=False),
                               fake_translate, counting_model)
            self.assertEqual(calls, [])
            self.assertNotIn("quality:", output)
            script_items = P.parse((root / "game/tl/ukrainian/script.rpy")
                                   .read_text(encoding="utf-8"))[1]
            self.assertEqual([item.current for item in script_items],
                             ["Переклад: 0", "Переклад: 1"])

    def test_enabled_rewrites_non_ok_until_min_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            cfg = make_cfg(root)
            cfg["quality_loop"] = {"enabled": True, "max_rounds": 3,
                                   "min_ok": 0.98}
            def fake_translate(_cfg, _glossary, batch, _context, _retries, failures):
                return {item.key: "Сирій варіант %d" % index
                        for index, item in enumerate(batch)}

            def model(cfg_, llm_, payload, ids, schema, system, user,
                      temperature=None, reasoning_effort=None, parse_result=None,
                      max_tokens=None):
                if "verdicts" in schema.get("properties", {}):
                    # Round 1: first row is minor, second is ok. Later rounds:
                    # only re-judged rows arrive (the ok one is a cache hit).
                    count = len(ids)
                    if model.rounds == 0:
                        model.rounds += 1
                        verdicts = ["minor"] + ["ok"] * (count - 1)
                        details = [{"index": 0, "categories": ["style"],
                                    "comment": "калька", "suggested_uk": ""}]
                    else:
                        verdicts = ["ok"] * count
                        details = []
                    data = {"verdicts": {str(i): verdicts[i]
                                         for i in range(count)},
                            "details": details}
                    return parse_result(data, ids)
                return {"0": "Покращений варіант першого рядка"}
            model.rounds = 0

            output = self._run(root, cfg,
                               SimpleNamespace(limit=None, only=None, force=False),
                               fake_translate, model)
            script_items = P.parse((root / "game/tl/ukrainian/script.rpy")
                                   .read_text(encoding="utf-8"))[1]
            self.assertEqual(script_items[0].current,
                             "Покращений варіант першого рядка")
            self.assertEqual(script_items[1].current, "Сирій варіант 1")
            self.assertIn("quality: ok 2/2 (100.0%) після 2 раунд(ів)"
                          " (на вході 50.0%)", output)
            # Verdict cache sits next to the translation cache and is reusable.
            judgements = (root / "qa_judgements.jsonl").read_text(encoding="utf-8")
            records = [json.loads(line) for line in judgements.splitlines()]
            self.assertTrue(records)
            self.assertTrue(all(record.get("prompt_sha") for record in records))

    def test_round_stats_are_printed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            cfg = make_cfg(root)
            cfg["quality_loop"] = {"enabled": True, "max_rounds": 3,
                                   "min_ok": 0.98}

            def fake_translate(_cfg, _glossary, batch, _context, _retries, failures):
                return {item.key: "Сирій варіант %d" % index
                        for index, item in enumerate(batch)}

            def model(cfg_, llm_, payload, ids, schema, system, user,
                      temperature=None, reasoning_effort=None, parse_result=None,
                      max_tokens=None):
                if "verdicts" in schema.get("properties", {}):
                    count = len(ids)
                    if model.rounds == 0:
                        model.rounds += 1
                        verdicts = ["minor"] + ["ok"] * (count - 1)
                        details = [{"index": 0, "categories": ["style"],
                                    "comment": "калька", "suggested_uk": ""}]
                    else:
                        verdicts = ["ok"] * count
                        details = []
                    data = {"verdicts": {str(i): verdicts[i]
                                         for i in range(count)},
                            "details": details}
                    return parse_result(data, ids)
                return {"0": "Покращений варіант першого рядка"}
            model.rounds = 0

            output = self._run(root, cfg,
                               SimpleNamespace(limit=None, only=None, force=False),
                               fake_translate, model)
            # Per-round judge stats, then the editor pass, then round 2.
            self.assertIn("quality: раунд 1: ok 1/2 (50.0%)", output)
            self.assertIn("quality: раунд 1: редактор змінив 1 з 1 не-ok"
                          " (0 відхилено гейтом)", output)
            self.assertIn("quality: раунд 2: ok 2/2 (100.0%)", output)
            # The final summary line stays as before.
            self.assertIn("quality: ok 2/2 (100.0%) після 2 раунд(ів)"
                          " (на вході 50.0%)", output)
            script_items = P.parse((root / "game/tl/ukrainian/script.rpy")
                                   .read_text(encoding="utf-8"))[1]
            self.assertEqual(script_items[0].current,
                             "Покращений варіант першого рядка")

    def test_min_ok_stops_the_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            cfg = make_cfg(root)
            cfg["quality_loop"] = {"enabled": True, "min_ok": 0.5}
            editor_calls = []

            def fake_translate(_cfg, _glossary, batch, _context, _retries, failures):
                return {item.key: "Сирій варіант %d" % index
                        for index, item in enumerate(batch)}

            def model(cfg_, llm_, payload, ids, schema, system, user,
                      temperature=None, reasoning_effort=None, parse_result=None,
                      max_tokens=None):
                if "verdicts" in schema.get("properties", {}):
                    data = {"verdicts": {"0": "ok", "1": "ok"}}
                    return parse_result(data, ids)
                editor_calls.append(ids)
                return {"0": "не повинен викликатись"}

            output = self._run(root, cfg,
                               SimpleNamespace(limit=None, only=None, force=False),
                               fake_translate, model)
            # ok 1/2 = 0.5 >= min_ok 0.5: no editor call, single judge round.
            self.assertEqual(editor_calls, [])
            self.assertIn("після 1 раунд(ів)", output)
            script_items = P.parse((root / "game/tl/ukrainian/script.rpy")
                                   .read_text(encoding="utf-8"))[1]
            self.assertEqual([item.current for item in script_items],
                             ["Сирій варіант 0", "Сирій варіант 1"])

    def test_gate_rejected_candidate_keeps_previous_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            cfg = make_cfg(root)
            cfg["quality_loop"] = {"enabled": True, "max_rounds": 2,
                                   "min_ok": 0.98}

            def fake_translate(_cfg, _glossary, batch, _context, _retries, failures):
                return {item.key: "Сирій варіант %d" % index
                        for index, item in enumerate(batch)}

            def model(cfg_, llm_, payload, ids, schema, system, user,
                      temperature=None, reasoning_effort=None, parse_result=None,
                      max_tokens=None):
                if "verdicts" in schema.get("properties", {}):
                    data = {"verdicts": {"0": "minor", "1": "ok"},
                            "details": [{"index": 0, "categories": ["style"],
                                         "comment": "калька",
                                         "suggested_uk": ""}]}
                    return parse_result(data, ids)
                # Candidate with a latin leftover fails draft_gate_errors.
                return {"0": "Ti знаєш, що так."}

            output = self._run(root, cfg,
                               SimpleNamespace(limit=None, only=None, force=False),
                               fake_translate, model)
            script_items = P.parse((root / "game/tl/ukrainian/script.rpy")
                                   .read_text(encoding="utf-8"))[1]
            self.assertEqual(script_items[0].current, "Сирій варіант 0")
            self.assertIn("quality: ok 1/2 (50.0%)", output)

    def test_transport_error_does_not_break_translate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            cfg = make_cfg(root)
            cfg["quality_loop"] = {"enabled": True}

            def fake_translate(_cfg, _glossary, batch, _context, _retries, failures):
                return {item.key: "Сирій варіант %d" % index
                        for index, item in enumerate(batch)}

            def model(*args, **kwargs):
                raise P._ModelFailure("сервер упав")

            output = self._run(root, cfg,
                               SimpleNamespace(limit=None, only=None, force=False),
                               fake_translate, model)
            script_items = P.parse((root / "game/tl/ukrainian/script.rpy")
                                   .read_text(encoding="utf-8"))[1]
            self.assertEqual([item.current for item in script_items],
                             ["Сирій варіант 0", "Сирій варіант 1"])
            self.assertIn("суддю зупинено", output)

    def test_include_manual_judges_and_rewrites_manual_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            cfg = make_cfg(root)
            cfg["quality_loop"] = {"enabled": True, "min_ok": 0.98,
                                   "include_manual": True}
            script = root / "game/tl/ukrainian/script.rpy"
            items = P.parse(script.read_text(encoding="utf-8"))[1]
            (root / "manual.jsonl").write_text(
                json.dumps({"key": items[0].key, "uk": "Ручний старий варіант"})
                + "\n", encoding="utf-8")

            def fake_translate(_cfg, _glossary, batch, _context, _retries, failures):
                return {item.key: "Свіжий переклад" for item in batch}

            def model(cfg_, llm_, payload, ids, schema, system, user,
                      temperature=None, reasoning_effort=None, parse_result=None,
                      max_tokens=None):
                if "verdicts" in schema.get("properties", {}):
                    count = len(ids)
                    if model.rounds == 0:
                        model.rounds += 1
                        verdicts = ["minor"] + ["ok"] * (count - 1)
                        details = [{"index": 0, "categories": ["style"],
                                    "comment": "калька", "suggested_uk": ""}]
                    else:
                        verdicts = ["ok"] * count
                        details = []
                    data = {"verdicts": {str(i): verdicts[i]
                                         for i in range(count)},
                            "details": details}
                    return parse_result(data, ids)
                return {"0": "Покращений ручний варіант"}
            model.rounds = 0

            output = self._run(root, cfg,
                               SimpleNamespace(limit=None, only=None, force=False),
                               fake_translate, model)
            manual_rows = [json.loads(line)
                           for line in (root / "manual.jsonl")
                           .read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(manual_rows), 2)
            self.assertEqual(manual_rows[1]["uk"], "Покращений ручний варіант")
            script_items = P.parse(script.read_text(encoding="utf-8"))[1]
            self.assertEqual(script_items[0].current, "Покращений ручний варіант")
            self.assertIn("quality: ok 2/2 (100.0%)", output)


class EditorRobustnessTests(unittest.TestCase):
    ROWS = [
        {"key": "k0", "file": "script.rpy", "line": 1, "speaker": "e",
         "origin": "cache", "en": "First line", "uk": "Перший рядок",
         "categories": ["style"], "comment": "калька"},
        {"key": "k1", "file": "script.rpy", "line": 2, "speaker": "e",
         "origin": "cache", "en": "Second line", "uk": "Другий рядок",
         "categories": ["grammar"], "comment": "узгодження"},
    ]

    def _cfg(self, **loop):
        cfg = {"llm": {"base_url": "http://localhost/v1", "model": "m",
                       "extra_body": {"max_tokens": 8192}}}
        cfg["quality_loop"] = dict({"enabled": True}, **loop)
        return cfg

    def test_editor_max_tokens_reaches_request_only(self):
        cfg = self._cfg()
        before = json.dumps(cfg, sort_keys=True)
        captured = []

        def fake_model(*args, **kwargs):
            captured.append(kwargs)
            return {"0": "ок"}

        with mock.patch.object(P, "_ask_llm_model", side_effect=fake_model):
            edits = P.quality_edit_rows(cfg, self.ROWS[:1])
        self.assertEqual(edits, {"k0": "ок"})
        self.assertEqual(captured[0]["max_tokens"], 16384)
        # cfg (including extra_body) is untouched, so fingerprints stay valid.
        self.assertEqual(json.dumps(cfg, sort_keys=True), before)

    def test_editor_max_tokens_zero_keeps_configured_value(self):
        cfg = self._cfg(editor_max_tokens=0)
        captured = []

        def fake_model(*args, **kwargs):
            captured.append(kwargs)
            return {"0": "ок"}

        with mock.patch.object(P, "_ask_llm_model", side_effect=fake_model):
            P.quality_edit_rows(cfg, self.ROWS[:1])
        self.assertIsNone(captured[0]["max_tokens"])

    def test_judge_max_tokens_default_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg()
            cfg["cache"] = Path(tmp) / "cache.jsonl"
            rows = []
            for row in self.ROWS:
                item = dict(row)
                item["uk_sha1"] = "0" * 40
                item["context"] = []
                rows.append(item)
            seen = []

            def fake_model(cfg_, llm_, payload, ids, schema, system, user,
                          temperature=None, reasoning_effort=None,
                          max_tokens=None, parse_result=None):
                seen.append(max_tokens)
                data = {"verdicts": {str(i): "ok" for i in range(len(ids))},
                        "details": []}
                return parse_result(data, ids)

            with mock.patch.object(P, "_ask_llm_model", side_effect=fake_model):
                verdicts, error = P.quality_judge_rows(cfg, "{}", rows)
            self.assertEqual(error, None)
            self.assertEqual(verdicts["k0"]["verdict"], "ok")
            self.assertEqual(seen, [None])

    def test_bad_json_batch_splits_until_success(self):
        cfg = self._cfg()
        calls = []

        def fake_model(cfg_, llm_, payload, ids, schema, system, user,
                      temperature=None, reasoning_effort=None, max_tokens=None,
                      parse_result=None):
            calls.append(ids)
            if len(ids) > 1:
                raise ValueError("Unterminated string")
            return {ids[0]: "ок для %s" % ids[0]}

        with mock.patch.object(P, "_ask_llm_model", side_effect=fake_model):
            edits = P.quality_edit_rows(cfg, self.ROWS)
        # One failed 2-row batch, then two single-row retries — no retries of
        # the multi-row batch itself, both rows recovered.
        self.assertEqual(calls, [["0", "1"], ["0"], ["0"]])
        self.assertEqual(edits, {"k0": "ок для 0", "k1": "ок для 0"})

    def test_single_row_double_failure_skipped_loop_continues(self):
        cfg = self._cfg(batch_lines=1)
        temperatures = []
        attempts = {"k0": 0}

        def fake_model(cfg_, llm_, payload, ids, schema, system, user,
                      temperature=None, reasoning_effort=None, max_tokens=None,
                      parse_result=None):
            temperatures.append(temperature)
            batch = payload["lines"]
            if batch[0]["key"] == "k0":
                attempts["k0"] += 1
                raise ValueError("bad json")
            return {"0": "ок"}

        # k1 (good) first, k0 (always bad) second: collected edits survive.
        rows = [self.ROWS[1], self.ROWS[0]]
        output = io.StringIO()
        with mock.patch.object(P, "_ask_llm_model", side_effect=fake_model), \
                contextlib.redirect_stdout(output):
            edits = P.quality_edit_rows(cfg, rows)
        self.assertEqual(edits, {"k1": "ок"})
        self.assertEqual(attempts["k0"], 2)  # 1 + edit_retries(1)
        # Retry of a single row runs at temperature + 0.1.
        self.assertAlmostEqual(temperatures[2], 0.8, places=2)
        self.assertIn("quality: редактор пропустив 1 рядків", output.getvalue())


class JudgeRobustnessTests(unittest.TestCase):
    """quality_judge_rows: повтор + спліт замість зупинки циклу."""

    def _setup(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = {"llm": {"base_url": "http://localhost/v1", "model": "m",
                       "extra_body": {"max_tokens": 8192}}}
        cfg["quality_loop"] = {"enabled": True}
        cfg["cache"] = str(Path(tmp.name) / "cache.jsonl")
        rows = []
        for row in EditorRobustnessTests.ROWS:
            item = dict(row)
            item["uk_sha1"] = "0" * 40
            item["context"] = []
            rows.append(item)
        return cfg, rows

    def test_bad_batch_retried_then_split_recovers_both_rows(self):
        cfg, rows = self._setup()
        calls = []

        def fake_model(cfg_, llm_, payload, ids, schema, system, user,
                       temperature=None, reasoning_effort=None, max_tokens=None,
                       parse_result=None):
            calls.append(list(ids))
            if len(ids) > 1:
                raise ValueError("Unterminated string")
            data = {"verdicts": {"0": "ok"}, "details": []}
            return parse_result(data, ids)

        output = io.StringIO()
        with mock.patch.object(P, "_ask_llm_model", side_effect=fake_model), \
                contextlib.redirect_stdout(output):
            verdicts, error = P.quality_judge_rows(cfg, "{}", rows)
        self.assertIsNone(error)
        self.assertEqual(verdicts["k0"]["verdict"], "ok")
        self.assertEqual(verdicts["k1"]["verdict"], "ok")
        # The 2-row package is tried twice (initial + repeat), then each half.
        self.assertEqual(calls, [["k0", "k1"], ["k0", "k1"], ["k0"], ["k1"]])
        self.assertIn("дроблення пакета", output.getvalue())
        self.assertNotIn("суддю зупинено", output.getvalue())

    def test_unparsable_single_row_gets_minor_placeholder(self):
        cfg, rows = self._setup()
        attempts = {"k0": 0}

        def fake_model(cfg_, llm_, payload, ids, schema, system, user,
                       temperature=None, reasoning_effort=None, max_tokens=None,
                       parse_result=None):
            if len(ids) > 1:
                raise ValueError("bad json")
            if ids[0] == "k0":
                attempts["k0"] += 1
                raise ValueError("bad json")
            data = {"verdicts": {"0": "ok"}, "details": []}
            return parse_result(data, ids)

        output = io.StringIO()
        with mock.patch.object(P, "_ask_llm_model", side_effect=fake_model), \
                contextlib.redirect_stdout(output):
            verdicts, error = P.quality_judge_rows(cfg, "{}", rows)
        self.assertIsNone(error)
        # The good row is judged; the stubborn one gets a minor placeholder.
        self.assertEqual(verdicts["k1"]["verdict"], "ok")
        self.assertEqual(verdicts["k0"]["verdict"], "minor")
        self.assertEqual(verdicts["k0"]["categories"], [])
        self.assertEqual(verdicts["k0"]["comment"],
                         "суддя: нерозбірна відповідь")
        self.assertEqual(attempts["k0"], 2)  # 1 + one repeat of the single row
        self.assertIn("нерозбірна відповідь", output.getvalue())
        self.assertNotIn("суддю зупинено", output.getvalue())

    def test_transport_error_still_stops_the_loop(self):
        cfg, rows = self._setup()

        def fake_model(*args, **kwargs):
            raise P._ModelFailure("сервер упав")

        output = io.StringIO()
        with mock.patch.object(P, "_ask_llm_model", side_effect=fake_model), \
                contextlib.redirect_stdout(output):
            verdicts, error = P.quality_judge_rows(cfg, "{}", rows)
        self.assertIn("сервер упав", error or "")
        self.assertEqual(verdicts, {})
        self.assertIn("суддю зупинено", output.getvalue())


class CacheHitsQualityLoopTests(unittest.TestCase):
    def _run(self, root, cfg, args, fake_translate, fake_model):
        output = io.StringIO()
        with mock.patch.object(P, "translate_batch", side_effect=fake_translate), \
                mock.patch.object(P, "_ask_llm_model", side_effect=fake_model), \
                contextlib.redirect_stdout(output):
            P.cmd_translate(cfg, args)
        return output.getvalue()

    def test_include_cache_hits_judges_and_writes_translation_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            cfg = make_cfg(root)
            cfg["quality_loop"] = {"enabled": True, "min_ok": 0.98,
                                   "include_cache_hits": True}
            script = root / "game/tl/ukrainian/script.rpy"
            script.write_text(
                'translate ukrainian start:\n\n'
                '    # e "First line"\n    e "Already translated"\n\n'
                '    # e "Second line"\n    e ""\n',
                encoding="utf-8")
            items = P.parse(script.read_text(encoding="utf-8"))[1]
            keys = [item.key for item in items]

            def fake_translate(_cfg, _glossary, batch, _context, _retries, failures):
                return {item.key: "Свіжий переклад" for item in batch}

            judge_max_tokens_seen = []

            def model(cfg_, llm_, payload, ids, schema, system, user,
                      temperature=None, reasoning_effort=None, parse_result=None,
                      max_tokens=None):
                if "verdicts" in schema.get("properties", {}):
                    judge_max_tokens_seen.append(max_tokens)
                    count = len(ids)
                    if model.rounds == 0:
                        model.rounds += 1
                        verdicts = ["minor"] + ["ok"] * (count - 1)
                        details = [{"index": 0, "categories": ["style"],
                                    "comment": "калька", "suggested_uk": ""}]
                    else:
                        verdicts = ["ok"] * count
                        details = []
                    data = {"verdicts": {str(i): verdicts[i]
                                         for i in range(count)},
                            "details": details}
                    return parse_result(data, ids)
                return {"0": "Покращений кешований варіант"}
            model.rounds = 0

            output = self._run(
                root, cfg,
                SimpleNamespace(limit=None, only=None, force=False),
                fake_translate, model)
            script_items = P.parse(script.read_text(encoding="utf-8"))[1]
            # The cache-hit row was judged, rewritten and persisted in the tl.
            self.assertEqual(script_items[0].current,
                             "Покращений кешований варіант")
            self.assertEqual(script_items[1].current, "Свіжий переклад")
            self.assertIn("quality: ok 2/2 (100.0%)", output)
            # The accepted cache-hit variant went to the translation cache…
            cache_rows = [json.loads(line) for line in
                          (root / "cache.jsonl")
                          .read_text(encoding="utf-8").splitlines()]
            by_key = {}
            for row in cache_rows:
                by_key[row["key"]] = row["uk"]
            self.assertEqual(by_key[keys[0]], "Покращений кешований варіант")
            self.assertEqual(by_key[keys[1]], "Свіжий переклад")
            # …and never to manual.jsonl (it is not a manual row).
            manual_path = root / "manual.jsonl"
            if manual_path.exists():
                manual_rows = [json.loads(line) for line in
                               manual_path.read_text(encoding="utf-8")
                               .splitlines() if line.strip()]
                self.assertEqual(manual_rows, [])
            # Judge keeps the configured extra_body.max_tokens by default.
            self.assertTrue(judge_max_tokens_seen)
            self.assertTrue(all(mt is None for mt in judge_max_tokens_seen))


if __name__ == "__main__":
    unittest.main()