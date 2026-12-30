import json
from pathlib import Path
import tempfile
import sys
import unittest

import mcp

from uzel.model import DEMO, read


class StdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_client(self):
        with tempfile.TemporaryDirectory() as work:
            snapshot = Path(work) / "snapshot.json"
            snapshot.write_bytes(DEMO.read_bytes())
            params = mcp.StdioServerParameters(
                command=sys.executable,
                args=[str(DEMO.parents[1] / "run.py"), "mcp", "--model", str(snapshot)],
            )
            async with mcp.Client(params, read_timeout_seconds=20) as client:
                tools = (await client.list_tools()).tools
                self.assertEqual({t.name for t in tools}, {"uzel_issues", "uzel_summary", "uzel_objects", "uzel_inspect"})
                self.assertTrue(all(t.annotations.read_only_hint for t in tools))

                async def call(name, **kwargs):
                    result = await client.call_tool("uzel_" + name, kwargs)
                    self.assertFalse(result.is_error)
                    return result.structured_content

                self.assertEqual((await call("summary"))["issue_count"], 3)
                page = await call("issues", limit=1)
                self.assertEqual((page["items"][0]["elements"], page["next_offset"]), ([17], 1))
                self.assertEqual((await call("inspect", kind="nodes", number=37))["degree"], 0)
                self.assertEqual((await call("objects", kind="elements", offset=57))["items"][0]["id"], 58)
                bad = await client.call_tool("uzel_inspect", {"kind": "nodes", "number": 0})
                self.assertTrue(bad.is_error)
                data = read(DEMO)
                data["selection"]["nodes"] = [37]
                snapshot.write_text(json.dumps(data), encoding="utf-8")
                selected = await call("objects", kind="nodes", selected_only=True)
                self.assertEqual(selected["items"][0]["id"], 37)
                # The host can replace a valid snapshot with an empty one.
                snapshot.write_text(json.dumps({"units": "m", "source": "SCAD++", "load_cases": 0,
                                                "nodes": [], "elements": []}), encoding="utf-8")
                summary = await call("summary")
                self.assertEqual(summary["status"], "unavailable")
                self.assertIsNone(summary["issue_count"])
                self.assertEqual(summary["diagnostic"]["code"], "SCAD_EMPTY_SCHEMA")
                for name, args in (("issues", {}), ("objects", {"kind": "nodes"}),
                                   ("inspect", {"kind": "elements", "number": 1})):
                    result = await client.call_tool("uzel_" + name, args)
                    self.assertTrue(result.is_error)
                    self.assertIn("SCAD_EMPTY_SCHEMA", result.content[0].text)
                snapshot.write_bytes(DEMO.read_bytes())
                self.assertEqual((await call("summary"))["status"], "checked")
