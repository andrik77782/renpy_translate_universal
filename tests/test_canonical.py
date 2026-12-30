import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from tests import _bootstrap  # noqa: F401

import pipeline as P
from renpy_tl import canonical as C
from renpy_tl import lore as L


def _write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _profile(tmp):
    tmp = Path(tmp)
    workspace = tmp / "workspace"
    game = workspace / "game"
    game.mkdir(parents=True)
    glossary = tmp / "glossary.json"
    _write(glossary, json.dumps({
        "characters": {},
        "speaker_gender": {"f": ["Kyra"], "m": ["Manual"]},
    }, ensure_ascii=False))
    lore = tmp / "lore.json"
    _write(lore, json.dumps({"characters": {}}))
    cfg = {
        "workspace": workspace,
        "game_dir": game,
        "cache": tmp / "cache" / "translations.jsonl",
        "build_dir": tmp / "build",
        "glossary": glossary,
        "lore": lore,
        "llm": {"model": "test", "base_url": "http://127.0.0.1:9/v1"},
        "lore_min_lines": 1,
    }
    return cfg


class CanonicalScanTests(unittest.TestCase):
    def test_scan_recurses_resolves_defaults_and_ignores_tl(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "game"
            _write(game / "defs.rpy",
                   'define Kyra = Character("Kyra"); define Pepper = Character(_("Pepper"))\n')
            _write(game / "sub" / "characters.rpy",
                   'define A = Character("[persistent.A_name]")\n'
                   'define Aw = Character(_("[persistent.A_name] (whispering)"))\n'
                   'define N = Character(None, kind=nvl)\n')
            _write(game / "01_other.rpy", 'default persistent.A_name = "Ain"\n')
            _write(game / "tl" / "ukrainian" / "ignored.rpy",
                   'define Ignored = Character("Ignored")\n')
            table = C.scan_canonical(game, {"speaker_gender": {
                "f": ["Kyra", "Pepper"], "m": ["A"]}})
            self.assertEqual(table["Kyra"]["name"], "Kyra")
            self.assertEqual(table["Pepper"]["name"], "Pepper")
            self.assertEqual(table["A"]["name"], "Ain")
            self.assertEqual(table["A"]["gender"], "m")
            self.assertEqual(table["Aw"]["name"], "Ain")
            self.assertEqual(table["N"]["kind"], "narrator")
            self.assertTrue(table["Kyra"]["literal"])
            self.assertTrue(table["N"]["literal"])
            self.assertEqual(table["Kyra"]["name_uk"], "")
            self.assertNotIn("Ignored", table)
            self.assertEqual(table["Kyra"]["source"], "defs.rpy")

    def test_generic_named_narrator_and_suffixes(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "game"
            _write(game / "defs.rpy", "\n".join([
                'define G = Character("Guard (whispering)")',
                'define C = Character("Citizen")',
                'define Q = Character("???")',
                'define S = Character("Settlement Worker")',
                'define K = Character("Kyra (thinking)")',
                'define N = Character("")',
            ]))
            table = C.scan_canonical(game)
            for code in ("G", "C", "Q", "S"):
                self.assertEqual(table[code]["kind"], "generic")
            self.assertEqual(table["G"]["name"], "Guard")
            self.assertEqual(table["K"]["kind"], "named")
            self.assertEqual(table["K"]["name"], "Kyra")
            self.assertEqual(table["N"]["kind"], "narrator")

    def test_glossary_names_and_nonliteral_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "game"
            _write(game / "defs.rpy", "\n".join([
                'define Z = Character(pov_view, ...)',
                'define Zt = Character("Zaton")',
                'define Zw = Character("Zaton")',
                'define Yz = Character("Zaton")',
                'define Ky = Character("Kyra")',
                'define Kyw = Character("Kyra")',
                'define W = Character("Zahra")',
                'define Q = Character("Queen")',
                'define G = Character("Guard")',
            ]))
            glossary = {"characters": {
                "Z, Zt, Zw, Yz": "Затон (Zaton), «Слідопит пустели» — гравець; ...",
                "Ky, Kyw": "Кіра — жіноча; ...",
                "W": "Захра — жіноча; ...",
                "Q, Qw": "Королева Мернейт — жіноча; ...",
                "G": "Вартовий — ...",
            }}
            table = C.scan_canonical(game, glossary)
            for code in ("Z", "Zt", "Zw", "Yz"):
                self.assertEqual(table[code]["name_uk"], "Затон")
            for code in ("Ky", "Kyw"):
                self.assertEqual(table[code]["name_uk"], "Кіра")
            self.assertEqual(table["W"]["name_uk"], "Захра")
            self.assertIn("Мернейт", table["Q"]["name_uk"])
            self.assertEqual(table["G"]["name_uk"], "Вартовий")
            self.assertEqual(table["Z"]["name"], "pov_view")
            self.assertFalse(table["Z"]["literal"])
            self.assertTrue(table["Ky"]["literal"])

    def test_gender_exact_and_variant_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / "game"
            _write(game / "defs.rpy", "\n".join([
                'define A = Character("Ain")', 'define Aw = Character("Ain")',
                'define Z = Character("Zaton")', 'define Zt = Character("Zaton")',
                'define Ky = Character("Kyra")',
            ]))
            table = C.scan_canonical(game, {"speaker_gender": {
                "f": ["A", "Ky"], "m": ["Z"]}})
            self.assertEqual(table["A"]["gender"], "f")
            self.assertEqual(table["Aw"]["gender"], "f")
            self.assertEqual(table["Z"]["gender"], "m")
            self.assertEqual(table["Zt"]["gender"], "m")
            self.assertEqual(table["Ky"]["gender"], "f")


class CanonicalApplyTests(unittest.TestCase):
    def test_named_generic_and_manual_cards(self):
        canonical = {
            "Kyra": {"name": "Kyra", "name_uk": "Кіра", "literal": True,
                     "kind": "named", "gender": "f"},
            "Guard": {"name": "Guard", "name_uk": "Вартовий", "literal": True,
                      "kind": "generic", "gender": "m"},
        }
        named = C.apply_canonical_entry("Kyra", {
            "uk": "Неправильно", "gender": "жіноча", "title": "Зберегти"}, canonical)
        self.assertEqual(named["uk"], "Кіра")
        self.assertEqual(named["gender"], "жіноча")
        self.assertEqual(named["title"], "Зберегти")
        generic = C.apply_canonical_entry("Guard", {"uk": "Стара"}, canonical)
        self.assertEqual(generic["uk"], "Вартовий (безіменний)")
        self.assertEqual(generic["gender"], "чоловіча")
        self.assertEqual(generic["source"], "canonical")
        self.assertFalse(generic["manual"])
        manual = {"uk": "Ручна", "manual": True}
        self.assertEqual(C.apply_canonical_entry("Kyra", manual, canonical), manual)

    def test_literal_and_nonliteral_display_names(self):
        canonical = {
            "Literal": {"name": "Kyra", "literal": True, "kind": "named"},
            "Nonliteral": {"name": "pov_view", "literal": False, "kind": "named"},
        }
        literal = C.apply_canonical_entry("Literal", {"uk": "Стара"}, canonical)
        nonliteral = C.apply_canonical_entry("Nonliteral", {"uk": "Залишити"}, canonical)
        self.assertEqual(literal["uk"], "Kyra")
        self.assertEqual(nonliteral["uk"], "Залишити")

    def test_generic_suffix_is_not_duplicated(self):
        canonical = {"Guard": {
            "name": "Guard (безіменний)", "name_uk": "Вартовий (безіменний)",
            "literal": True, "kind": "generic", "gender": "m",
        }}
        result = C.apply_canonical_entry("Guard", {}, canonical)
        self.assertEqual(result["uk"], "Вартовий (безіменний)")

    def test_generate_lore_uses_canonical_and_skips_generic_llm(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _profile(tmp)
            game = Path(cfg["game_dir"])
            _write(game / "defs.rpy", "\n".join([
                'define Kyra = Character("Kyra")',
                'define Guard = Character("Guard")',
                'define Manual = Character("Manual")',
            ]))
            tl = Path(cfg["workspace"]) / "game" / "tl" / "ukrainian" / "scripts"
            _write(tl / "a.rpy", """translate ukrainian start_kyra:
    # Kyra "Hello."
    Kyra "Привіт."

translate ukrainian start_guard:
    # Guard "Halt."
    Guard "Стій."

translate ukrainian start_manual:
    # Manual "Hi."
    Manual "Привіт."
""")
            manual = {"uk": "Ручний", "title": "", "gender": "", "role": "",
                      "relations": "", "address_to": "", "voice": "", "notes": "",
                      "source": "manual", "manual": True}
            _write(cfg["lore"], json.dumps({"characters": {"Manual": manual}},
                                           ensure_ascii=False))
            calls = []

            def chat(cfg, system, user, schema):
                payload = json.loads(user)
                calls.append((system, payload))
                if system == L.MAP_SYSTEM:
                    return {"facts": [{"fact": "Kyra is a named character.",
                                       "quote": "Hello."}]}
                return {"uk": "Неправильне", "title": "", "gender": "жіноча",
                        "role": "", "relations": "", "address_to": "", "voice": "",
                        "notes": "", "source": "auto"}

            L.generate_lore(cfg, chat=chat)
            result = json.loads(Path(cfg["lore"]).read_text(encoding="utf-8"))
            self.assertEqual(result["characters"]["Kyra"]["uk"], "Kyra")
            self.assertEqual(result["characters"]["Kyra"]["gender"], "жіноча")
            self.assertEqual(result["characters"]["Guard"]["source"], "canonical")
            self.assertEqual(result["characters"]["Guard"]["uk"], "Guard (безіменний)")
            self.assertEqual(result["characters"]["Manual"], manual)
            self.assertEqual(len(calls), 2)  # map + reduce for Kyra only
            self.assertNotIn("Guard", json.dumps(calls, ensure_ascii=False))
            reduce_payload = [payload for system, payload in calls
                              if system == L.REDUCE_SYSTEM][0]
            self.assertIn("Canonical name (use exactly): Kyra; gender: f",
                          reduce_payload["canonical"])

    def test_cli_canonical_writes_valid_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _profile(tmp)
            _write(Path(cfg["game_dir"]) / "defs.rpy",
                   'define Kyra = Character("Kyra")\n')
            config = Path(tmp) / "config.json"
            _write(config, json.dumps({
                "workspace": "workspace", "game_dir": "game",
                "cache": "cache/translations.jsonl", "build_dir": "build",
                "glossary": "glossary.json", "lore": "lore.json",
            }, ensure_ascii=False))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                P.main(["canonical", "--config", str(config)])
            path = Path(tmp) / "cache" / "canonical.json"
            self.assertTrue(path.is_file())
            self.assertIn("Kyra", json.loads(path.read_text(encoding="utf-8")))
            self.assertIn("canonical: кодів 1", output.getvalue())
            self.assertIn("canonical", P.COMMANDS)


if __name__ == "__main__":
    unittest.main()
