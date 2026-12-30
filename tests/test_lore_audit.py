import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import _bootstrap  # noqa: F401
except ImportError:
    from tests import _bootstrap  # noqa: F401

import pipeline as P
from renpy_tl import lore_audit as A
from renpy_tl.canonical import apply_canonical_entry


ROOT = Path(__file__).resolve().parents[1]


def _card(**changes):
    card = {field: "" for field in (
        "uk", "title", "gender", "role", "relations", "address_to", "voice", "notes")}
    card["manual"] = True
    card.update(changes)
    return card


def _canonical(kind="named", name_uk="", gender=""):
    return {"kind": kind, "name": "", "name_uk": name_uk, "gender": gender}


def _issues(result, key):
    return [row["issue"] for row in result["rows"] if row["key"] == key]


def _write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, (dict, list)):
        data = json.dumps(data, ensure_ascii=False)
    path.write_text(data, encoding="utf-8")


class LoreAuditTests(unittest.TestCase):
    def test_named_name_mismatch_empty_and_row_structure(self):
        canonical = {
            "Kyra": _canonical(name_uk="Кіра"),
            "Empty": _canonical(name_uk="Порожній"),
        }
        lore = {"characters": {
            "Kyra, Kyw": _card(uk="Kyra"),
            "Empty": _card(uk=""),
        }}
        result = A.audit_lore({}, lore=lore, glossary={}, canonical=canonical)
        self.assertEqual(result["counts"]["uk_mismatch"], 1)
        self.assertEqual(result["counts"]["uk_empty"], 1)
        self.assertEqual(_issues(result, "Kyra, Kyw"), ["uk_mismatch"])
        row = next(row for row in result["rows"] if row["issue"] == "uk_mismatch")
        self.assertEqual(row["code"], "Kyra")
        self.assertEqual(set(row), {"key", "code", "issue", "field", "detail"})
        self.assertEqual(sum(result["counts"].values()), len(result["rows"]))

    def test_generic_rich_card_and_canonical_template(self):
        canonical = {
            "Guard": _canonical(kind="generic", name_uk="Вартовий"),
            "Other": _canonical(kind="generic", name_uk="Інший"),
        }
        template = apply_canonical_entry("Other", {}, canonical)
        template["manual"] = True
        lore = {"characters": {
            "Guard": _card(uk="Вартовий", role="Охоронець палацу",
                           notes="Конкретна біографія охоронця."),
            "Other": template,
        }}
        result = A.audit_lore({}, lore=lore, glossary={}, canonical=canonical)
        self.assertEqual(_issues(result, "Guard"), ["generic_rich_card"])
        self.assertNotIn("generic_rich_card", _issues(result, "Other"))

    def test_duplicate_uk_ignores_narrator_empty_and_generic(self):
        canonical = {
            "W1": _canonical(), "W2": _canonical(),
            "Narr": _canonical(kind="narrator"),
            "Empty": _canonical(), "Generic": _canonical(kind="generic"),
        }
        lore = {"characters": {
            "W1": _card(uk="  ЗАХРА   "), "W2": _card(uk="захра"),
            "Narr": _card(uk="Захра"), "Empty": _card(uk=""),
            "Generic": _card(uk="Захра"),
        }}
        result = A.audit_lore({}, lore=lore, glossary={}, canonical=canonical)
        self.assertEqual(result["counts"]["duplicate_uk"], 2)
        self.assertEqual({row["key"] for row in result["rows"]
                          if row["issue"] == "duplicate_uk"}, {"W1", "W2"})

    def test_gender_checks_and_generic_info(self):
        canonical = {
            "F": _canonical(gender="f"), "M": _canonical(gender="m"),
            "Ok": _canonical(gender="f"), "G": _canonical(kind="generic"),
        }
        lore = {"characters": {
            "F": _card(uk="F", gender=""),
            "M": _card(uk="M", gender="жіноча"),
            "Ok": _card(uk="Ok", gender="жіноча"),
            "G": _card(uk="G", gender="чоловіча"),
        }}
        result = A.audit_lore({}, lore=lore, glossary={}, canonical=canonical)
        self.assertEqual(result["counts"]["gender_missing"], 1)
        self.assertEqual(result["counts"]["gender_mismatch"], 1)
        self.assertEqual(result["counts"]["generic_gender"], 1)
        self.assertNotIn("gender_missing", _issues(result, "Ok"))
        self.assertNotIn("gender_mismatch", _issues(result, "Ok"))
        self.assertNotIn("gender_mismatch", _issues(result, "G"))

    def test_address_forbidden_and_explained_english_form(self):
        codes = ("A", "B", "C", "D")
        canonical = {code: _canonical() for code in codes}
        lore = {"characters": {
            "A": _card(uk="A", relations="до persistent.mom звертається «сис»"),
            "B": _card(uk="B", notes="sis"),
            "C": _card(uk="C", notes="sis (англ.) тато"),
            "D": _card(uk="D", notes="папа"),
        }}
        result = A.audit_lore({}, lore=lore, glossary={}, canonical=canonical)
        self.assertEqual({row["key"] for row in result["rows"]
                          if row["issue"] == "address_forbidden"}, {"A", "B", "D"})
        self.assertNotIn("address_forbidden", _issues(result, "C"))

    def test_mixed_gender_is_info(self):
        result = A.audit_lore({}, glossary={}, canonical={
            "F": _canonical(gender="f")} , lore={"characters": {
                "F": _card(uk="F", gender="жіноча",
                           notes="Вона сказала. Він був тут.")} })
        self.assertEqual(result["counts"]["mixed_gender"], 1)
        self.assertNotIn("mixed_gender", A.ERROR_ISSUES)

    def test_unknown_code_and_manual_false_are_info(self):
        result = A.audit_lore({}, glossary={"characters": {}}, canonical={}, lore={
            "characters": {"Unknown": _card(uk="Невідомий", manual=False)}})
        self.assertEqual(result["counts"]["unknown_code"], 1)
        self.assertEqual(result["counts"]["manual_false"], 1)
        self.assertNotIn("unknown_code", A.ERROR_ISSUES)
        self.assertNotIn("manual_false", A.ERROR_ISSUES)

    def test_cli_strict_exit_codes_and_tsv(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            _write(tmp / "glossary.json", {"characters": {}})
            _write(tmp / "lore.json", {"characters": {
                "Kyra": _card(uk="Kyra")}})
            _write(tmp / "cache" / "canonical.json", {
                "Kyra": _canonical(name_uk="Кіра")})
            config = {
                "game_dir": "game", "workspace": "workspace",
                "cache": "cache/translations.jsonl", "build_dir": "build",
                "glossary": "glossary.json", "lore": "lore.json",
                "llm": {"model": "test", "base_url": "http://127.0.0.1:9/v1"},
            }
            _write(tmp / "config.json", config)
            normal_out = tmp / "normal.tsv"
            strict_out = tmp / "strict.tsv"
            base = [sys.executable, str(ROOT / "pipeline.py"), "lore-audit",
                    "--config", str(tmp / "config.json")]
            normal = subprocess.run(base + ["--out", str(normal_out)], cwd=ROOT,
                                    capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(normal.returncode, 0, normal.stderr)
            self.assertIn("lore-audit: карток 1, errors 1, infos 0", normal.stdout)
            self.assertTrue(normal_out.is_file())
            self.assertTrue(normal_out.read_text(encoding="utf-8").startswith(
                "key\tcode\tissue\tfield\tdetail\n"))
            strict = subprocess.run(base + ["--strict", "--out", str(strict_out)], cwd=ROOT,
                                    capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(strict.returncode, 1, strict.stderr)
            self.assertTrue(strict_out.is_file())
            self.assertIn("lore-audit", P.COMMANDS)


if __name__ == "__main__":
    unittest.main()