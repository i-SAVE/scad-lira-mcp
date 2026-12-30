import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from install_scad import install
from uzel.assistant import answer
from uzel.checks import Review, report
from uzel.model import DEMO, normalize, parse, read

ROOT = Path(__file__).resolve().parents[1]
TXT = ROOT / "examples/portal.lira.txt"


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.data = read(DEMO)
        self.review = Review(self.data)

    def test_demo(self):
        s = self.review.summary()
        self.assertEqual((s["nodes"], s["elements"], s["restrained"]), (38, 58, 12))
        self.assertEqual(s["counts"], {"isolated": 1, "coincident": 1, "no_rigidity": 1})
        self.assertAlmostEqual(self.review.detail("elements", 17)["length_m"], 3.6)
        self.assertEqual(self.review.detail("nodes", 38)["connected"], [58])
        self.assertIn("КЭ 17", report(self.review))

    def test_invalid_input(self):
        for raw in [b"{}", b"[]", b"null", b"{", b'{"units":"mm"}']:
            with self.assertRaises(ValueError):
                parse(raw, ".json")
        for field, invalid in [("id", True), ("id", 0), ("id", 2), ("xyz", [0, 0, float("inf")])]:
            self.data["nodes"][0][field] = invalid
            with self.assertRaises(ValueError):
                normalize(self.data)
            self.data = read(DEMO)
        with self.assertRaises(ValueError):
            parse(b"binary", ".spr")  # Native input cannot be posted to the web API.

    def test_disconnected_or_bad_links(self):
        self.data["elements"].extend([
            {"id": 80, "type": 10, "nodes": [1, 9999], "rigidity": 2},
            {"id": 81, "type": 10, "nodes": [13, 1], "rigidity": 2},
            {"id": 82, "type": 10, "nodes": [2, 2], "rigidity": 2},
        ])
        result = Review(normalize(self.data))
        for code in ("zero_length", "missing_node", "repeated_node", "duplicate_element"):
            self.assertEqual(result.counts[code], 1)
        self.assertIsNone(result.detail("elements", 80)["length_m"])

    def test_3d_crossing(self):
        for dz, expected in [(0, 1), (.05, 0)]:
            data = read(TXT)
            for n, xyz in zip(data["nodes"], [[0, 0, 0], [1, 0, dz], [1, 1, 0], [0, 1, dz]]):
                n["xyz"] = xyz
            self.assertEqual(Review(data).counts["crossing"], expected)

    def test_lira(self):
        raw = TXT.read_text(encoding="utf-8").replace("Portal frame", "Рама").replace("3.5", "3,5")
        for enc in ["utf-8-sig", "cp1251"]:
            review = Review(parse(raw.encode(enc), ".txt"))
            self.assertEqual(review.detail("nodes", 3)["xyz"], [0, 0, 3.5])
            self.assertEqual(review.summary()["restrained"], 2)
            self.assertEqual(len(review.issues), 0)
        for before, after in [("M 1 ", "MM 1000 "), ("2;5", "2;2"), ("10 1", "99 1"),
                              ("0 0 0/", "R 10 : 1 1 1/")]:
            with self.assertRaises(ValueError):
                parse(raw.replace(before, after).encode(), ".txt")

    def test_empty_scad(self):
        review = Review(normalize({"source": "SCAD++", "units": "m", "nodes": [], "elements": []}))
        self.assertIn("не вернул активных узлов", report(review))

    def test_local_chat(self):
        with patch("uzel.assistant.send") as send:
            for question, word in (("Проверь схему", "КЭ 17"), ("Где опоры?", "12"),
                                   ("Узел 37", "Узел без элементов"), ("КЭ №17", "3.6"),
                                   ("Как подключить SCAD?", "Расширения")):
                self.assertIn(word, answer(self.review, {"text": question}))
            send.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows Script Host")
    def test_jscript(self):
        raw = subprocess.check_output(["cscript.exe", "//nologo", "tests/plugin_mock.js"], cwd=ROOT, timeout=15)
        result = Review(parse(raw, ".json"))
        self.assertEqual(list(result.nodes), [1, 3])
        self.assertEqual(list(result.elements), [2])
        self.assertEqual(result.data["selection"]["elements"], [2])
        self.assertEqual(result.summary()["load_cases"], 4)
        self.assertEqual(result.detail("elements", 2)["length_m"], 2)

    def test_installer(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder / "UzelFEM").mkdir()
            with self.assertRaises(ValueError):
                install(folder, folder / "local", Path(__file__))
            plugins = folder / "plugins"
            plugins.mkdir()
            path = install(plugins, folder / "local", Path(__file__))
            install(plugins, folder / "local", Path(__file__))
            encoding = "mbcs" if os.name == "nt" else "cp1251"
            self.assertRegex((path / "1049/Plugin.cfg").read_text(encoding=encoding), "Узел|Uzel")
            self.assertIn("run.py", (folder / "local/launcher.txt").read_text(encoding="utf-16"))


if __name__ == "__main__":
    unittest.main()
