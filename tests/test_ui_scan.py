import argparse, tempfile, unittest
from pathlib import Path

try:
    from ._bootstrap import ROOT
except ImportError:
    from _bootstrap import ROOT

import pipeline, ui_scan

GAME = '''define e = Character("Eileen")
screen menu():
    textbutton "Start Game" action Start()
    text _("Known")
    add "gui/logo.png"
    textbutton 'Say "hi"' action Notify("Saved!")
init python:
    names = ["Red Apple"]
label start:
    e "Dialogue line"
    "Narration line"
'''


class UiTest(unittest.TestCase):
    def test_noise_and_formatted_strings(self):
        src = '''init python:
    def f():
        """Docstring Here."""
        print("Debug Message")
        raise ValueError("Bad Value")
        x = "sit couch"
screen s():
    text "Step {}".format(n)
    text "Page " + str(n)
    text "H"
'''
        got = {v: c for v, _, c, _ in ui_scan.scan(src)}
        self.assertEqual(got, {"Step {}": "blocked", "Page ": "blocked"})

    def test_marked_dynamic_strings_are_blocked(self):
        src = '''screen s():
    text _("Hello" + name)
    text __('Hello ' + name)
    text _("Count {}".format(n))
    text __('Page {}'.format(n))
    text _p("Flow " + name)
    text _("Static One")
    text __('Static Two')
    text _p("Static Three")
'''
        # Keep rows as a list so equal values cannot be hidden by dict dedup.
        got = [(value, confidence) for value, _, confidence, _ in ui_scan.scan(src)]
        self.assertEqual(got, [
            ("Hello", "blocked"), ("Hello ", "blocked"),
            ("Count {}", "blocked"), ("Page {}", "blocked"),
            ("Flow ", "blocked"), ("Static One", "auto"),
            ("Static Two", "auto"), ("Static Three", "review")])

    def test_triple_single_quote_preserves_escaped_double_quote(self):
        self.assertEqual(ui_scan.decode("'''", 'Say \\"hi\\".'), 'Say "hi".')

    def test_fstrings_are_blocked(self):
        src = '''screen s():
    text f"hello {name}"
    text F"Goodbye {name}"
    text _(f"Welcome {name}")
'''
        got = {v: c for v, _, c, _ in ui_scan.scan(src)}
        self.assertEqual(got, {
            "hello {name}": "blocked", "Goodbye {name}": "blocked",
            "Welcome {name}": "blocked"})

    def test_scan(self):
        got = {v: c for v, _, c, _ in ui_scan.scan(GAME)}
        self.assertEqual(got, {
            "Eileen": "auto", "Start Game": "auto", "Known": "auto",
            'Say "hi"': "auto", "Saved!": "auto", "Red Apple": "review"})

    def test_pronoun_slash_phrases_are_not_file_paths(self):
        src = '''screen pronouns():
    textbutton "They/Them" action Start()
    text "He/Him"
    text "/images/menu.png"
    text "gui/logo.png"
    text "#ff00aa"
'''
        got = {v: c for v, _, c, _ in ui_scan.scan(src)}
        self.assertEqual(got, {"They/Them": "auto", "He/Him": "auto"})

    def test_stage_dedupes_reruns_and_takes_marked_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "game" / "tl" / "ukrainian"
            tl.mkdir(parents=True)
            (root / "game" / "screens.rpy").write_text(GAME, encoding="utf-8")
            (tl / "screens.rpy").write_text(
                'translate ukrainian strings:\n    old "Known"\n    new "x"\n', encoding="utf-8")
            cfg = {"workspace": root, "build_dir": root / "build"}
            args = argparse.Namespace(file=None)
            pipeline.cmd_ui(cfg, args)
            out = tl / "ui_strings.rpy"
            first = out.read_text(encoding="utf-8")
            self.assertNotIn('old "Known"', first)
            self.assertIn('old "Say \\"hi\\""', first)
            pipeline.cmd_ui(cfg, args)
            self.assertEqual(out.read_text(encoding="utf-8"), first)
            review = root / "build" / "ui_review.tsv"
            review.write_text(review.read_text(encoding="utf-8").replace("\n\t", "\n1\t"),
                              encoding="utf-8")
            pipeline.cmd_ui(cfg, argparse.Namespace(file=str(review)))
            text = out.read_text(encoding="utf-8")
            self.assertIn('old "Red Apple"', text)
            items = pipeline.parse(text, "ukrainian")[1]
            self.assertEqual(len(items), len({i.source for i in items}))
            self.assertEqual(len(items), 5)
    def test_marked_rows_must_match_place_and_text_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tl = root / "game" / "tl" / "ukrainian"
            tl.mkdir(parents=True)
            (root / "game" / "screens.rpy").write_text(
                'screen s():\n    text _p("Alpha Text")\n    text _p("Beta Text")\n',
                encoding="utf-8")
            cfg = {"workspace": root, "build_dir": root / "build"}
            pipeline.cmd_ui(cfg, argparse.Namespace(file=None))
            review = root / "build" / "ui_review.tsv"
            rows = [line.split("\t") for line in
                    review.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 3)
            rows[1][2], rows[2][2] = rows[2][2], rows[1][2]
            rows[1][0] = rows[2][0] = "1"
            review.write_text("\n".join("\t".join(r) for r in rows) + "\n",
                              encoding="utf-8")
            pipeline.cmd_ui(cfg, argparse.Namespace(file=str(review)))
            self.assertFalse((tl / "ui_strings.rpy").exists())


if __name__ == "__main__":
    unittest.main()
