"""Native group-edit regression tests. No ordinary test starts a CAD process."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from uzel.bridge import read_snapshot
from uzel.checks import Review
from uzel.groups import fingerprint, proposals
from uzel.native_check import _measure, _pressure, load_balance, validate_card, verify_change
from uzel.native_edit import NativeEdit, _check_load_rows
from uzel.research_demo import example
from uzel.scad21 import VERSION, read_spr, sha256 as file_digest
from uzel.web import Panel

ROOT = Path(__file__).resolve().parents[1]


def project():
    mesh = example(True)
    mesh.meta.update(api_version=VERSION, executable_version=VERSION,
                     schema=1, read_code=0, last_error=0, messages=0, rigidities=4)
    mesh.tables["counts/1"]["attrs"]["GroupElem"] = 1
    card, = proposals(mesh)
    mesh.tables["rigid/1"]["ids"] = sorted(mesh.tables["rigid/1"]["ids"] + card["retired"])
    return mesh, card


def updated(mesh, card):
    after = deepcopy(mesh)
    after.tables["group_elem/1"]["ids"].extend(card["add"])
    return after


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.before, self.card = project()
        self.after = updated(self.before, self.card)

    def test_only_exact_additions_and_no_removed_members(self):
        result = verify_change(self.before, self.after, self.card)
        self.assertEqual((result["active_before"], result["active_after"]), (93, 105))
        self.assertEqual((result["raw_before"], result["raw_after"]), (96, 108))
        self.assertEqual(result["inactive_preserved"], [21, 54, 80])
        self.assertEqual(result["added"], list(range(300, 312)))
        self.assertFalse(result["removed"])
        self.assertFalse(result["remaining_proposals"])
        self.assertFalse(result["solver_run"])
        self.assertTrue(result["review"]["coverage"]["complete"])
        self.assertEqual(result["balance"]["cases"][0]["xyz"], [0, 0, -96])

    def test_missing_extra_or_corrupt_assignments_are_rejected(self):
        self.before.tables["group_elem/2"] = deepcopy(self.before.tables["group_elem/1"])
        self.before.tables["counts/1"]["attrs"]["GroupElem"] += 1
        for change in (
                lambda m: m.tables["group_elem/1"]["ids"].remove(21),
                lambda m: m.tables["group_elem/1"]["ids"].pop(),
                lambda m: m.tables["group_elem/1"]["ids"].append(100),
                lambda m: m.tables["group_elem/1"]["ids"].append(1),
                lambda m: m.tables["group_elem/1"]["attrs"].update(name="other"),
                lambda m: m.tables["group_elem/2"]["ids"].pop(),
                lambda m: m.tables["concrete/1"]["attrs"].clear(),
                lambda m: m.tables["Load/1/Elem/1"]["attrs"].update(values=[1.]),
                lambda m: m.tables["Load/1/Elem/1"]["ids"].reverse(),
                lambda m: m.tables.pop("Load/1/Elem/1"),
                lambda m: m.meta.update(raw_nodes=0),
                lambda m: m.meta.update(last_error=1),
                lambda m: m.xyz.__setitem__(1, .2),
                lambda m: m.refs.__setitem__(1, 50),
                lambda m: m.bound.__setitem__(2, 1),
                lambda m: m.rigid.__setitem__(2, 2)):
            with self.subTest(line=change.__code__.co_firstlineno):
                after = updated(self.before, self.card)
                change(after)
                with self.assertRaises(ValueError):
                    verify_change(self.before, after, self.card)

    def test_rederive_card_and_native_array_before_opening_editor(self):
        for changed in (dict(self.card, add=[100]), dict(self.card, after=2),
                        dict(self.card, rigidity=2), dict(self.card, key=2)):
            with self.assertRaises(ValueError):
                validate_card(self.before, changed)
        self.before.tables["rigid/1"]["ids"].remove(21)
        with self.assertRaisesRegex(ValueError, "жёсткости"):
            validate_card(self.before, self.card)
        self.before.tables["counts/1"]["attrs"]["LoadGroup"] = 1
        with self.assertRaisesRegex(ValueError, "вне области"):
            load_balance(self.before)

    def test_supported_force_vectors_units_and_signed_zero(self):
        abc = [(0., 0., 0.), (3., 0., 0.), (0., 2., 0.)]
        self.assertEqual(_measure(abc), 3.)
        self.assertEqual(_pressure(abc, [-1., -2., -3.]), -6.)
        self.assertAlmostEqual(_pressure(abc+[(3., 2., 0.)], [1., 2., 3., 4.]), 15.)
        t = self.before.tables
        t["rigid/1"]["attrs"]["text"] = "GE 1 0.3 0.5 RO 4"
        t["rigid/2"]["attrs"]["text"] = "S0 1 2 3 RO 4"
        t["Load/1/Elem/1"]["attrs"].update(kind=96, values=[1.])
        t["Load/1/Elem/1"]["ids"].extend([21, 100])
        t["Load/1/Elem/2"] = dict(domain="element", ids=[1],
                                   attrs=dict(kind=19, direction=1, values=[1., 2., -2.]))
        t["Load/1/Node/1"] = dict(domain="node", ids=[1, 2],
                                   attrs=dict(kind=0, direction=2, values=[-1.]))
        row = load_balance(self.before)["cases"][0]
        self.assertEqual(row["xyz"], [-2., -2., 240.])
        self.assertEqual((row["positive"], row["negative"], row["inactive"]), (1, 2, 1))
        t["Load/1/Node/1"]["attrs"].update(values=[0.])
        after = updated(self.before, self.card)
        after.tables["Load/1/Node/1"]["attrs"].update(values=[-0.])
        with self.assertRaisesRegex(ValueError, "равнодействующие"):
            verify_change(self.before, after, self.card)

    def test_unsupported_records_fail_closed(self):
        for kind, direction, values in ((99, 1, [1.]), (16, 5, [1.]), (16, 3, [float("nan")]),
                                        (19, 3, [1., 7., 1.]), (17, 1, [1., 2., 3.]), (96, 3, [1.])):
            with self.subTest(kind=kind, direction=direction), self.assertRaises(ValueError):
                self.before.tables["Load/1/Elem/1"]["attrs"].update(kind=kind, direction=direction, values=values)
                load_balance(self.before)

    def test_compare_each_editor_case_and_mass_table(self):
        base = load_balance(self.before)
        _check_load_rows([["case", 0, 1, []]], base)
        for rows in ([], [["case", 1, 0, []]], [["case", 0, True, []]], [["case", 0, 1, [1]]],
                     [["case", 0, 1, [float("nan")]]], [["case", 0, 0, []], ["more", 0, 1, []]]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                _check_load_rows(rows, base)

    @unittest.skipUnless(os.name == "nt", "Windows Script Host")
    def test_native_jscript_member_array_and_editor_guard(self):
        proc = subprocess.run(["cscript.exe", "//nologo", str(ROOT / "tests/editor_host.js"),
                               str(ROOT / "scad/Plugin.js")], capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, 0, (proc.stdout + proc.stderr)[:500])
        self.assertIn(b"Verified", proc.stdout)


class NativeSessionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}))
        self.path = self.root / "source.spr"
        self.data = b"synthetic immutable input"
        self.path.write_bytes(self.data)
        self.mesh, self.card = project()
        self.mesh.digest = sha256(self.data).hexdigest()
        self.after = updated(self.mesh, self.card)
        self.launch = self.enterContext(patch("uzel.native_edit.subprocess.Popen"))
        self.launch.return_value.poll.return_value = None
        self.launch.return_value.pid = 990
        self.enterContext(patch("uzel.native_edit._environment_ok", return_value=self.root / "SCADX.exe"))
        self.enterContext(patch("uzel.native_edit._local_file", return_value=True))
        self.enterContext(patch("uzel.sidebar.Sidebar.supports_editor", return_value=True))
        self.identity = self.enterContext(patch("uzel.native_edit._project_path"))
        self.live = self.enterContext(patch("uzel.native_edit.read_snapshot", return_value=self.mesh))
        self.panel = self.enterContext(Panel(self.path, sidebar=True, review=Review(self.mesh)))
        server = threading.Thread(target=self.panel.serve_forever, args=(.01,), daemon=True)
        server.start()
        self.addCleanup(self.panel.shutdown)
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.addCleanup(self.stop)
        self.revision = self.post("state", {})["revision"]
        self.body = {"revision": self.revision, "key": 1}

    def stop(self):
        job = getattr(self.panel.side, "job", None)
        if job:
            job.abort("test done")

    def request(self, path, body, headers, status):
        c = http.client.HTTPConnection(self.panel.host, timeout=8)
        try:
            c.request("POST", path, body, headers)
            r = c.getresponse()
            result = r.read()
            self.assertEqual(r.status, status, result[:135])
            return result
        finally:
            c.close()

    def post(self, cmd, payload, status=200):
        headers = {"Origin": "http://" + self.panel.host, "X-Uzel": self.panel.token}
        return json.loads(self.request("/panel/" + cmd, json.dumps(payload).encode(), headers, status))

    def editor(self, op, status=200, **extra):
        headers = {"X-Uzel-Editor": self.job.secret, **extra}
        return self.request("/editor/" + op, None, headers, status)

    def stage(self):
        state = self.post("stage-spr", dict(self.body, scope="spr-copy"))
        self.assertEqual(state["edit"]["phase"], "opening")
        self.job = job = self.panel.side.job
        self.identity.return_value = job.copy
        self.assertEqual(job.backup.read_bytes(), self.data)
        self.assertEqual(job.copy.read_bytes(), self.data)
        self.assertNotEqual(job.copy, self.path)
        self.assertEqual(self.launch.call_args.args[0][1], str(job.copy))
        env = self.launch.call_args.kwargs["env"]
        self.assertEqual(env["UZEL_EDIT_SECRET"], job.secret)
        self.assertNotIn(job.secret, json.dumps(state))
        self.assertNotIn(job.proof, json.dumps(state))
        (job.folder / "editor.local.json").write_text("{}", encoding="ascii")
        (job.folder / "masses.local.json").write_bytes(b'[["L",0,1,[]]]')
        (job.folder / "armed").rename(job.folder / "claimed")
        return job

    def ready(self):
        self.future = self.pool.submit(self.editor, "claim")
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            state = self.post("state", {})["edit"]
            if state["phase"] == "ready":
                self.confirm = dict(self.body, nonce=state["nonce"], confirmed=True)
                return
            time.sleep(.01)
        self.fail(self.job.state())

    def accept(self):
        self.ready()
        self.post("approve-spr", self.confirm)
        response = self.future.result(timeout=3).decode("ascii").split("|")
        self.assertEqual(response[:3], [self.job.proof, "1", "1"])
        self.assertEqual(list(map(int, response[3].split(","))), list(range(1, 97)))
        self.assertEqual(list(map(int, response[4].split(","))), self.card["add"])
        self.post("approve-spr", self.confirm, 400)
        self.editor("claim", 409)
        self.post("stop-spr", self.body, 400)

    def saved(self):
        job = self.stage()
        self.accept()
        with patch.object(NativeEdit, "_watch"):
            self.assertEqual(self.editor("applied"), b"")
        self.assertEqual(job.phase, "save")
        self.assertFalse(job.result.exists())
        job.copy.write_bytes(b"synthetic output")
        self.after.digest = file_digest(job.copy)
        return job

    def test_mcp_can_follow_but_cannot_approve_native_copy(self):
        from uzel.review_link import request

        self.post("mcp-start", dict(revision=self.revision, consent=True, client="local"))
        candidate = request("local", "inspect_group", group=1, elements=[])["candidate"]
        row = request("local", "propose_group_edit", group=1, candidate_id=candidate["candidate_id"])
        self.assertFalse(self.launch.called)

        def status(phase):
            state = request("local", "get_proposal_status", proposal_id=row["proposal_id"])
            self.assertEqual(state["status"], phase)
            self.assertFalse(state["original_written"])
            self.assertFalse(set(state) & {"nonce", "token", "file", "secret", "path", "sha256", "revision"})
            return state

        status("awaiting_engineer")
        job = self.stage()
        self.ready()
        ready = status("ready")
        self.assertNotIn(self.confirm["nonce"], json.dumps(ready))
        self.assertFalse(self.future.done())
        self.post("approve-spr", self.confirm)
        self.assertTrue(self.future.result(timeout=3))
        with patch.object(NativeEdit, "_watch"):
            self.editor("applied")
        status("save")
        job.copy.write_bytes(b"synthetic new group")
        self.after.digest = file_digest(job.copy)
        with patch("uzel.native_edit.read_spr", return_value=self.after):
            job.verify()
        verified = status("verified")
        self.assertTrue(verified["verified_copy"])
        self.assertEqual((verified["active_after"], verified["added"], verified["removed"]), (105, 12, 0))
        job.result.write_bytes(b"unexpected change")
        with self.assertRaisesRegex(ValueError, "REVIEW_FAILED"):
            status("verified")
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_end_to_end_and_read_only_report(self):
        job = self.saved()
        with patch("uzel.native_edit.read_spr", return_value=self.after) as read:
            job.verify()
        read.assert_called_once_with(job.folder / "readback.spr", inventory=True)
        self.assertEqual(self.path.read_bytes(), job.backup.read_bytes())
        self.assertEqual(job.verified_file().read_bytes(), b"synthetic output")
        log = (job.folder / "review.local.json").read_text(encoding="utf-8")
        self.assertNotIn(job.secret, log)
        self.assertTrue(json.loads(log)["native_project_verified"])
        self.assertNotIn("Ожидает решения", self.post("report", self.body)["text"])
        html = self.post("group-report", self.body)["html"]
        self.assertIn("Проверка сохранённой копии", html)
        self.assertIn(job.log["verified_sha256"], html)
        self.assertNotIn(str(self.root), html)
        self.assertEqual(html, (job.result.parent / "verification.local.html").read_text(encoding="utf-8"))
        self.post("stage-spr", dict(self.body, scope="spr-copy"), 400)
        with patch("uzel.web.load_review", return_value=Review(self.after)) as load:
            new = self.post("view-spr", self.body)
            self.assertFalse(new["cards"])
            self.post("reload", dict(revision=new["revision"]))
            load.assert_called_with(job.result, example=False)
        self.assertEqual(self.panel.path, job.result)
        job.result.write_bytes(b"unexpected change")
        with self.assertRaises(ValueError):
            job.verified_file()

    def test_no_browser_or_injected_command_can_claim(self):
        self.post("stage-spr", dict(self.body, scope="spr-copy", path="any"), 400)
        self.post("stage-spr", dict(self.body, scope="spr-copy", add=[11]), 400)
        self.assertFalse(self.launch.called)
        self.stage()
        self.editor("claim", 403, Origin="http://" + self.panel.host)
        self.editor("claim", 403, **{"X-Uzel": self.panel.token})
        self.editor("claim", 403, **{"X-Uzel-Editor": self.panel.token})
        self.editor("claim", 403, Host="example.invalid")
        self.editor("unknown", 404)
        self.post("reload", self.body, 400)
        self.post("prepare", self.body, 400)
        self.post("view-spr", self.body, 400)
        self.ready()
        for bad in (dict(self.confirm, nonce="stale"), dict(self.confirm, confirmed=1),
                    dict(self.confirm, add=[400]), dict(self.confirm, revision="stale"),
                    dict(self.confirm, key=True)):
            self.post("approve-spr", bad, 400)
        self.assertEqual(self.post("stop-spr", self.body)["edit"]["phase"], "cancelled")
        self.assertEqual(self.future.result(timeout=3), b"STOP")
        self.post("approve-spr", self.confirm, 400)
        self.assertEqual(self.job.copy.read_bytes(), self.data)
        self.assertFalse(self.job.result.exists())

    def test_reject_stale_backup_original_working_copy_and_window(self):
        for target in ("backup", "source", "copy", "window"):
            with self.subTest(target=target):
                job = self.stage()
                self.ready()
                if target == "window":
                    self.identity.return_value = self.path
                else:
                    path = self.path if target == "source" else getattr(job, target)
                    path.write_bytes(b"changed")
                self.post("approve-spr", self.confirm, 400)
                self.assertEqual(job.phase, "failed")
                self.assertEqual(self.future.result(timeout=3), b"STOP")
                self.assertFalse(job.result.exists())
                if target == "source":
                    self.path.write_bytes(self.data)

    def test_wrong_live_model_or_timeout(self):
        job = self.stage()
        self.live.return_value = self.after
        self.assertEqual(self.editor("claim"), b"STOP")
        self.assertEqual(job.phase, "failed")
        self.live.return_value = self.mesh
        job = self.stage()
        self.ready()
        job.deadline = 0
        self.post("approve-spr", self.confirm, 400)
        self.assertEqual(self.future.result(timeout=3), b"STOP")
        self.assertFalse(job.result.exists())

    def test_mismatched_editor_loads_prevent_approval(self):
        job = self.stage()
        (job.folder / "masses.local.json").write_bytes(b'[["L",1,0,[]]]')
        self.assertEqual(self.editor("claim"), b"STOP")
        self.assertEqual(job.phase, "failed")
        self.assertNotIn("ready", {event["phase"] for event in job.log["events"]})
        self.assertEqual(job.copy.read_bytes(), self.data)

    def test_missing_editor_acknowledgement_and_corrupt_load_rows(self):
        job = self.stage()
        self.accept()
        (job.folder / "masses.local.json").write_bytes(b'[["L",1,0,[]]]')
        self.editor("applied", 409)
        self.assertEqual(job.phase, "failed")
        self.assertFalse(job.result.exists())

    def test_failed_checks_are_never_published(self):
        job = self.saved()
        self.after.tables["Load/1/Elem/1"]["attrs"]["values"] = [5.]
        with patch("uzel.native_edit.read_spr", return_value=self.after), patch("uzel.native_edit.time.sleep"):
            job._watch()
        self.assertEqual(job.phase, "failed")
        self.assertFalse(job.result.exists())
        self.assertFalse(job.log["native_project_verified"])
        self.assertEqual(job.backup.read_bytes(), self.path.read_bytes())


@unittest.skipUnless(os.name == "nt" and os.getenv("UZEL_TEST_LARGE") and os.getenv("UZEL_TEST_VERIFIED"),
                     "Set UZEL_TEST_LARGE and UZEL_TEST_VERIFIED to an approved local SPR pair")
class LocalProjectTests(unittest.TestCase):
    def test_persisted_native_edit(self):
        # Only read previously saved files. A test must never confirm an actual edit.
        src = Path(os.environ["UZEL_TEST_LARGE"])
        out = Path(os.environ["UZEL_TEST_VERIFIED"])
        before, after = (read_spr(path, inventory=True) for path in (src, out))
        self.assertNotEqual(before.digest, after.digest)
        changed = [item for item in proposals(before) if
                   before.tables[f"group_elem/{item['key']}"] != after.tables[f"group_elem/{item['key']}"]]
        self.assertEqual(len(changed), 1)
        checks = verify_change(before, after, changed[0])
        self.assertTrue(checks["readback_matches"])
        self.assertTrue(checks["load_resultant_verified"])
        self.assertEqual(file_digest(src), before.digest)
        self.assertEqual(file_digest(out), after.digest)
        if os.getenv("UZEL_TEST_REOPEN"):
            live = read_snapshot(Path(os.environ["UZEL_TEST_REOPEN"]))
            self.assertEqual(fingerprint(after), fingerprint(live))
            receipt = json.loads((out.parent.parent / "review.local.json").read_bytes())
            self.assertEqual(receipt["verified_sha256"], after.digest)
            self.assertEqual(receipt["source_sha256"], before.digest)
            self.assertEqual(receipt["backup_sha256"], file_digest(out.parent.parent / "source.spr.bak"))
            self.assertEqual(live.meta["editor_loading_sha256"], receipt["editor_loading_sha256"])
