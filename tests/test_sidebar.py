"""Verify the panel, explicit approval, privacy and working-copy boundaries over loopback."""
import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from uzel.model import DEMO
from uzel.research_demo import example
from uzel.web import Panel


def bridge_file():
    mesh = example(True)
    rows = mesh.tables["group_elem/1"]["ids"]
    data = {"format": "uzel.scad.v2", "units": "m", "source": "SCAD++",
            "selection": {"nodes": [], "elements": []}, "raw_nodes": len(mesh.nid),
            "raw_elements": mesh.meta["raw_elements"], "load_cases": 1,
            "nodes": list(mesh.nodes), "elements": list(mesh.elements),
            "groups": [{"id": 1, "name": "Private caption", "count": len(rows),
                        "runs": [[1, len(rows)]]}],
            "completed": {"nodes": len(mesh.nid), "elements": len(mesh.eid), "groups": 1,
                          "started_ms": 1500, "nodes_ms": 25, "elements_ms": 10, "groups_ms": 1}}
    return json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode("ascii")


class SidebarTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        self.folder = self.root / "UzelFEM" / "reviews"
        self.path = self.root / "bridge.json"
        self.path.write_bytes(bridge_file())
        self.panel = Panel(self.path, sidebar=True)
        self.thread = threading.Thread(target=self.panel.serve_forever, args=(.01,), daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.state = self.post("state")
        self.base = dict(revision=self.state["revision"], key=1)

    def close(self):
        self.panel.shutdown()
        self.panel.server_close()
        self.thread.join()

    def call(self, path, data=None, headers=None, status=200):
        c = http.client.HTTPConnection(self.panel.host, timeout=5)
        try:
            auth = {"Origin": "http://" + self.panel.host, "X-Uzel": self.panel.token}
            body = json.dumps(data).encode() if data is not None else None
            c.request("POST" if body else "GET", path, body, auth | (headers or {}))
            response = c.getresponse()
            raw = response.read()
            self.assertEqual(response.status, status, raw[:200])
            return response, raw
        finally:
            c.close()

    def post(self, cmd, data=None, status=200, **headers):
        _, raw = self.call("/panel/" + cmd, {} if data is None else data, headers, status)
        return json.loads(raw)

    def approved(self):
        request = self.post("prepare", self.base)
        self.assertEqual((request["before"], request["after"]), (93, 105))
        return dict(self.base, confirmed=True, nonce=request["nonce"])

    def test_static_html_contains_no_project_data_and_only_its_inline_script_is_allowed(self):
        res, html = self.call("/panel")
        self.assertEqual(res.headers["Cache-Control"], "no-store")
        self.assertNotIn(self.panel.token.encode(), html)
        self.assertNotIn(b"Private caption", html)
        self.assertNotIn(b"innerHTML", html)
        self.assertEqual(html.count(b"<script"), 1)
        script = html.split(b"<script>")[1].split(b"</script>")[0].replace(b"\r\n", b"\n")
        tag = base64.b64encode(sha256(script).digest()).decode()
        self.assertIn(f"script-src 'sha256-{tag}'", res.headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", res.headers["Content-Security-Policy"])
        self.call("/panel/state", status=404)
        self.post("state", status=403, Origin="http://example.invalid")
        self.post("prepare", self.base, 403, **{"X-Uzel": ""})
        self.post("apply", self.base, 403, Host="example.invalid")
        self.post("state", [], 400)
        self.assertFalse(self.folder.exists())

    def test_grant_rejects_changed_snapshot_and_keeps_captions_private(self):
        from uzel.review_link import request
        self.post("mcp-start", dict(revision=self.state["revision"], client="local", consent=True))
        before = request("local", "inspect_group", group=1, elements=[])
        self.assertNotIn("Private caption", json.dumps(before))
        self.path.write_bytes(self.path.read_bytes().replace(b"Private", b"Another"))
        with self.assertRaisesRegex(ValueError, "STALE_REVIEW"):
            request("local", "propose_group_edit", group=1, candidate_id=before["candidate"]["candidate_id"])
        with self.assertRaisesRegex(ValueError, "MCP_DISCONNECTED"):
            request("local", "read_model")
        self.assertFalse(self.panel.side.link.submissions)
        self.assertFalse(self.post("state")["mcp"]["active"])
        self.assertFalse(self.folder.exists())

    def test_read_only_packet_and_scoped_neighbourhood(self):
        card, = self.state["cards"]
        self.assertEqual(card["caption"], "Private caption")
        self.assertEqual(card["status"], "pending")
        self.assertEqual(card["added"], "300–311")
        self.assertNotIn("model", self.state)
        self.assertLess(len(json.dumps(self.state)), 18000)
        self.assertEqual(self.state["groups"], 1)
        for i in range(3):
            part = self.post("patch", dict(self.base, index=i))
            self.assertGreater(len(part["outlines"]), 0)
        self.assertTrue(self.post("plan", self.base)["lines"])
        for i in [-1, 3, 10.1, "1", True]:
            self.post("patch", dict(self.base, index=i), 400)
        r = self.post("find", dict(self.base, kind="elements", key=300))
        self.assertEqual(r["detail"]["type"], 42)
        self.assertIn("Предложено включить", r["text"])
        self.assertIn("активных КЭ 93", self.post("find", dict(self.base, kind="groups"))["text"])
        info = self.post("report", self.base)["text"]
        self.assertIn("93 → 105", info)
        self.assertIn("не проверялись", info)
        self.assertFalse(self.folder.exists())

    def test_self_contained_report_escapes_untrusted_names(self):
        malicious = '<img src="https://example.invalid/x" onerror="bad()">'
        self.panel.side.cards[1]["caption"] = malicious
        self.panel.side.cards[1]["evidence"] = ["<script>bad()</script>"]
        html = self.post("group-report", self.base)["html"]
        self.assertIn("default-src 'none'", html)
        self.assertIn("&lt;img", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("300–311", html)
        self.assertIn("предлагаемый состав", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertNotIn(self.panel.token, html)
        self.assertNotIn(str(self.root), html)
        self.assertEqual(html.count("<tr>"), 4)
        self.assertEqual(html.count('class="mark"'), 3)
        self.assertFalse(self.folder.exists())

    @patch("uzel.assistant.send", return_value="ok")
    def test_privacy_and_membership(self, send):
        query = dict(self.base, provider="openai", key="fake", model="example",
                     text="КЭ 19–21 входят в группу № 1? А КЭ 301–305?")
        for flag in (1, "true", False, None):
            text = self.post("chat", dict(query, share=flag))["text"]
            self.assertIn("19–20", text)
            self.assertIn("неактивны", text)
        r = self.post("chat", dict(query, text="Проверь группу № 1 и КЭ 300-311"))
        self.assertIn("отсутствуют", r["text"])
        self.post("chat", dict(query, text="КЭ 1–3000000 группа 1"), 400)
        send.assert_not_called()
        sent = self.post("chat", dict(query, share=True, text="Размер схемы?",
                         history=[{"role": "user", "content": "private text"}],
                         focus={"kind": "nodes", "id": 1}))
        self.assertEqual(sent["text"], "ok")
        payload = json.dumps(send.call_args.args[-1], ensure_ascii=False)
        for private in ("Private caption", "private text", "300–311", "fake", str(self.root)):
            self.assertNotIn(private, payload)

    def test_cancel_restore_timeout_and_context_switch(self):
        self.post("apply", dict(self.base, confirmed=True), 400)
        self.post("apply", dict(self.approved(), confirmed=1), 400)
        self.post("apply", dict(self.approved(), path="unexpected"), 400)
        self.post("apply", dict(self.approved(), add=[100]), 400)
        self.post("prepare", dict(self.base, key=True), 400)
        self.post("prepare", dict(self.base, key=2), 400)
        old = self.approved()
        self.post("discard", old)
        self.post("apply", old, 400)
        old = self.approved()
        self.panel.side.pending[1] = (old["nonce"], 0)
        self.post("apply", old, 400)
        old = self.approved()
        self.assertEqual(self.post("cancel", self.base)["cards"][0]["status"], "dismissed")
        self.post("apply", old, 400)
        self.post("prepare", self.base, 400)
        self.post("restore", self.base)
        self.post("apply", old, 400)
        old = self.approved()
        self.call("/demo", {})
        self.post("apply", old, 400)
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.post("state")["summary"]["issue_count"], 3)

    def test_apply_is_single_use_backed_up_and_verified(self):
        before = self.path.read_bytes()
        first, current = self.approved(), self.approved()
        self.assertFalse(self.folder.exists())
        self.post("apply", first, 400)
        packet = self.post("apply", current)
        self.post("apply", current, 400)
        self.post("prepare", self.base, 400)
        card, = packet["cards"]
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(card["status"], "saved")
        self.assertFalse(card["result"]["native_project_written"])
        target, = self.folder.iterdir()
        log = json.loads((target / "review.local.json").read_bytes())
        self.assertEqual((target / log["backup"]).read_bytes(), before)
        self.assertTrue(log["checks"]["readback_matches"])
        self.assertTrue(log["checks"]["matches_plane"])
        self.assertFalse(log["load_resultant_verified"])
        self.assertFalse(log["load_records_edited"])
        self.assertEqual(log["checks"]["removed_active"], 0)
        self.assertEqual(log["source_sha256"], sha256(before).hexdigest())
        for name, digest in log["files"].items():
            self.assertEqual(sha256((target / name).read_bytes()).hexdigest(), digest)
        members = json.loads((target / "group.local.json").read_bytes())["elements"]
        self.assertEqual(members, example(True).tables["rigid/1"]["ids"])
        self.assertEqual(self.post("list", self.base)["text"], " ".join(map(str, members)))
        packet = self.post("check", self.base)
        self.assertEqual(packet["cards"][0]["status"], "saved")
        self.assertNotEqual(packet["revision"], current["revision"])
        self.assertEqual(self.path.read_bytes(), before)

    def test_stale_input_and_failed_verification_leave_no_partial_copy(self):
        payload = self.approved()
        old = self.path.read_bytes()
        self.path.write_bytes(old.replace(b"Private", b"Another"))
        self.post("apply", payload, 400)
        self.post("prepare", self.base, 400)
        self.assertFalse(self.folder.exists())
        self.path.write_bytes(old)
        payload = self.approved()
        with patch("uzel.review_copy.shutil.copyfile", side_effect=lambda src, dest: dest.write_bytes(b"bad")):
            self.post("apply", payload, 400)
        self.assertEqual(list(self.folder.iterdir()), [])
        from uzel import review_copy
        original_write = review_copy.write_json

        def tamper(path, data):
            if path.name == "group.local.json":
                data = dict(data, elements=data["elements"][1:])
            original_write(path, data)

        with patch("uzel.review_copy.write_json", side_effect=tamper):
            self.post("apply", self.approved(), 400)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(self.path.read_bytes(), old)

    def test_simultaneous_confirmations_publish_only_one_copy(self):
        payload = self.approved()

        def apply(_):
            try:
                self.panel.panel_post("apply", payload)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(apply, [0, 1])), 1)
        self.assertEqual(len(list(self.folder.iterdir())), 1)

    def test_reopen_identical_export_changed_timing_only_and_prevent_tampered_download(self):
        self.post("apply", self.approved())
        saved, = self.folder.iterdir()
        log_before = (saved / "review.local.json").read_bytes()
        updated = bridge_file().replace(b'"started_ms":1500', b'"started_ms":270000')
        self.path.write_bytes(updated)
        packet = self.post("reload", self.base)
        self.assertTrue(packet["cards"][0]["prior"])
        self.assertEqual(packet["cards"][0]["status"], "pending")
        query = dict(revision=packet["revision"], key=1)
        result = self.post("reopen", query)["cards"][0]["result"]
        self.assertTrue(result["reopened"])
        self.assertIn("сохранён и сверен", self.post("group-report", query)["html"])
        self.assertEqual(Path(result["directory"]), saved)
        self.assertEqual((saved / "review.local.json").read_bytes(), log_before)
        self.assertEqual(len(list(self.folder.iterdir())), 1)
        self.assertEqual(self.path.read_bytes(), updated)
        (saved / "elements.local.txt").write_text("1 2 3", encoding="ascii")
        self.post("list", query, 400)
        self.post("group-report", query, 400)
        packet = self.post("reload", query)
        self.post("reopen", dict(query, revision=packet["revision"]), 400)
        self.assertEqual(self.post("state")["cards"][0]["status"], "pending")

    def test_previous_approval_does_not_transfer_to_another_model(self):
        self.post("apply", self.approved())
        changed = bridge_file().replace(b"Private caption", b"Another project")
        self.path.write_bytes(changed)
        packet = self.post("reload", self.base)
        req = dict(key=1, revision=packet["revision"])
        self.post("reopen", req, 400)
        self.post("list", req, 400)
        self.assertEqual(self.post("state")["cards"][0]["status"], "pending")
        self.assertEqual(len(list(self.folder.iterdir())), 1)
        self.assertEqual(self.path.read_bytes(), changed)

    def test_synthetic_and_legacy_entry_points(self):
        with Panel(DEMO, sidebar=True) as app:
            self.assertEqual(app.panel_post("state", {})["mode"], "example")
            self.assertTrue(app.panel_post("state", {})["cards"])
            with patch.object(app, "serve_forever"):
                with patch("builtins.print") as output:
                    app.serve("panel", True)
                    output.assert_called_once_with("http://" + app.host + "/panel#" + app.token, flush=True)
        packet = self.post("frame", self.base)
        self.assertEqual(packet["summary"]["issue_count"], 3)
        self.assertFalse(packet["cards"])
        self.post("reload", self.base, 400)
        packet = self.post("reload", {"revision": packet["revision"]})
        self.assertEqual(packet["mode"], "file")
        self.assertEqual(packet["cards"][0]["caption"], "Private caption")
