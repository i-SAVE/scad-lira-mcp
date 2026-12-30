"""Portable SCAD ABI fixtures plus opt-in native tests against private local files."""
import ctypes as c
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from uzel import scad21
from uzel.assistant import answer
from uzel.checks import Review, report
from uzel.geometry import check_axes
from uzel.mesh import Mesh
from uzel.model import read


def fake_api(frame):
    """Emulate just the SDK functions called by collect, including the output pointers."""
    api = Mock()
    coords = [(0., 0., 0.), (6., 0., 0.), (0., 0., 3.5), (6., 0., 3.5)] if frame else []
    pairs = [(1, 3), (2, 4), (3, 4)] if frame else []
    nodes = [scad21.Node(None, *xyz, 0) for xyz in coords]
    refs = [(c.c_uint * 2)(*pair) for pair in pairs]
    for name in ("ApiCreate", "ApiRelease", "ApiReadProject", "ApiGetLastError",
                 "ApiGetQuantityPhrase", "ApiIsNodeDeleted", "ApiIsElemDeleted", "ApiGetQuantityLoad"):
        getattr(api, name).return_value = 0
    api.ApiGetTypeSchema.return_value = 1
    api.ApiGetTypeSystem.return_value = 5
    api.ApiGetQuantityNode.return_value = len(nodes)
    api.ApiGetElemQuantity.return_value = len(pairs)
    api.ApiGetQuantityRigid.return_value = int(bool(pairs))
    api.ApiGetNode.side_effect = lambda _, i: c.pointer(nodes[i-1])
    api.ApiGetBound.side_effect = lambda _, i: 63 if i <= 2 else 0

    def element(_, i, typ, rigid, count, ids):
        ptr = c.POINTER(c.c_uint)
        c.cast(typ, ptr)[0] = 10
        c.cast(rigid, ptr)[0] = 1 if i < 3 else 0
        c.cast(count, ptr)[0] = 2
        c.cast(ids, c.POINTER(ptr))[0] = c.cast(refs[i-1], ptr)
        return 0

    api.ApiElemGetData.side_effect = element
    return api


def worker(api):
    def run(work, suffix, *, probe=False, original=None):
        path = original or (work / ("model" + suffix))
        result = scad21.collect(api, path.name.encode(), probe=probe)
        if probe:
            return result
        result.save_ipc(work / "data.bin")
    return run


class ReadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def project(self, size=1024):
        path = self.root / "Тест с пробелами.SPR"
        with path.open("wb") as stream:
            stream.write(b"*Schema*")
            stream.truncate(size)
        return path

    def test_frame_is_checked_even_without_loads(self):
        api = fake_api(True)
        with patch.object(scad21, "_run", worker(api)):
            data = read(self.project())
        self.assertEqual(len(data["nodes"]), 4)
        self.assertEqual(len(data["elements"]), 3)
        review = Review(data)
        self.assertIsNone(review.diagnostic)
        self.assertEqual(review.summary()["status"], "checked")
        self.assertEqual(review.summary()["load_cases"], 0)
        self.assertEqual(review.counts, {"no_rigidity": 1})
        self.assertEqual(review.issues[0]["elements"], [3])
        self.assertEqual(review.detail("elements", 3)["length_m"], 6)
        self.assertEqual(review.summary()["restrained"], 2)
        api.ApiRelease.assert_called_once()
        api.ApiWriteProject.assert_not_called()

    def test_large_file_success_code_and_no_records_is_not_a_pass(self):
        # Size alone is not evidence that the file contains geometry.
        api = fake_api(False)
        size = 24 * 1024**2
        path = self.project(size)
        checksum = scad21.sha256(path)
        with patch.object(scad21, "_run", worker(api)):
            data = read(path)
        self.assertEqual(scad21.sha256(path), checksum)
        self.assertEqual(api.ApiReadProject.call_args.args[1], b"model.spr")
        self.assertEqual(data["diagnostic"]["code"], "SCAD_EMPTY_SCHEMA")
        self.assertEqual(data["file_bytes"], size)
        review = Review(data)
        summary = review.packet()["summary"]
        self.assertEqual(summary["status"], "unavailable")
        self.assertIsNone(summary["issue_count"])
        self.assertFalse(summary["coverage"]["complete"])
        self.assertEqual((summary["nodes"], summary["elements"], summary["load_cases"]), (0, 0, 0))
        text = report(review)
        for word in ("SCAD_EMPTY_SCHEMA", "Проверка не выполнена", "ApiReadProject=0",
                     "ApiGetLastError=0", "SCAD++", "выберите другую версию"):
            self.assertIn(word, text)
        self.assertNotIn("Замечаний 0", text)
        self.assertNotIn("Замечаний None", text)
        for operation in (review.objects, review.detail):
            with self.assertRaisesRegex(ValueError, "SCAD_EMPTY_SCHEMA"):
                operation("nodes", 1)
        with patch("uzel.assistant.send") as send:
            for share in (False, True):
                result = answer(review, {"provider": "openai", "share": share, "text": "Проверь схему"})
                self.assertIn("SCAD_EMPTY_SCHEMA", result)
            send.assert_not_called()
        api.ApiRelease.assert_called_once()
        api.ApiWriteProject.assert_not_called()

    def test_diagnostic_copy_only_and_explicit_original(self):
        path = self.project()
        api = fake_api(False)
        with patch.object(scad21, "_run", worker(api)):
            copy_only = scad21.diagnose(path)
            self.assertNotIn("original", copy_only)
            self.assertEqual(api.ApiReadProject.call_count, 1)
            compared = scad21.diagnose(path, probe_original=True)
        self.assertEqual(api.ApiReadProject.call_count, 3)
        self.assertEqual(api.ApiReadProject.call_args.args[1], path.name.encode())
        self.assertTrue(compared["same_read"] and compared["unchanged"])
        self.assertEqual(compared["status"], "unavailable")
        self.assertEqual(compared["diagnostic"]["code"], "SCAD_EMPTY_SCHEMA")
        self.assertNotIn(path.name, json.dumps(compared, ensure_ascii=False))
        self.assertNotIn(str(path.parent), json.dumps(compared, ensure_ascii=False))

    def test_different_counts_by_path_are_distinct_from_empty(self):
        def run(work, suffix, *, probe=False, original=None):
            return worker(fake_api(original is not None))(work, suffix, probe=probe, original=original)
        with patch.object(scad21, "_run", run):
            info = scad21.diagnose(self.project(), probe_original=True)
        self.assertFalse(info["same_read"])
        self.assertEqual(info["diagnostic"]["code"], "SCAD_PATH_MISMATCH")

    def test_unsupported_header_never_reaches_dll(self):
        path = self.project()
        path.write_text("text export", encoding="ascii")
        with patch.object(scad21, "_run") as run:
            with self.assertRaisesRegex(ValueError, "SCAD_UNSUPPORTED_HEADER"):
                read(path)
            run.assert_not_called()

    def test_api_errors_are_not_empty_schemas(self):
        for status, last in ((19, 0), (0, 13)):
            api = fake_api(False)
            api.ApiReadProject.return_value = status
            api.ApiGetLastError.return_value = last
            with self.assertRaisesRegex(ValueError, f"ApiReadProject={status}, ApiGetLastError={last}"):
                scad21.collect(api, b"model.spr")
            api.ApiRelease.assert_called_once()
            api.ApiGetQuantityNode.assert_not_called()

    def test_deleted_records_are_distinct_from_zero_records(self):
        api = fake_api(True)
        api.ApiIsNodeDeleted.return_value = 1
        api.ApiIsElemDeleted.return_value = 1
        review = Review(scad21.collect(api, b"model.spr"))
        self.assertEqual(review.diagnostic["code"], "SCAD_NO_ACTIVE_NODES")
        self.assertIsNone(review.summary()["issue_count"])
        self.assertEqual(review.summary()["raw_nodes"], 4)
        self.assertEqual(review.summary()["raw_elements"], 3)
        self.assertNotIn("SCAD_EMPTY_SCHEMA", report(review))

    def test_bad_ipc_fails_closed(self):
        path = self.root / "data.bin"
        scad21.collect(fake_api(True), b"model.spr").save_ipc(path)
        path.write_bytes(path.read_bytes()[:-5])
        with self.assertRaisesRegex(ValueError, "Прервано"):
            Mesh.load_ipc(path)

    def test_check_cli_empty_returns_two(self):
        project = self.root / "empty.json"
        project.write_text(json.dumps({"units": "m", "source": "SCAD++", "load_cases": 0,
                                       "nodes": [], "elements": []}), encoding="utf-8")
        command = [sys.executable, "-X", "utf8", str(Path(__file__).resolve().parents[1] / "run.py"),
                   "check", "--model", str(project)]
        result = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("SCAD_EMPTY_SCHEMA", result.stdout)
        self.assertNotIn("Замечаний 0", result.stdout)

    def test_sparse_ids_deleted_slots_and_large_contour(self):
        mesh = Mesh("ФОРУМ", raw_nodes=250, raw_elements=500)
        for i in range(1, 204):
            mesh.add_node(i+3, i, 0, 0, 0)
        mesh.add_element(499, 1060, 3, list(range(4, 207)))
        review = Review(mesh)
        self.assertEqual(len(review.detail("elements", 499)["nodes"]), 203)
        self.assertEqual(review.detail("nodes", 206)["connected"], [499])
        self.assertEqual(review.summary()["raw_elements"], 500)
        self.assertEqual(review.summary()["elements"], 1)
        self.assertNotIn(1, review.nodes)

    def test_no_silent_cutoff_after_400_segments(self):
        mesh = Mesh("SCAD++")
        for i in range(401):
            mesh.add_node(i*2+1, 0, i, 0, 0)
            mesh.add_node(i*2+2, 1, i, 0, 0)
            mesh.add_element(i+1, 5, 1, [i*2+1, i*2+2])
        mesh.add_node(803, .5, 399.5, 0, 0)
        mesh.add_node(804, .5, 400.5, 0, 0)
        mesh.add_element(402, 5, 1, [803, 804])
        review = Review(mesh)
        self.assertTrue(review.coverage["complete"])
        self.assertEqual(review.coverage["tested_axes"], 402)
        self.assertEqual(review.counts, {"crossing": 1})
        self.assertEqual(review.issues[0]["elements"], [401, 402])
        limited = check_axes(mesh, list(range(402)), lambda *a, **k: None, budget=1)
        self.assertFalse(limited["complete"])

    def test_disconnected_overlap_and_different_restraints(self):
        mesh = Mesh("SCAD++")
        for i, x in enumerate([0, 3, 1, 4, 0], 1):
            mesh.add_node(i, x, 0, 0, 63 if i == 5 else 0)
        mesh.add_element(5, 5, 1, [1, 2])
        mesh.add_element(9, 5, 1, [3, 4])
        review = Review(mesh)
        self.assertEqual(review.counts["overlap"], 1)
        self.assertEqual(review.counts["interior_node"], 2)
        self.assertEqual(review.counts["different_bounds"], 1)
        page = review.issues.page(offset=1, limit=1, codes=["overlap", "interior_node"])
        self.assertEqual(page["total_count"], 3)
        self.assertEqual(page["items"][0]["code"], "interior_node")
        self.assertEqual(review.issues.for_object("nodes", 5)[0]["code"], "coincident")


