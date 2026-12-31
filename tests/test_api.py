import http.client
import json
import os
import threading
import unittest
from unittest.mock import patch

from uzel.assistant import answer, options, send
from uzel.checks import Review
from uzel.model import DEMO, read
from uzel.web import Panel


class ProviderTests(unittest.TestCase):
    @patch("uzel.assistant.send")
    def test_private_question_and_history_never_leave_the_process(self, send):
        review = Review(read(DEMO))
        for flag in (False, None, "true", 1):
            body = {"provider": "openai", "share": flag, "model": "example", "text": "КЭ 17",
                    "history": [{"role": "user", "content": "Узел 37 без элементов"}]}
            result = answer(review, body)
            self.assertIn("КЭ 17", result)
            self.assertIn("Не задана жёсткость", result)
        send.assert_not_called()

    @patch.dict(os.environ, {"DASHSCOPE_BASE_URL": "https://example.invalid/v1", "OPENAI_API_KEY": "test-key"})
    @patch("uzel.assistant.http.client.HTTPSConnection")
    def test_adapters_and_consent(self, https):
        review = Review(read(DEMO))
        self.assertNotIn("test-key", json.dumps(options()))
        response = https.return_value.getresponse.return_value
        response.status = 200
        for provider in ("openai", "claude", "qwen", "gemini"):
            claude = provider == "claude"
            response.read.return_value = json.dumps(
                {"content": [{"type": "text", "text": "OK"}]} if claude else
                {"choices": [{"message": {"content": "OK"}}]})
            for share in (False, True):
                https.reset_mock()
                result = answer(review, {"provider": provider, "text": "Вопрос", "key": "dummy",
                                       "model": "demo", "focus": {"kind": "nodes", "id": 38}, "share": share})
                if not share:
                    https.assert_not_called()
                    self.assertIn("локальные", result)
                    continue
                self.assertEqual(result, "OK")
                method, url, data, headers = https.return_value.request.call_args.args
                self.assertEqual(method, "POST")
                self.assertTrue(url.endswith("/messages" if claude else "/chat/completions"))
                self.assertIn("x-api-key" if claude else "Authorization", headers)
                payload = json.loads(data)
                self.assertEqual("system" in payload, claude)
                prompt = payload["system"] if claude else payload["messages"][0]["content"]
                self.assertIn("SPRING", prompt)
                self.assertIn("резервная копия", prompt)
                self.assertEqual("xyz" in str(payload), share)
                self.assertEqual("no_rigidity" in str(payload), share)
                self.assertNotIn("dummy", str(payload))

    @patch("uzel.assistant.http.client.HTTPConnection")
    def test_custom_loopback(self, http):
        response = http.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"choices":[{"message":{"content":"OK"}}]}'
        self.assertEqual(send("http://127.0.0.1:11434/v1", "custom", "", {}), "OK")
        with self.assertRaises(ValueError):
            send("http://example.org/v1", "custom", "key", {})
        http.assert_called_once()

    @patch("uzel.assistant.http.client.HTTPSConnection")
    def test_key_and_redirect_safety(self, https):
        with self.assertRaisesRegex(ValueError, "ключ"):
            send("https://example.invalid/v1", "gemini", "", {})
        https.assert_not_called()
        response = https.return_value.getresponse.return_value
        response.status = 302
        with self.assertRaisesRegex(ValueError, "302"):
            send("https://example.invalid/v1", "gemini", "key", {})
        response.read.assert_not_called()


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Panel(DEMO)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join()

    def post(self, url, body=b"{}", **headers):
        conn = http.client.HTTPConnection(self.server.host, timeout=5)
        try:
            auth = {"X-Uzel": self.server.token, "Origin": "http://" + self.server.host}
            conn.request("POST", url, body, auth | headers)
            r = conn.getresponse()
            return r.status, json.loads(r.read())
        finally:
            conn.close()

    def test_origin(self):
        for h in [{"X-Uzel": ""}, {"Origin": "http://example.org"}, {"Host": "example.org"}]:
            self.assertEqual(self.post("/state", **h)[0], 403)

    def test_empty_snapshot_in_browser_and_report(self):
        raw = json.dumps({"source": "SCAD++", "units": "m", "nodes": [], "elements": [], "load_cases": 0})
        try:
            status, state = self.post("/import", raw, **{"X-Format": ".json"})
            self.assertEqual(status, 200)
            self.assertEqual(state["summary"]["diagnostic"]["code"], "SCAD_EMPTY_SCHEMA")
            self.assertIsNone(self.post("/state")[1]["summary"]["issue_count"])
            self.assertIn("Проверка не выполнена", self.post("/report")[1]["text"])
            self.assertIn("SCAD_EMPTY_SCHEMA", self.post("/chat", json.dumps({"text": "Проверь схему"}))[1]["text"])
        finally:
            self.post("/demo")

    def test_ui_routes(self):
        self.assertEqual(self.post("/state")[1]["summary"]["issue_count"], 3)
        self.assertEqual(self.post("/import", b"{", **{"X-Format": ".json"})[0], 400)
        self.assertIn("КЭ 17", self.post("/report")[1]["text"])
        self.assertIn("3.6", self.post("/chat", json.dumps({"text": "КЭ 17"}))[1]["text"])
        raw = (DEMO.parents[1] / "examples/portal.lira.txt").read_bytes()
        self.assertEqual(self.post("/import", raw, **{"X-Format":".txt"})[1]["summary"]["nodes"], 4)
        self.assertEqual(self.post("/demo")[1]["summary"]["nodes"], 38)
