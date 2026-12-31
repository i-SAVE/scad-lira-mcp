import json
from pathlib import Path
import tempfile
import sys
import unittest

import mcp

from uzel.model import DEMO, read


def contract(schema):
    # SDK versions vary in whether they include display-only titles.
    if isinstance(schema, dict):
        return {key: contract(value) for key, value in schema.items() if key != "title"}
    if isinstance(schema, list):
        return [contract(value) for value in schema]
    return schema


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
                self.assertEqual({t.name for t in tools}, {
                    "uzel_issues", "uzel_summary", "uzel_objects", "uzel_inspect", "read_model",
                    "list_elements", "find_intersections", "run_check", "export_report", "compare_scad_snapshot",
                    "get_repair_rules", "trace_support", "preview_node_move"})
                self.assertTrue(all(t.annotations.read_only_hint for t in tools))
                catalog = DEMO.parents[1] / "docs" / "mcp-tools.json"
                documented = json.loads(catalog.read_text(encoding="utf-8"))["tools"]
                self.assertEqual({t.name: contract(t.input_schema) for t in tools},
                                 {t["name"]: contract(t["inputSchema"]) for t in documented})
                for tool in tools:
                    self.assertFalse({"path", "file", "command", "reference"} & tool.input_schema["properties"].keys())
                info = (await client.call_tool("read_model", {})).structured_content
                self.assertFalse(info["editable"])
                self.assertFalse(info["has_reference"])
                guide = await client.call_tool("get_repair_rules", {"code": "spring_parameters"})
                self.assertEqual(guide.structured_content["rules"][0]["code"], "spring_parameters")
                self.assertFalse(guide.structured_content["auto_apply"])
                self.assertTrue((await client.call_tool("get_repair_rules", {"code": "missing"})).is_error)
                self.assertTrue((await client.call_tool("trace_support", {"element": 1})).is_error)
                preview = {"node": 1, "expected_xyz_m": [0, 0, 0], "proposed_xyz_m": [5, 0, 0]}
                diff = (await client.call_tool("preview_node_move", preview)).structured_content
                self.assertFalse(diff["model_written"])
                self.assertEqual(diff["checks"]["after"]["coincident"], 2)
                self.assertFalse(diff["checks"]["resultant_verified"])
                stale = dict(preview, expected_xyz_m=[4, 0, 0])
                self.assertTrue((await client.call_tool("preview_node_move", stale)).is_error)
                self.assertEqual(snapshot.read_bytes(), DEMO.read_bytes())
                result = await client.call_tool("list_elements", {"offset": 57, "limit": 1})
                self.assertEqual(result.structured_content["items"][0]["id"], 58)
                crossings = (await client.call_tool("find_intersections", {})).structured_content
                self.assertEqual(crossings["detected"], 0)
                self.assertTrue(crossings["coverage"]["complete"])
                self.assertEqual((await client.call_tool("run_check", {})).structured_content["issue_count"], 3)
                self.assertIn("КЭ 17", (await client.call_tool("export_report", {"limit": 1})).structured_content["text"])
                self.assertTrue((await client.call_tool("compare_scad_snapshot", {})).is_error)

                async def call(name, **kwargs):
                    result = await client.call_tool("uzel_" + name, kwargs)
                    self.assertFalse(result.is_error)
                    return result.structured_content

                self.assertEqual((await call("summary"))["issue_count"], 3)
                self.assertEqual((await call("inspect", kind="nodes", number=1))["xyz"], [0, 0, 0])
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
