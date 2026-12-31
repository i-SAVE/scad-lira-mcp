"""Synthetic-only tests for human review and optional standalone MCP configuration."""
import json
from pathlib import Path
import tempfile
import tomllib
import unittest

from uzel.dataset import build
from uzel.labels import join
from uzel.revision import read_lines


class LabelsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dataset = self.root / "example.uzel-private"
        summary = build(None, None, self.dataset, demo=True)
        self.file = self.root / "labels.local.json"
        self.out = self.root / "reviewed.local.jsonl"
        self.marks = [dict(id=row["id"], decision="unreviewed", comment="")
                      for row in read_lines(self.dataset / "cases.jsonl")]
        self.pair = [summary["sources"][name]["sha256"] for name in ("before", "after")]

    def submit(self, **changes):
        data = {"schema": "uzel.labels.v1", "source_sha256": self.pair,
                "labels": self.marks, "authorizes_model_edits": False}
        self.file.write_text(json.dumps({**data, **changes}), encoding="utf-8")
        return join(self.dataset, self.file, self.out)

    def test_only_reviewed_cases_are_joined_without_modifying_evidence(self):
        raw = (self.dataset / "cases.jsonl").read_bytes()
        self.marks[0].update(decision="repair", comment="Verified on an invented example")
        self.marks[1].update(decision="uncertain")
        self.assertEqual(self.submit(labels=self.marks[::-1]), 2)
        first, second = list(read_lines(self.out))
        self.assertEqual(first["case"]["id"], self.marks[0]["id"])
        self.assertEqual(first["case"]["intent"], "unconfirmed")
        self.assertEqual(first["human_label"]["decision"], "repair")
        self.assertEqual(second["human_label"]["decision"], "uncertain")
        self.assertFalse(first["authorizes_model_edits"])
        self.assertFalse(first["auto_apply"])
        self.assertFalse(first["solver_verified"])
        self.assertEqual(raw, (self.dataset / "cases.jsonl").read_bytes())
        with self.assertRaises(ValueError):
            self.submit()

    def test_wrong_revision_unexpected_ids_or_write_authority_fail_closed(self):
        self.marks[0]["decision"] = "design"
        for changes in (dict(source_sha256=self.pair[::-1]), dict(authorizes_model_edits=True),
                        dict(authorizes_model_edits=0), dict(labels=self.marks[:-1]),
                        dict(labels=self.marks + self.marks[:1]), dict(auto_apply=True),
                        dict(labels=[dict(self.marks[0], id="absent"), *self.marks[1:]])):
            with self.assertRaises(ValueError):
                self.submit(**changes)
        self.assertFalse(self.out.exists())

    def test_empty_labels_and_unjustified_repair_are_rejected(self):
        with self.assertRaises(ValueError):
            self.submit()
        for decision in ("repair", "allow", True):
            self.marks[0].update(decision=decision, comment=" ")
            with self.assertRaises(ValueError):
                self.submit()
        self.assertFalse(self.out.exists())

    def test_tampered_dataset_is_rejected_even_for_unrelated_files(self):
        self.marks[0]["decision"] = "noise"
        with (self.dataset / "edits.jsonl").open("ab") as stream:
            stream.write(b"\n")
        with self.assertRaisesRegex(ValueError, "edits.jsonl"):
            self.submit()
        self.assertFalse(self.out.exists())


class ProfileTests(unittest.TestCase):
    def test_only_the_synthetic_file_is_exposed(self):
        from uzel.client_profiles import generate
        with tempfile.TemporaryDirectory() as folder:
            root = generate(Path(folder) / "Локальный тест.uzel-private")
            demo = root / "demo.local.json"
            js = json.loads((root / "mcp-servers.local.json").read_bytes())
            toml = tomllib.loads((root / "codex.local.toml").read_text(encoding="utf-8"))
            launch = js["mcpServers"]["uzel-demo"]
            codex = toml["mcp_servers"]["uzel-demo"]
            self.assertEqual(set(js["mcpServers"]), {"uzel-demo"})
            self.assertEqual(codex["command"], launch["command"])
            self.assertEqual(codex["args"], launch["args"])
            self.assertEqual(launch["args"][0], "-I")
            self.assertTrue(Path(launch["args"][1]).is_file())
            self.assertEqual(launch["args"][2:], ["mcp", "--model", str(demo)])
            self.assertEqual(len(json.loads(demo.read_bytes())["nodes"]), 132)
            with self.assertRaises(ValueError):
                generate(root)
