"""Every SSE streaming adapter must share the bounded chunked line reader.

History:
- #28: iter_lines() without delimiter="\\n" split JSON strings on U+2028/U+2029/U+0085.
- #162: iter_lines() buffered an unterminated line forever, bypassing max_call_s and
  max_call_chars. That fix landed in GoogleProvider._post_sse while Provider._post_stream
  and ChatGPTProvider._responses still called iter_lines().
"""
import ast
import io
import itertools
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import requests
import urllib3

import chatgpt_auth as auth
from chatgpt_provider import ChatGPTProvider
import providers


ROOT = Path(__file__).resolve().parent.parent


def _sse_response(body: str, status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.headers["Content-Type"] = "text/event-stream"
    response.raw = urllib3.HTTPResponse(body=io.BytesIO(body.encode()),
                                        preload_content=False, status=status)
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    return response


class SharedSseReaderTests(unittest.TestCase):
    def test_no_provider_module_calls_iter_lines(self):
        """Enforce the single bounded reader: iter_lines() bypasses wall-clock and buffer caps."""
        offenders = []
        for name in ("providers.py", "chatgpt_provider.py"):
            tree = ast.parse((ROOT / name).read_text(encoding="utf-8"), filename=name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr == "iter_lines":
                    offenders.append(f"{name}:{node.lineno}")
        self.assertEqual(
            offenders, [],
            "Use providers._iter_sse_lines instead of response.iter_lines() so every SSE "
            f"adapter enforces max_call_s and max_call_chars on unterminated lines: {offenders}",
        )

    def test_openai_stream_cuts_unterminated_line_by_size(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}):
            provider = providers.OpenAIProvider("m", max_call_chars=2000)
        with patch.object(providers.requests, "post",
                          return_value=_sse_response("data: " + "x" * 10_000)):
            with self.assertRaises(TimeoutError) as caught:
                provider._post_stream("https://example.invalid/v1/chat/completions", {}, {})
        self.assertIn("max_call_chars", str(caught.exception))

    def test_openai_stream_cuts_unterminated_line_by_clock(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}):
            provider = providers.OpenAIProvider("m", max_call_s=900)
        ticks = itertools.count(0.0, 400.0)
        with patch.object(providers.requests, "post",
                          return_value=_sse_response("data: " + "x" * 5_000)), \
             patch.object(providers.time, "monotonic", side_effect=lambda: next(ticks)):
            with self.assertRaises(TimeoutError) as caught:
                provider._post_stream("https://example.invalid/v1/chat/completions", {}, {})
        self.assertIn("max_call_s", str(caught.exception))

    def test_chatgpt_stream_cuts_unterminated_line_by_size_and_clock(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.dict(os.environ, {"POKEBENCH_CHATGPT_AUTH_DIR": directory,
                                     "POKEBENCH_CHATGPT_PROFILE": "test"}):
            creds = auth.Credentials()
            auth._atomic_json(creds.path, {
                "client_id": "oaiapp_test", "subject": "user-test",
                "access_token": "fake-access", "refresh_token": "fake-refresh",
                "scopes": [auth.PLAN_SCOPE], "expires_at": time.time() + 3600,
            })
            schema = {"type": "object", "properties": {"actions": {"type": "array", "items": {"type": "string"}}},
                      "required": ["actions"]}

            provider = ChatGPTProvider("test", max_call_chars=500)
            with patch("chatgpt_provider.requests.post",
                       return_value=_sse_response("data: " + "x" * 10_000)):
                with self.assertRaises(TimeoutError) as caught:
                    provider.chat("s", "u", "img", schema, "high")
            self.assertIn("max_call_chars", str(caught.exception))

            provider = ChatGPTProvider("test", max_call_s=900)
            ticks = itertools.count(0.0, 400.0)
            with patch("chatgpt_provider.requests.post",
                       return_value=_sse_response("data: " + "x" * 5_000)), \
                 patch.object(providers.time, "monotonic", side_effect=lambda: next(ticks)):
                with self.assertRaises(TimeoutError) as caught:
                    provider.chat("s", "u", "img", schema, "high")
            self.assertIn("max_call_s", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
