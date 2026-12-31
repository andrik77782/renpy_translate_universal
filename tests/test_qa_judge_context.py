"""GPU-free регресії: QA-суддя отримує той самий контекст, що й перекладач.

JudgeRunner будує system/payload як renpy_tl.llm (system_prompt + lore/glossary
контекст + gender + interpolation-правила + context/context_after) плюс QA-override
і рубрику судді; дефолт rubric_version піднято до v2.
"""
import inspect
import json
import tempfile
import unittest
from pathlib import Path

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import qa_judge as Q
from renpy_tl import llm as L


TL_SOURCE = '''translate ukrainian test:
    # Qiu "First line."
    Qiu "Перший рядок."
    # Qiu "I need [persistent.mom] here."
    Qiu "Мені потрібна [persistent.mom] тут."
    # Qiu "Third line."
    Qiu "Третій рядок."
'''

LONG_SOURCE = "translate ukrainian test:\n" + "".join(
    '    # Qiu "Line %d."\n    Qiu "Рядок %d."\n' % (i, i)
    for i in range(1, 9))


def make_profile(tmp, context_after=0, glossary_ok=True, with_lore=True):
    tmp = Path(tmp)
    workspace = tmp / "workspace"
    tl = workspace / "game" / "tl" / "ukrainian"
    tl.mkdir(parents=True)
    (tl / "a.rpy").write_text(TL_SOURCE, encoding="utf-8")
    glossary_path = tmp / "glossary.json"
    if glossary_ok:
        glossary = {
            "style": "Жива українська.",
            "speaker_gender": {"f": ["Qiu"]},
            "interpolations": {"persistent.mom": {"uk": "мама"}},
            "terms": {"Wasteland": "Пустеля"},
        }
        glossary_path.write_text(
            json.dumps(glossary, ensure_ascii=False), encoding="utf-8")
    cfg = {
        "workspace": workspace,
        "cache": tmp / "cache" / "translations.jsonl",
        "glossary": glossary_path,
        "llm": {"model": "test-model", "base_url": "http://127.0.0.1:9/v1",
                "extra_body": {"reasoning_effort": "none"},
                "judge_reasoning_effort": "low"},
        "context_after": context_after,
    }
    if with_lore:
        lore_path = tmp / "lore.json"
        lore = {
            "story": "Пустеля і Зета.",
            "characters": {"Qiu": {"uk": "Цю", "role": "провідниця"}},
        }
        lore_path.write_text(json.dumps(lore, ensure_ascii=False), encoding="utf-8")
        cfg["lore"] = lore_path
    return cfg


class MakePayloadContextTests(unittest.TestCase):
    def test_payload_has_gender_context_and_context_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_profile(tmp, context_after=2)
            rows = Q.collect_rows(cfg)
            runner = Q.JudgeRunner(cfg, "local", "test-model")
            genders = runner.translator_genders()
            self.assertEqual(genders.get("Qiu"), "f")
            # Перший рядок: контекст порожній, gender є, after = 2 наступні.
            payload = Q.make_payload(rows[:1], genders=genders)
            self.assertEqual(payload["context"], [])
            self.assertEqual(payload["lines"][0]["gender"], "f")
            self.assertEqual([item["en"] for item in payload["context_after"]],
                             ["I need [persistent.mom] here.", "Third line."])
            # Другий рядок: context з попереднім перекладом (uk), after = 1.
            payload = Q.make_payload(rows[1:2], genders=genders)
            self.assertEqual(payload["context"], [
                {"speaker": "Qiu", "en": "First line.", "uk": "Перший рядок."}])
            self.assertEqual([item["en"] for item in payload["context_after"]],
                             ["Third line."])
            # Невідомий спікер — без поля gender.
            unknown = [{"key": "k", "file": "a.rpy", "speaker": "Zzz",
                        "en": "Hello.", "uk": "Привіт.", "context": [],
                        "after": []}]
            payload = Q.make_payload(unknown, genders=genders)
            self.assertNotIn("gender", payload["lines"][0])

    def test_context_after_zero_omits_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_profile(tmp, context_after=0)
            rows = Q.collect_rows(cfg)
            runner = Q.JudgeRunner(cfg, "local", "test-model")
            for row in rows:
                self.assertEqual(row["after"], [])
            payload = Q.make_payload(rows, genders=runner.translator_genders())
            self.assertNotIn("context_after", payload)
            # context_after бере з останнього рядка батчу: порожній -> немає поля.
            payload = Q.make_payload(rows[:2])
            self.assertNotIn("context_after", payload)


