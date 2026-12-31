"""General-group coverage is a reviewable hypothesis, never a native edit."""
from array import array
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from uzel.group_audit import assess, verify_pair
from uzel.groups import active_list, evidence, fingerprint, proposals, ranges, save_proof
from uzel.research_demo import example
from uzel.scad21 import sha256
from uzel.sidebar import floor_plan


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.before = example(False)
        self.after = example(True)

    def test_exact_membership_and_independent_floor_outline(self):
        m = self.after
        self.assertEqual(proposals(self.before), [])
        card, = proposals(m)
        self.assertEqual(card["retired"], [21, 54, 80])
        self.assertEqual(card["add"], list(range(300, 312)))
        self.assertEqual((card["raw"], card["before"], card["after"]), (96, 93, 105))
        self.assertEqual(ranges([2, 4, 5, 6, 9]), "2, 4–6, 9")
        self.assertEqual([p["center"] for p in card["patches"]], [130, 131, 132])
        self.assertAlmostEqual(sum(p["area_m2"] for p in card["patches"]), card["area_m2"])
        original, expected = active_list(m, card)
        self.assertEqual(set(expected) - set(original), set(card["add"]))
        self.assertEqual(set(expected), set(m.tables["rigid/1"]["ids"]))
        plan, = floor_plan(m, card)
        self.assertEqual(plan[0], plan[-1])
        self.assertEqual({tuple(pt) for pt in plan}, {(0, 0), (12, 0), (12, 8), (0, 8)})
        m.tables["group_elem/1"]["ids"] = expected
        self.assertEqual(proposals(m), [])
        with self.assertRaises(ValueError):
            active_list(m, card)

    def test_no_false_fix_on_ambiguous_neighbourhood(self):
        for case in ("mixed", "duplicate", "not_closed", "extra", "reversed", "out_of_plane",
                     "other_rigidity", "messages", "out_of_range", "no_groups"):
            with self.subTest(case=case):
                m = example(True)
                row = m.tables["group_elem/1"]["ids"]
                i = m.eindex.get(300)
                if case == "mixed":
                    row[0] = 100
                if case == "duplicate":
                    row.append(row[0])
                if case == "not_closed":
                    row.append(300)
                if case == "extra":
                    m.refs[m.offset[m.eindex.get(100)]] = 130
                if case == "reversed":
                    a = m.offset[i]
                    m.refs[a:a+2] = array("I", reversed(m.refs[a:a+2]))
                if case == "out_of_plane":
                    m.xyz[m.nindex.get(130)*3+2] += 0.1
                if case == "other_rigidity":
                    m.rigid[i] = 2
                if case == "messages":
                    m.meta["messages"] = True
                if case == "out_of_range":
                    row[row.index(21)] = m.meta["raw_elements"] + 1
                if case == "no_groups":
                    del m.tables["group_elem/1"]
                self.assertEqual(proposals(m), [])

    def test_group_proof_is_separate_from_load_checks(self):
        events, proofs = assess(self.before, self.after)
        event, = events
        self.assertTrue(all(event["tests"].values()))
        self.assertTrue(event["human_confirmation_required"])
        self.assertEqual(set(proofs), {"1"})
        self.assertEqual(set(proofs["1"]["parents"].values()), {21, 54, 80})
        self.assertEqual(len(event["load_transfers"]), 3)
        self.after.tables["Load/1/Elem/1"]["ids"].remove(300)
        changed = assess(self.before, self.after)[0][0]
        self.assertTrue(any("различия" in s for s in changed["reasons"]))
        self.assertTrue(any(t["absent_children"] for t in changed["load_transfers"]))

    def test_no_cross_project_names_or_invented_history(self):
        for m in (self.before, self.after):
            m.tables["group_elem/1"]["attrs"]["name"] = "Example plate"
        _, proofs = assess(self.before, self.after)
        m = self.after
        with tempfile.TemporaryDirectory() as tmp:
            path = save_proof(m, proofs, Path(tmp))
            m.tables["group_elem/1"]["attrs"]["name"] = "\ufffd"
            card, = evidence(m, proposals(m), Path(tmp))
            self.assertEqual(card["caption"], "Example plate")
            self.assertEqual({p["parent"] for p in card["patches"]}, {21, 54, 80})
            m.tables["group_elem/1"]["attrs"]["name"] = "Different plate"
            self.assertNotIn("evidence", evidence(m, proposals(m), Path(tmp))[0])
            m.tables["group_elem/1"]["attrs"]["name"] = ""
            data = json.loads(path.read_bytes())
            data["groups"]["1"]["identity"]["after"] += 1
            path.write_text(json.dumps(data), encoding="utf-8")
            self.assertNotIn("evidence", evidence(m, proposals(m), Path(tmp))[0])
            save_proof(m, proofs, Path(tmp))
            tag = fingerprint(m)
            m.xyz[0] += 0.0001
            self.assertNotEqual(fingerprint(m), tag)
            self.assertNotIn("evidence", evidence(m, proposals(m), Path(tmp))[0])
            self.assertEqual(evidence(m, [], Path(tmp)), [])

    def test_previous_subset_is_not_proof(self):
        self.before.tables["group_elem/1"]["ids"].remove(1)
        events, proofs = assess(self.before, self.after)
        self.assertEqual(proofs, {})
        self.assertFalse(events[0]["tests"]["previous_group_covers_entire_plane"])
        self.assertEqual(events[0]["verdict"], "insufficient_evidence")

    def test_mismatch_refuses_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            left, right = self.before, self.after
            left.digest, right.digest = "one", "two"
            editor = example(True)
            editor.meta["adapter"] = "SCAD++ JScript v2"
            editor.tables["group_elem/1"]["ids"].reverse()
            proof_dir = Path(tmp) / "proof"
            with patch("uzel.group_audit.read_spr", side_effect=[left, right]), \
                    patch("uzel.group_audit.read", return_value=editor), \
                    patch("uzel.group_audit.sha256", return_value="sample"):
                with self.assertRaisesRegex(ValueError, "отличаются"):
                    verify_pair("early.spr", "revised.spr", "bridge.json", link=True, folder=proof_dir)
            self.assertFalse(proof_dir.exists())


@unittest.skipUnless(os.name == "nt" and all(os.getenv(n) for n in
                     ("UZEL_TEST_BEFORE", "UZEL_TEST_LARGE", "UZEL_TEST_GROUP_SNAPSHOT")),
                     "Requires a trusted pair and a matching editor export with groups")
class NativeGroupTests(unittest.TestCase):
    def test_actual_editor_and_saved_models(self):
        files = [Path(os.environ[n]) for n in
                 ("UZEL_TEST_BEFORE", "UZEL_TEST_LARGE", "UZEL_TEST_GROUP_SNAPSHOT")]
        hashes = list(map(sha256, files))
        with tempfile.TemporaryDirectory() as temp:
            result = verify_pair(*files, link=True, folder=Path(temp))
            self.assertTrue(result["editor_check"]["matches"])
            self.assertTrue(result["editor_check"]["group_lists_identical"])
            self.assertGreater(result["editor_check"]["group_count"], 0)
            self.assertTrue(result["linked"])
            self.assertTrue(any(all(g["tests"].values()) for g in result["groups"]))
            self.assertFalse(result["project_written"])
            self.assertFalse(result["resultant_verified"])
        self.assertEqual(list(map(sha256, files)), hashes)
