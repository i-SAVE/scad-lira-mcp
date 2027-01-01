"""Protocol and permission tests. The default fixture never starts SCAD or a cloud client."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from unittest.mock import patch

import mcp

from uzel.client_profiles import generate_link
from uzel.model import DEMO
from uzel.review_link import CLIENTS, HEARTBEAT, NO_LINK, ROUTE, request
from uzel.scad21 import sha256
from uzel.web import Panel

ROOT = DEMO.parents[1]


def launch(test, source=DEMO):
    panel = test.enterContext(Panel(source, sidebar=True))
    thread = threading.Thread(target=panel.serve_forever, args=(.01,), daemon=True)
    thread.start()
    test.addCleanup(thread.join)
    test.addCleanup(panel.shutdown)
    rev = panel.panel_post("state", {})["revision"]
    return panel, dict(revision=rev)


def isolate(test):
    tmp = Path(test.enterContext(tempfile.TemporaryDirectory())).resolve()
    test.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(tmp)}))
    return tmp


def client(root):
    return mcp.Client(mcp.StdioServerParameters(
        command=sys.executable,
        args=["-I", str(ROOT / "run.py"), "mcp", "--panel", "--client", "local"],
        env={"LOCALAPPDATA": str(root)}), read_timeout_seconds=90)


class Permissions(unittest.TestCase):
    def setUp(self):
        self.tmp = isolate(self)
        self.ticket = self.tmp / "UzelFEM" / "mcp" / "active.json"
        self.panel, self.rev = launch(self)
        self.grant = dict(self.rev, client="local", consent=True)

    def start(self):
        return self.panel.panel_post("mcp-start", self.grant)["mcp"]

    def test_default_deny_explicit_consent_client_and_expiry(self):
        for body in (self.rev, dict(self.grant, consent=1), dict(self.grant, consent=False),
                     dict(self.grant, client="unknown"), dict(self.grant, revision="stale"),
                     dict(self.grant, confirmed=True)):
            with self.assertRaises(ValueError):
                self.panel.panel_post("mcp-start", body)
        self.assertFalse(self.ticket.exists())
        for field in ("expires", "heartbeat"):
            live = self.start()
            self.assertTrue(live["active"])
            self.assertLessEqual(live["seconds"], 900)
            with self.assertRaisesRegex(ValueError, "MCP_DISCONNECTED"):
                request("other", "read_model")
            self.assertEqual(request("local", "read_model")["nodes"], 132)
            link = self.panel.side.link
            if field == "expires":
                link.expires = 0
            else:
                link.heartbeat -= HEARTBEAT + 1
            with self.assertRaisesRegex(ValueError, "MCP_DISCONNECTED"):
                request("local", "read_model")
            self.assertFalse(self.panel.panel_post("mcp-info", self.rev)["active"])
            self.assertFalse(self.ticket.exists())

    def test_http_channels_and_operations_are_separate(self):
        self.start()
        secret = json.loads(self.ticket.read_bytes())["secret"]

        def post(path, expected, op="read_model", args=None, **extra):
            headers = {"Content-Type": "application/json", "X-Uzel-MCP": secret, **extra}
            c = http.client.HTTPConnection(self.panel.host, timeout=5)
            try:
                c.request("POST", path, json.dumps({"op": op, "args": args or {}}), headers)
                r = c.getresponse()
                raw = r.read()
                self.assertEqual(r.status, expected, raw[:200])
                for value in (secret, self.panel.token, self.rev["revision"], str(self.tmp)):
                    self.assertNotIn(value.encode(), raw)
            finally:
                c.close()

        post(ROUTE, 200)
        post(ROUTE, 403, Origin="http://" + self.panel.host)
        post(ROUTE, 403, Host="other.invalid")
        post(ROUTE, 403, **{"X-Uzel-MCP": self.panel.token})
        post(ROUTE, 403, **{"X-Uzel-Editor": secret})
        post(ROUTE, 413, args={"text": "a" * 5000})
        post("/editor/claim", 403, **{"X-Uzel-Editor": secret})
        for name in ("approve-spr", "stage-spr", "prepare", "apply", "mcp-start", "state"):
            post(ROUTE, 409, name)
            post("/panel/" + name, 403, Origin="http://" + self.panel.host, **{"X-Uzel": secret})
        post(ROUTE, 409, "inspect_group", {"group": True, "elements": []})
        post(ROUTE, 409, "read_model", {"path": "x"})
        self.start()
        post(ROUTE, 403)
        self.assertFalse(self.panel.side.job or self.panel.side.pending)

    def test_replace_and_other_panel_revoke_the_old_grant(self):
        self.start()
        old = request("local", "inspect_group", group=1, elements=[])["candidate"]
        other, revision = launch(self)
        other.panel_post("mcp-start", dict(revision, client="local", consent=True))
        self.assertFalse(self.panel.panel_post("mcp-info", self.rev)["active"])
        self.assertTrue(self.ticket.is_file())
        with self.assertRaisesRegex(ValueError, "STALE_CANDIDATE"):
            request("local", "propose_group_edit", group=1, candidate_id=old["candidate_id"])
        other.panel_post("frame", revision)
        self.assertFalse(self.ticket.exists())

    def test_concurrent_retries_and_explicit_list_decision(self):
        self.start()
        match = request("local", "inspect_group", group=1, elements=[])["candidate"]

        def submit(_):
            return request("local", "propose_group_edit", group=1, candidate_id=match["candidate_id"])

        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(submit, range(4)))
        self.assertTrue(all(row == responses[0] for row in responses))
        before = responses[0]
        self.assertEqual(before["status"], "awaiting_engineer")
        self.assertFalse((self.tmp / "UzelFEM" / "reviews").exists())
        body = dict(self.rev, key=1)
        nonce = self.panel.panel_post("prepare", body)["nonce"]
        self.assertEqual(submit(None), before)
        self.panel.panel_post("apply", dict(body, nonce=nonce, confirmed=True))
        saved = request("local", "get_proposal_status", proposal_id=before["proposal_id"])
        self.assertEqual(saved["status"], "list_only")
        self.assertFalse(saved["verified_copy"])
        self.assertNotIn(nonce, json.dumps(saved))
        self.assertFalse(self.panel.side.job)

    def test_local_probe_requests_only_the_review_card(self):
        entry = [sys.executable, "-E", "-s", "-X", "utf8", "-m", "uzel.mcp_probe"]
        self.start()
        success = subprocess.run(entry + ["--group", "1", "--propose"], cwd=ROOT, timeout=40,
                                 capture_output=True, encoding="utf-8")
        self.assertEqual(success.returncode, 0, success.stderr)
        self.assertIn("93 → 105", success.stdout)
        self.assertIn("Карточка ждёт решения", success.stdout)
        self.assertEqual(self.panel.panel_post("mcp-info", self.rev)["last_action"], "get_proposal_status")
        self.assertFalse(self.panel.side.job or self.panel.side.pending)
        self.panel.panel_post("mcp-stop", self.rev)
        deny = subprocess.run(entry, cwd=ROOT, timeout=40, capture_output=True, encoding="utf-8")
        self.assertEqual(deny.returncode, 1)
        self.assertIn("Локальный тест", deny.stderr)
        self.assertNotIn("Traceback", deny.stderr)
        self.assertNotIn("300", deny.stderr)

    def test_profiles_contain_no_file_grants(self):
        folder = generate_link(self.tmp / "Profiles.uzel-private")
        for profile in CLIENTS:
            config = json.loads((folder / f"{profile}.local.json").read_bytes())
            cmd = config["mcpServers"]["uzel-scad"]
            self.assertEqual(cmd["args"], ["-I", str(ROOT / "run.py"), "mcp", "--panel", "--client", profile])
            self.assertLessEqual(set(cmd.get("env", {})), {"LOCALAPPDATA"})
            if profile == "chatgpt":
                toml = tomllib.loads((folder / "codex.local.toml").read_text(encoding="utf-8"))
                target = toml["mcp_servers"]["uzel-scad"]
                self.assertEqual(cmd, {k: target[k] for k in cmd})
        with self.assertRaises(ValueError):
            generate_link(folder)
        self.assertFalse(self.ticket.exists())


class StdioPanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_process_from_consent_to_decision(self):
        tmp = isolate(self)
        panel, rev = launch(self)
        async with client(tmp) as sdk:
            async def tool(name, error=False, **args):
                result = await sdk.call_tool(name, args)
                self.assertEqual(bool(result.is_error), error, name)
                if error:
                    return result.content[0].text
                return result.structured_content

            tools = (await sdk.list_tools()).tools
            docs = json.loads((ROOT / "docs" / "mcp-panel-tools.json").read_bytes())["tools"]
            self.assertEqual({t.name: t.input_schema for t in tools}, {t["name"]: t["inputSchema"] for t in docs})
            self.assertEqual(len(tools), 9)
            self.assertEqual([t.name for t in tools if not t.annotations.read_only_hint], ["propose_group_edit"])
            for t in tools:
                self.assertFalse(t.input_schema["additionalProperties"])
                self.assertFalse(t.annotations.destructive_hint)
                self.assertFalse({"path", "file", "command", "confirmed", "nonce", "add", "remove"}
                                 & t.input_schema["properties"].keys())
            self.assertIn(NO_LINK, await tool("read_model", True))
            self.assertFalse((await tool("get_repair_rules", code="assignment_transfer"))["auto_apply"])
            panel.panel_post("mcp-start", dict(rev, consent=True, client="local"))
            summary = await tool("run_check")
            self.assertEqual((summary["issue_count"], summary["group_candidates"]), (0, 1))
            self.assertFalse(summary["editable"] or summary["solver_run"])
            self.assertEqual((await tool("find_group_gaps"))["items"][0]["missing"], 12)
            self.assertEqual((await tool("find_group_gaps", offset=1))["items"], [])
            for kwargs in ({"group": True}, {"group": 1, "elements": [2, 2]},
                           {"group": 1, "elements": list(range(1, 52))}, {"group": 2}):
                await tool("inspect_group", True, **kwargs)
            data = await tool("inspect_group", group=1, elements=[1, 21, 300])
            self.assertEqual((data["present"], data["retired"], data["absent"]), ([1], [21], [300]))
            candidate = data["candidate"]
            self.assertEqual((candidate["active_before"], candidate["active_after"]), (93, 105))
            self.assertEqual(candidate["add"], list(range(300, 312)))
            self.assertFalse(candidate["remove"])
            args = dict(group=1, candidate_id=candidate["candidate_id"])
            for kw in (dict(confirmed=True), dict(add=[99]), dict(path="file"), dict(group=2),
                       dict(candidate_id="0" * 32)):
                await tool("propose_group_edit", True, **(args | kw))
            await tool("apply_edit", True, **args)
            self.assertFalse(panel.side.link.submissions)
            proposal = await tool("propose_group_edit", **args)
            self.assertEqual(proposal, await tool("propose_group_edit", **args))
            self.assertFalse(panel.side.job or panel.side.pending)
            self.assertEqual(proposal["status"], "awaiting_engineer")
            status = dict(proposal_id=proposal["proposal_id"])
            info = panel.panel_post("mcp-info", rev)
            self.assertEqual(info["last_group"], 1)
            self.assertEqual(panel.panel_post("state", {})["cards"][0]["requested_by"], CLIENTS["local"])
            panel.panel_post("cancel", dict(rev, key=1))
            restored = panel.panel_post("restore", dict(rev, key=1))
            self.assertIsNone(restored["cards"][0]["requested_by"])
            self.assertEqual((await tool("get_proposal_status", **status))["status"], "declined")
            self.assertEqual((await tool("propose_group_edit", **args))["status"], "declined")
            panel.panel_post("mcp-stop", rev)
            self.assertIn(NO_LINK, await tool("get_proposal_status", True, **status))
            panel.panel_post("mcp-start", dict(rev, consent=True, client="local"))
            await tool("get_proposal_status", True, **status)
            await tool("propose_group_edit", True, **args)
            frame = panel.panel_post("frame", rev)
            self.assertIn(NO_LINK, await tool("read_model", True))
            panel.panel_post("mcp-start", dict(revision=frame["revision"], consent=True, client="local"))
            self.assertEqual((await tool("run_check"))["issue_count"], 3)
            self.assertEqual((await tool("uzel_issues", limit=1))["items"][0]["elements"], [17])
            self.assertEqual((await tool("find_intersections"))["detected"], 0)
            self.assertIn("GROUP_DATA_UNAVAILABLE", await tool("find_group_gaps", True))
            await tool("uzel_issues", True, limit=51)

    @unittest.skipUnless(os.getenv("UZEL_TEST_GROUP_SNAPSHOT") and os.getenv("UZEL_TEST_REOPEN"),
                         "Set UZEL_TEST_GROUP_SNAPSHOT and UZEL_TEST_REOPEN to two private SCAD snapshots")
    async def test_local_reopened_group_no_second_proposal(self):
        tmp = isolate(self)
        paths = [Path(os.environ[name]) for name in ("UZEL_TEST_GROUP_SNAPSHOT", "UZEL_TEST_REOPEN")]
        digests = [sha256(p) for p in paths]
        async with client(tmp) as sdk:
            async def fetch(name, **args):
                result = await sdk.call_tool(name, args)
                self.assertFalse(result.is_error)
                return result.structured_content

            first, rev = await asyncio.to_thread(launch, self, paths[0])
            first.panel_post("mcp-start", dict(rev, client="local", consent=True))
            card, = first.side.cards.values()
            group = card["key"]
            added = card["add"]
            self.assertEqual((await fetch("run_check"))["group_candidates"], 1)
            row = await fetch("inspect_group", group=group, elements=added)
            self.assertEqual(row["absent"], added)
            proposal = await fetch("propose_group_edit", group=group, candidate_id=row["candidate"]["candidate_id"])
            self.assertEqual(proposal["status"], "awaiting_engineer")
            self.assertFalse(first.side.job)
            first.panel_post("mcp-stop", rev)
            second, rev = await asyncio.to_thread(launch, self, paths[1])
            second.panel_post("mcp-start", dict(rev, client="local", consent=True))
            checked = await fetch("inspect_group", group=group, elements=added)
            self.assertIsNone(checked["candidate"])
            self.assertEqual(checked["present"], added)
            self.assertEqual(checked["active"], card["after"])
            self.assertEqual([sha256(p) for p in paths], digests)
            self.assertFalse((tmp / "UzelFEM" / "edits").exists())