@unittest.skipUnless(os.name == "nt", "Windows SCAD Office integration")
class NativeReadTests(unittest.TestCase):
    def examine(self, key):
        if not os.environ.get(key):
            self.skipTest(f"Set {key} to a trusted local project")
        path = Path(os.environ[key])
        before = scad21.sha256(path)
        probe = scad21.diagnose(path, probe_original=True)
        self.assertTrue(probe["same_read"] and probe["unchanged"])
        review = Review(read(path))
        self.assertEqual(before, scad21.sha256(path))
        self.assertEqual(probe["copy"]["active_nodes"], len(review.nodes))
        self.assertEqual(probe["copy"]["active_elements"], len(review.elements))
        self.assertEqual(probe["diagnostic"], review.diagnostic)
        return review

    def test_native_frame(self):
        review = self.examine("UZEL_TEST_FRAME")
        self.assertEqual((len(review.nodes), len(review.elements)), (4, 3))
        self.assertEqual(review.counts, {"no_rigidity": 1})
        self.assertEqual(review.issues[0]["elements"], [3])

    def test_native_empty(self):
        review = self.examine("UZEL_TEST_EMPTY")
        self.assertEqual(review.summary()["status"], "unavailable")
        self.assertEqual(review.diagnostic["code"], "SCAD_EMPTY_SCHEMA")

    def test_native_large(self):
        review = self.examine("UZEL_TEST_LARGE")
        self.assertGreater(max(len(review.nodes), len(review.elements)), 100_000)
        self.assertGreater(review.data["file_bytes"], 16 * 1024**2)
        self.assertIsNone(review.diagnostic)
        self.assertEqual(review.summary()["status"], "checked")
        packet = review.packet()
        self.assertTrue(packet["model"]["partial"])
        self.assertLess(len(json.dumps(packet)), 2 * 1024**2)
        key = review.mesh.eid[-1]
        self.assertEqual(review.detail("elements", key)["id"], key)
        self.assertEqual(review.objects("elements", offset=len(review.elements)-1)["items"][0]["id"], key)