class BodyForBatchContextTests(unittest.TestCase):
    def body(self, cfg, rows):
        runner = Q.JudgeRunner(cfg, "local", "test-model")
        return runner.body_for_batch(rows)

    def test_system_contains_translator_context_and_qa_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_profile(tmp, context_after=1)
            rows = Q.collect_rows(cfg)
            body = self.body(cfg, rows[:2])
            system = body["messages"][0]["content"]
            self.assertIn(L.system_prompt(cfg), system)
            self.assertIn("Current script file: a.rpy", system)
            # Lore-фрагмент (story + персонаж) потрапляє в контекст.
            self.assertIn("Пустеля і Зета.", system)
            self.assertIn("Цю", system)
            # Gender-правило й interpolation-правило для [persistent.mom].
            self.assertIn(L.SPEAKER_GENDER_RULE, system)
            self.assertIn("Interpolation placeholders in this batch", system)
            self.assertIn("[persistent.mom]", system)
            # QA-override і рубрика судді поверх контексту перекладача.
            self.assertIn(Q.QA_OVERRIDE, system)
            self.assertIn("suggested_uk", system)
            for category in Q.CATEGORIES:
                self.assertIn(category, system)
            # Payload: gender у рядку та context_after з останнього рядка батчу.
            user = json.loads(body["messages"][1]["content"])
            self.assertEqual(user["lines"][1]["gender"], "f")
            self.assertEqual([item["en"] for item in user["context_after"]],
                             ["Third line."])
            # reasoning_effort судді досі перекриває extra_body.
            self.assertEqual(body["reasoning_effort"], "low")

    def test_fallback_to_legacy_system_when_glossary_file_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_profile(tmp, glossary_ok=False, with_lore=False)
            rows = Q.collect_rows(cfg)
            runner = Q.JudgeRunner(cfg, "local", "test-model")
            body = self.body(cfg, rows)
            system = body["messages"][0]["content"]
            # Старий промпт лишається сумісним фолбеком без QA-override.
            self.assertEqual(system, Q.build_system_prompt(runner.glossary))
            self.assertIn("suggested_uk", system)


class CollectRowsContextTests(unittest.TestCase):
    def test_rows_carry_context_with_uk_and_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_profile(tmp, context_after=2)
            rows = Q.collect_rows(cfg)
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["context"], [])
            self.assertEqual([item["en"] for item in rows[0]["after"]],
                             ["I need [persistent.mom] here.", "Third line."])
            self.assertEqual(rows[2]["context"][-1], {
                "speaker": "Qiu", "en": "I need [persistent.mom] here.",
                "uk": "Мені потрібна [persistent.mom] тут."})
            self.assertEqual(rows[2]["after"], [])
            for row in rows:
                for field in ("key", "file", "line", "speaker", "origin",
                              "en", "uk", "context", "after", "uk_sha1"):
                    self.assertIn(field, row)

    def test_context_is_capped_at_six_previous_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "workspace" / "game" / "tl" / "ukrainian").mkdir(parents=True)
            (tmp / "workspace" / "game" / "tl" / "ukrainian" / "a.rpy").write_text(
                LONG_SOURCE, encoding="utf-8")
            cfg = {
                "workspace": tmp / "workspace",
                "cache": tmp / "cache" / "translations.jsonl",
                "glossary": tmp / "glossary.json",
                "llm": {"model": "test-model", "base_url": "http://127.0.0.1:9/v1"},
            }
            rows = Q.collect_rows(cfg)
            self.assertEqual(len(rows), 8)
            for row in rows:
                self.assertLessEqual(len(row["context"]), 6)
            self.assertEqual([item["en"] for item in rows[-1]["context"]],
                             ["Line %d." % i for i in range(2, 8)])

    def test_default_rubric_version_is_v2(self):
        self.assertEqual(Q.DEFAULT_RUBRIC_VERSION, "v2")
        signature = inspect.signature(Q.run)
        self.assertEqual(signature.parameters["rubric_version"].default, "v2")


if __name__ == "__main__":
    unittest.main()
