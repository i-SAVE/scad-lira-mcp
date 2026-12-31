"""Portable revision tests use synthetic data only. Private file tests require explicit opt-in."""
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from uzel.assistant import answer
from uzel.cases import movement
from uzel.checks import Review
from uzel.dataset import build, measure
from uzel.handbook import HANDBOOK, lookup, system_guidance
from uzel.patterns import (assignment_audit, plate_evidence, polygon, split_examples, spring_changes,
                           support_chains)
from uzel.research_demo import describe, example
from uzel.revision import differences, pack, read_lines, unpack, verify_replay, write_lines
from uzel.scad21 import sha256
from uzel.whatif import preview_node_move, trace_support


class RevisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a, self.b = example(False), example(True)
        self.rows, self.counts = differences(self.a, self.b)

    def test_lossless_delta_and_replay(self):
        path = self.root / "edits.jsonl"
        write_lines(path, self.rows)
        original = describe(self.a, "a")
        report = verify_replay(self.a, self.b, path)
        self.assertTrue(report["match"])
        self.assertFalse(report["project_written"])
        self.assertFalse(report["resultant_verified"])
        self.assertEqual(report["by_object"]["element"]["verified"], len(self.b.eid))
        self.assertEqual(original, describe(self.a, "a"))
        self.assertEqual(self.counts["element"]["removed"], 3)
        self.assertEqual(self.counts["element"]["added"], 12)
        self.assertEqual(self.counts["unanchored_moves"], 0)

    def test_replay_rejects_missing_duplicate_or_tampered_rows(self):
        tampered = dict(self.rows[0], after={"id": 0})
        for i, bad in enumerate((self.rows[:-1], self.rows + [self.rows[0]], [tampered, *self.rows[1:]])):
            path = self.root / f"{i}.jsonl"
            write_lines(path, bad)
            with self.assertRaises(ValueError):
                verify_replay(self.a, self.b, path)

    def test_target_runs_preserve_duplicates_and_order(self):
        row = {"attrs": {"type": 4}, "domain": "element", "ids": [1, 2, 3, 3, 9, 8, 7, 8]}
        self.assertEqual(unpack(pack(row)), row)
        with self.assertRaises(ValueError):
            unpack(dict(pack(row), runs=[[1, 1000000000]]))

    def test_precision_and_unanchored_renumbering_are_not_edits_to_learn(self):
        self.b.xyz[0] += 1e-12
        self.b.bound[1] = 63
        rows, _ = differences(self.a, self.b)
        self.assertEqual(movement(rows)["numeric_only"], 1)
        self.assertEqual(movement(rows)["bound_changed"], 1)
        self.assertTrue(all(not r["auto_apply"] for r in rows))
        self.b.rigid[0] += 1
        self.assertGreater(differences(self.a, self.b)[1]["unanchored_moves"], 0)

    def test_out_of_scope_sources_fail_closed(self):
        self.b.tables["units/geometry"]["attrs"]["coefficient"] = 100
        with self.assertRaisesRegex(ValueError, "метр"):
            differences(self.a, self.b)
        self.b.tables["units/geometry"]["attrs"]["coefficient"] = 1
        self.b.meta["messages"] = 1
        with self.assertRaises(ValueError):
            differences(self.a, self.b)

    def test_four_triangle_fan_requires_all_edges_and_orientation(self):
        splits = split_examples(self.a, self.b, self.rows)
        self.assertEqual(len(splits), 3)
        self.assertTrue(all(item["center_at_corner_mean"] and item["area_residual_m2"] < 1e-10
                            for item in splits))
        self.assertEqual(len(split_examples(self.a, self.b, [
            r for r in self.rows if r["id"] != "element/300"])), 2)
        i = self.b.eindex.get(300)
        j = self.b.offset[i]
        self.b.refs[j], self.b.refs[j+1] = self.b.refs[j+1], self.b.refs[j]
        changes, _ = differences(self.a, self.b)
        self.assertEqual(len(split_examples(self.a, self.b, changes)), 2)
        self.assertIsNone(polygon(self.a, [1, 2, 2, 1]))

    def test_plane_perimeter_and_area(self):
        plates, stats = plate_evidence(self.a, self.b, self.rows)
        self.assertTrue(plates)
        surface = stats["planes"][0]
        self.assertTrue(surface["same_boundary_edges"])
        self.assertEqual(surface["boundary_max_delta_m"], 0)
        self.assertAlmostEqual(surface["before"]["area_m2"], 96)
        self.assertAlmostEqual(surface["after"]["area_m2"], 96)
        self.assertEqual(stats["orientation_flips"], 0)

    def test_load_definitions_are_separate_from_membership_and_resultants(self):
        splits = split_examples(self.a, self.b, self.rows)
        audit = assignment_audit(self.a, self.b, splits)
        self.assertEqual(audit["force_records"]["same_values_kind_direction"], 1)
        self.assertEqual(audit["force_records"]["changed_lists"], 1)
        self.assertFalse(audit["resultants_compared"])
        self.assertEqual([r["id"] for r in audit["inactive_lists"]], ["group_elem/1"])
        self.assertEqual(sum(len(r["absent_children"]) for r in audit["transfers"]), 12)
        self.b.tables["Load/1/Elem/1"]["attrs"]["values"] = [1.]
        raw = assignment_audit(self.a, self.b, splits)
        self.assertEqual(raw["force_records"].get("same_values_kind_direction", 0), 0)

    def test_support_path_and_spring_definition(self):
        changed = spring_changes(self.a, self.b)
        self.assertEqual(len(changed), 2)
        routes = support_chains(self.a, self.b, changed)
        self.assertEqual(len(routes), 12)
        self.assertTrue(all(c["same_endpoints_and_assignments"] and c["changed_parameters"] for c in routes))
        review = Review(self.b)
        result = trace_support(review, 200)
        self.assertEqual(result["status"], "unique")
        self.assertEqual(result["routes"][0]["rod"]["id"], 100)
        self.assertEqual(result["routes"][0]["plate_node"]["id"], 15)
        with self.assertRaises(ValueError):
            trace_support(review, 1)
        self.b.types[self.b.eindex.get(100)] = 10
        self.assertEqual(trace_support(Review(self.b), 200)["status"], "unresolved")

    def test_spring_directions_only_for_supported_system_and_explicit_type(self):
        self.assertEqual(spring_changes(self.a, self.b)[0]["translation_fields"], [])
        for mesh in (self.a, self.b):
            mesh.tables["rigid/3"]["attrs"]["text"] += " Type 51 Name File"
            mesh.tables["rigid/2"]["attrs"]["text"] = "S6 1400 0.6 0.1 NU 0.22"
            mesh.tables["units/section"] = {"attrs": {"name": "m", "coefficient": 1}}
        changes = spring_changes(self.a, self.b)
        self.assertEqual(changes[0]["translation_fields"], ["EX", "EY", "EZ"])
        self.assertEqual(changes[1]["translation_fields"], [])
        self.b.xyz[self.b.nindex.get(15)*3] += .001
        route = support_chains(self.a, self.b, changes)[0]
        self.assertEqual(route["section_after"]["D_m"], .6)
        self.assertEqual(route["section_after"]["d_m"], .1)
        self.assertEqual(route["offset_xy_before_mm"], 0)
        self.assertAlmostEqual(route["offset_xy_after_mm"], 1.)
        self.b.meta["system"] = 2
        self.assertEqual(spring_changes(self.a, self.b)[0]["translation_fields"], [])

    def test_what_if_never_mutates_or_guesses(self):
        review = Review(self.a)
        p = review.detail("nodes", 15)["xyz"]
        old = describe(self.a, "a")
        for bad in ([math.nan, 0, 0], [1, 2], [True, 2, 3], [0, 1, math.inf], p):
            with self.assertRaises(ValueError):
                preview_node_move(review, 15, p, bad)
        with self.assertRaises(ValueError):
            preview_node_move(review, 15, [0, 0, 0], [0, 0, 1])
        diff = preview_node_move(review, 15, p, [0, 0, 0])
        self.assertFalse(diff["editable"])
        self.assertFalse(diff["model_written"])
        self.assertEqual(diff["checks"]["after"]["coincident"], 1)
        self.assertEqual(review.detail("nodes", 15)["xyz"], p)
        self.assertEqual(describe(self.a, "a"), old)


    def test_private_context_excluded_from_prompts_and_escaped_in_html(self):
        note = 'private-tag-xyz</script><script>external()</script>'
        for mesh in (self.a, self.b):
            mesh.tables["group_elem/1"]["attrs"]["name"] = note
        sources = {"before": describe(self.a, "a"), "after": describe(self.b, "b")}
        summary = measure(self.a, self.b, self.root, sources, note)
        page = (self.root / "report.html").read_text(encoding="utf-8")
        self.assertNotIn(note, page)
        self.assertNotIn("__PRIVATE_DATA__", page)
        embedded = page.split('id="dataset">', 1)[1].split("</script>", 1)[0]
        self.assertEqual(json.loads(embedded)["summary"]["user_context"], note)
        self.assertEqual(json.loads(embedded)["assignments"]["inactive_lists"][0]["caption"], note)
        self.assertEqual(summary["verified_engineering_corrections"], 0)
        self.assertNotIn("private-tag", (self.root / "agent-guidance.txt").read_text(encoding="utf-8"))
        self.assertNotIn("private-tag", system_guidance())
        for row in read_lines(self.root / "cases.jsonl"):
            self.assertEqual(row["label"], "review_required")
            self.assertFalse(row["auto_apply"])
            self.assertIn(row["rule"], HANDBOOK)

    def test_atomic_offline_demo_and_no_overwrite(self):
        path = self.root / "demo.uzel-private"
        with patch("uzel.dataset.read_spr", side_effect=AssertionError("Must not open SCAD")):
            result = build(None, None, path, demo=True)
        self.assertEqual(result["rows"]["support_chains.jsonl"], 12)
        manifest = json.loads((path / "manifest.json").read_bytes())
        self.assertTrue(manifest["synthetic"])
        for name, info in manifest["files"].items():
            self.assertEqual(sha256(path / name), info["sha256"])
        with self.assertRaises(ValueError):
            build(None, None, path, demo=True)
        with self.assertRaises(ValueError):
            build(None, None, self.root / "demo", demo=True)
        failed = self.root / "failure.uzel-private"
        with patch("uzel.dataset.verify_replay", side_effect=ValueError("broken")):
            with self.assertRaisesRegex(ValueError, "broken"):
                build(None, None, failed, demo=True)
        self.assertFalse(failed.exists())

    def test_plain_local_rule_questions_never_leave_the_process(self):
        query = {"text": "объясни правило spring_parameters", "provider": "openai", "share": False}
        with patch("uzel.assistant.send") as send:
            self.assertIn("SPRING", answer(Review(self.b), query))
            send.assert_not_called()
        self.assertFalse(lookup("spring_parameters")["auto_apply"])
        with self.assertRaises(ValueError):
            lookup("../other.json")


@unittest.skipUnless(os.name == "nt" and os.getenv("UZEL_TEST_BEFORE") and os.getenv("UZEL_TEST_LARGE"),
                     "Opt in with two different trusted native SCAD files")
class NativeStudyTests(unittest.TestCase):
    def test_native_dataset(self):
        before, after = Path(os.environ["UZEL_TEST_BEFORE"]), Path(os.environ["UZEL_TEST_LARGE"])
        hashes = sha256(before), sha256(after)
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "study.uzel-private"
            summary = build(before, after, out)
            self.assertEqual(hashes, (sha256(before), sha256(after)))
            self.assertTrue(summary["replay"]["match"])
            self.assertGreater(summary["rows"]["edits.jsonl"], 0)
            for record in read_lines(out / "cases.jsonl"):
                self.assertFalse(record["auto_apply"])
            self.assertTrue(json.loads((out / "manifest.json").read_bytes())["private"])
