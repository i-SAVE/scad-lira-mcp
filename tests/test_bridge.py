"""SCAD JScript v2 streaming, atomic handoff, local timing and read-only comparison."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from uzel.bridge import PREFIX, matching_metrics, read_snapshot, receive, receipt_path
from uzel.checks import Review
from uzel.compare import compare_meshes, compare_reference
from uzel.mesh import Mesh
from uzel.model import MAX_BYTES, live_path, read
from uzel.stream import Cursor

ROOT = Path(__file__).resolve().parents[1]


def fixture():
    return {
        "format": "uzel.scad.v2", "units": "m", "source": "SCAD++",
        "selection": {"nodes": [1, 2, 1], "elements": [2]},
        "raw_nodes": 3, "raw_elements": 2, "load_cases": 4,
        "nodes": [{"id": 1, "xyz": [1, 0, 2.5], "bound": 63},
                  {"id": 3, "xyz": [3, 0, 2.5], "bound": 0}],
        "elements": [{"id": 2, "type": 10, "rigidity": 7, "nodes": [1, 3]}],
        "completed": {"nodes": 2, "elements": 1, "started_ms": 1000, "nodes_ms": 55, "elements_ms": 90},
    }


def encode(data):
    return json.dumps(data, separators=(",", ":"), ensure_ascii=True).encode("ascii")


class BridgeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        change = patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)})
        change.start()
        self.addCleanup(change.stop)
        self.normal, self.test = live_path(), live_path(test=True)
        self.test.parent.mkdir(parents=True)
        self.marker = self.normal.parent / "bridge-test.once"
        self.marker.write_text("uzel.scad.v2\n", encoding="ascii")
        self.tmp = self.test.with_suffix(".tmp")

    def test_isolated_handoff_and_measurements(self):
        self.normal.write_bytes(b"existing")
        data = encode(fixture())
        self.assertTrue(data.startswith(PREFIX))
        self.tmp.write_bytes(data)
        with patch("uzel.bridge.time.time_ns", return_value=1400 * 1_000_000):
            path, review, metrics = receive(self.tmp, closed_ms=1200, entered_ms=1250)
        self.assertEqual(self.test, path)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.tmp.exists())
        self.assertEqual(self.normal.read_bytes(), b"existing")
        self.assertEqual(self.test.read_bytes(), data)
        self.assertEqual(metrics["export_ms"], 200)
        self.assertEqual(metrics["launch_ms"], 50)
        self.assertEqual(metrics["through_check_ms"], 400)
        self.assertEqual(metrics["selected"], {"nodes": 1, "elements": 1})
        self.assertEqual(review.detail("nodes", 3)["connected"], [2])
        self.assertEqual(Review(read(path)).detail("elements", 2)["length_m"], 2.)
        self.assertEqual(read(path).meta["selection"], {"nodes": [1], "elements": [2]})
        self.assertEqual(json.loads(receipt_path(path).read_bytes()), metrics)
        self.assertNotIn("xyz", receipt_path(path).read_text(encoding="utf-8"))
        timing = matching_metrics(path, review)
        self.assertEqual(timing["through_check_ms"], 400)
        self.assertNotIn("coverage", timing)
        receipt_path(path).write_text(json.dumps(dict(metrics, started_ms=2300)), encoding="utf-8")
        self.assertIsNone(matching_metrics(path, review))

    def test_locked_previous_snapshot_and_broken_header(self):
        self.tmp.write_bytes(encode(fixture()))
        real_replace = os.replace
        tries = []

        def sometimes_busy(source, destination):
            tries.append(destination)
            if len(tries) == 1:
                raise PermissionError("Temporary lock")
            return real_replace(source, destination)

        with patch("uzel.bridge.os.replace", side_effect=sometimes_busy):
            receive(self.tmp, closed_ms=1200)
        self.assertEqual(tries[:2], [self.test, self.test])
        before = self.test.read_bytes()
        self.tmp.write_bytes(before.replace(b"uzel.scad.v2", b"uzel.scad.v9"))
        with self.assertRaisesRegex(ValueError, "заголовок"):
            receive(self.tmp, closed_ms=1200)
        self.assertEqual(self.test.read_bytes(), before)

    def test_bad_transfer_preserves_last_good_generation(self):
        self.test.write_bytes(encode(fixture()))
        original = self.test.read_bytes()
        errors = [original[:-5], original+b"false", original.replace(b'"nodes":2,', b'"nodes":3,'),
                  original.replace(b'"elements":1,', b'"elements":2,'),
                  original.replace(b'"id":3', b'"id":1'), original.replace(b'"raw_nodes":3', b'"raw_nodes":2'),
                  original.replace(b'"units":"m"', b'"units":"mm"'),
                  original.replace(b'[1,0,2.5]', b'[1,0,NaN]'),
                  original.replace(b'"bound":63', b'"bound":null'),
                  original.replace(b'"load_cases":4', b'"load_cases":-1')]
        for bad in errors:
            with self.subTest(payload=bad[:80]):
                self.assertNotEqual(bad, original)
                self.tmp.write_bytes(bad)
                with self.assertRaises(ValueError):
                    receive(self.tmp)
                self.assertEqual(self.test.read_bytes(), original)
                self.assertTrue(self.marker.exists())
                self.assertFalse(self.tmp.exists())

    def test_only_owned_temp_paths(self):
        for other in (self.root / "other.tmp", self.normal.with_suffix(".spr"), self.test):
            other.write_bytes(b"keep")
            with self.assertRaises(ValueError):
                receive(other)
            self.assertEqual(other.read_bytes(), b"keep")

    def test_selection_and_payload_across_small_chunks(self):
        class Chunks(io.StringIO):
            def read(self, size=-1):
                return super().read(min(5, size))

        result = {}
        for key, value in Cursor(Chunks(encode(fixture()).decode())).snapshot():
            result[key] = list(value) if key in ("nodes", "elements") else value
        self.assertEqual(result, fixture())

    def test_defect_at_end_of_large_snapshot(self):
        # A strip of triangles with exactly one defect beyond both legacy limits.
        n = 160_000
        data = fixture()
        data.update(raw_nodes=n + 2, raw_elements=n, nodes=[], elements=[])
        data["completed"].update(nodes=n + 2, elements=n)
        head, footer = encode(data).split(b'"nodes":[],"elements":[]')
        with self.tmp.open("wb") as stream:
            stream.write(head + b'"nodes":[')
            for i in range(1, n + 3):
                if i > 1:
                    stream.write(b",")
                stream.write(b'{"id":%d,"xyz":[%d,%d,0],"bound":0}' % (i, (i - 1) // 2, i % 2))
            stream.write(b'],"elements":[')
            for i in range(1, n + 1):
                if i > 1:
                    stream.write(b",")
                a, b = (i, i + 1) if i % 2 else (i + 1, i)
                stream.write(b'{"id":%d,"type":42,"rigidity":%d,"nodes":[%d,%d,%d]}' %
                             (i, int(i != n), a, b, i + 2))
            stream.write(b"]" + footer)
        self.assertGreater(self.tmp.stat().st_size, MAX_BYTES)
        _, review, metrics = receive(self.tmp, closed_ms=1200)
        self.assertEqual((metrics["nodes"], metrics["elements"]), (n + 2, n))
        self.assertEqual(review.summary()["counts"], {"no_rigidity": 1})
        self.assertEqual(review.issues.page(0, 1)["items"][0]["elements"], [n])

    def test_legacy_snapshot_still_works(self):
        old = fixture()
        del old["format"], old["completed"]
        temp = self.normal.with_suffix(".tmp")
        temp.write_bytes(encode(old))
        path, review, metrics = receive(temp)
        self.assertIsNone(metrics["export_ms"])
        self.assertEqual(path, self.normal)
        self.assertEqual(review.summary()["nodes"], 2)

    def test_mesh_comparison_includes_incidence_and_bounds(self):
        self.tmp.write_bytes(encode(fixture()))
        editor = read_snapshot(self.tmp)
        saved = read_snapshot(self.tmp)
        self.assertTrue(compare_meshes(editor, saved)["matches"])
        saved.xyz[0] += 1e-10
        self.assertTrue(compare_meshes(editor, saved)["matches"])
        saved.xyz[0] += 1e-5
        saved.refs.reverse()
        saved.bound[1] = 4
        saved.meta["load_cases"] = 3
        saved.rigid[0] = 2
        diff = compare_meshes(editor, saved)
        self.assertFalse(diff["matches"])
        self.assertEqual({k for k, v in diff["checks"].items() if not v},
                         {"coordinates", "refs", "bounds", "load_cases", "rigid"})
        with self.assertRaises(ValueError):
            compare_meshes(editor, Mesh("SCAD++").finish())
        with self.assertRaises(ValueError):
            compare_reference(editor, self.tmp)

    @unittest.skipUnless(os.name == "nt", "Windows Script Host")
    def test_jscript_launches_real_isolated_python(self):
        # The installed paths are absolute and independent of the current directory.
        python = Path(sys.executable).with_name("pythonw.exe")
        if not python.is_file():
            python = Path(sys.executable)
        (self.normal.parent / "launcher.txt").write_text(f"{python}\n{ROOT / 'run.py'}\n", encoding="utf-16")
        for name, body in {"counts": "3 2 4\n", "nodes": "1 0 2.5 63\n-\n3 0 2.5 0\n",
                           "elements": "-\n10 7 1 3\n"}.items():
            (self.root / (name + ".txt")).write_text(body, encoding="ascii")
        env = dict(os.environ, UZEL_BRIDGE_HEADLESS="1")
        cmd = ["cscript.exe", "//nologo", str(ROOT / "tests/bridge_host.js"), str(self.root),
               str(ROOT / "scad/Plugin.js")]
        # Python is asynchronous and can outlive marker removal. On Windows its
        # inherited working directory must not hold the disposable fixture open.
        subprocess.run(cmd, check=True, timeout=30, cwd=self.root.parent, env=env, capture_output=True)
        deadline = time.monotonic() + 20
        while self.marker.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        metrics = json.loads(receipt_path(self.test).read_bytes())
        self.assertEqual(metrics["status"], "checked")
        self.assertEqual((metrics["nodes"], metrics["elements"], metrics["load_cases"]), (2, 1, 4))
        self.assertEqual(metrics["selected"], {"nodes": 1, "elements": 1})
        self.assertGreaterEqual(metrics["through_check_ms"], metrics["export_ms"])
        self.assertFalse(self.normal.exists())
        self.assertEqual(metrics["groups"], 1)
        snapshot = read(self.test)
        expected = encode([[f"L{i}", 0, 1, [1, -.5]] for i in range(1, 5)])
        self.assertEqual(snapshot.meta["editor_loading_sha256"], hashlib.sha256(expected).hexdigest())
        self.assertNotIn("editor_loading_sha256", Review(snapshot).summary())
        group = snapshot.tables["group_elem/1"]
        self.assertEqual(group["attrs"]["name"], 'КЭ "1"')
        self.assertEqual(group["ids"], [1, 2])
        self.assertEqual(Review(read(self.test)).detail("elements", 2)["length_m"], 2)

    def test_group_table_is_validated_and_not_in_ordinary_context(self):
        data = fixture()
        completed = data.pop("completed")
        data["groups"] = [{"id": 1, "name": "private label", "count": 3, "runs": [[1, 2], [1, 1]]}]
        data["completed"] = dict(completed, groups=1, groups_ms=2)
        self.tmp.write_bytes(encode(data))
        mesh = read_snapshot(self.tmp)
        self.assertEqual(mesh.tables["group_elem/1"]["ids"], [1, 2, 1])
        self.assertNotIn("private label", json.dumps(Review(mesh).summary()))
        for change in ({"count": 2}, {"id": 2}, {"name": False}, {"runs": [[2, 1]]},
                       {"runs": [[1, 1000000000]]}, {"count": False}):
            group = dict(data["groups"][0], **change)
            self.tmp.write_bytes(encode(dict(data, groups=[group])))
            with self.assertRaises(ValueError):
                read_snapshot(self.tmp)
        self.tmp.write_bytes(encode(dict(data, groups=[])))
        with self.assertRaises(ValueError):
            read_snapshot(self.tmp)


@unittest.skipUnless(os.name == "nt" and os.getenv("UZEL_TEST_SNAPSHOT") and os.getenv("UZEL_TEST_LARGE"),
                     "Set UZEL_TEST_SNAPSHOT and UZEL_TEST_LARGE to a matching SCAD export and SPR")
class NativeBridgeTests(unittest.TestCase):
    def test_live_snapshot_matches_saved_mesh(self):
        from uzel.scad21 import sha256

        snapshot, spr = Path(os.environ["UZEL_TEST_SNAPSHOT"]), Path(os.environ["UZEL_TEST_LARGE"])
        hashes = sha256(snapshot), sha256(spr)
        review = Review(read(snapshot))
        verified = compare_reference(review.mesh, spr)
        self.assertTrue(verified["matches"], verified["checks"])
        self.assertGreater(len(review.elements), 100_000)
        self.assertEqual(review.summary()["status"], "checked")
        self.assertEqual(hashes, (sha256(snapshot), sha256(spr)))
        self.assertIsNotNone(matching_metrics(snapshot, review))
