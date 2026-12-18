"""Regression tests ensuring UTF-8 SSE and text/* JSON responses never fall back to ISO-8859-1 mojibake."""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
for p in (str(PACKAGES_DIR), str(SANCTUARY_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from shell import v1_client  # noqa: E402


def _make_real_response(raw_bytes: bytes, content_type: str) -> requests.Response:
    """Build a real requests.Response with header-derived default encoding (e.g. ISO-8859-1 for text/*)."""
    resp = requests.Response()
    resp.status_code = 200
    resp.headers["Content-Type"] = content_type
    resp.encoding = requests.utils.get_encoding_from_headers(resp.headers)
    resp.raw = io.BytesIO(raw_bytes)
    resp._content = False
    return resp


class V1ClientUtf8Tests(unittest.TestCase):
    def test_consume_sse_choices_decodes_utf8_without_charset_header(self) -> None:
        sample = "You\u2019re right \u2014 \u201capp\u201d model\u2026 caf\u00e9"
        # Send unescaped UTF-8 bytes inside JSON SSE data lines, matching llama-server output.
        chunk_1 = json.dumps(
            {"choices": [{"index": 0, "delta": {"content": sample[:12]}}]},
            ensure_ascii=False,
        )
        chunk_2 = json.dumps(
            {"choices": [{"index": 0, "finish_reason": "stop", "delta": {"content": sample[12:]}}]},
            ensure_ascii=False,
        )
        wire = f"data: {chunk_1}\n\ndata: {chunk_2}\n\ndata: [DONE]\n\n".encode("utf-8")

        resp = _make_real_response(wire, "text/event-stream")
        self.assertEqual(resp.encoding, "ISO-8859-1")

        choices = v1_client._consume_sse_choices(resp)
        content = choices[0]["message"]["content"]
        self.assertEqual(content, sample)
        self.assertNotIn("\u00e2", content)
        self.assertFalse(any(0x80 <= ord(ch) <= 0x9F for ch in content))

    def test_chat_completion_step_decodes_non_streaming_text_json_as_utf8(self) -> None:
        sample = "You\u2019re right \u2014 caf\u00e9"
        wire = json.dumps(
            {"choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": sample}}]},
            ensure_ascii=False,
        ).encode("utf-8")

        resp = _make_real_response(wire, "text/plain")
        self.assertEqual(resp.encoding, "ISO-8859-1")

        with (
            patch.object(v1_client, "_http_post", return_value=resp),
            patch.object(v1_client, "_discover_base_models", return_value={"local-m": {"context_tokens": 8192, "max_output_tokens": 2048}}),
            patch("sanctuary.adapters.vram_orchestrator.start_llm", return_value=True),
        ):
            res = v1_client.chat_completion_step(
                [{"role": "user", "content": "hi"}],
                model="local-m",
                tier="local",
                base_url="http://127.0.0.1:1234/v1",
            )
        self.assertEqual(res["content"], sample)
        self.assertNotIn("\u00e2", res["content"])

    def test_local_model_switch_invalidates_stale_discovery_cache(self) -> None:
        from sebile import runner as sebile_runner

        local_base = v1_client.resolve_local_v1_base_url()
        with v1_client._STATE_LOCK:
            v1_client._MODEL_INFO_CACHE[local_base] = {
                "old_model.gguf": {"context_tokens": 8192, "max_output_tokens": 2048}
            }

        wire = json.dumps(
            {"choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}]}
        ).encode("utf-8")
        resp = _make_real_response(wire, "application/json")
        started_models: list[str | None] = []

        def _fake_start_llm(model_key: str | None = None, *args: object, **kwargs: object) -> bool:
            started_models.append(model_key)
            return True

        # 1. Explicit GGUF tier_choice resolves to (model, "local") rather than ("...", "deep") or (None, "local")
        payload = sebile_runner.ProgramPayload(id="sebile", name="sebile", persona_prompt="", model_tier="new_model.gguf")
        t_model, t_tier = sebile_runner._resolve_program_model_target(payload)
        self.assertEqual((t_model, t_tier), ("new_model.gguf", "local"))

        # 2. Switching local model invalidates cached /v1/models and boots the new model instead of old_model.gguf
        v1_client.invalidate_local_model_cache()
        with v1_client._STATE_LOCK:
            self.assertNotIn(local_base, v1_client._MODEL_INFO_CACHE)

        with (
            patch("sanctuary.runners.local_server.get_loaded_model_name", return_value="new_model.gguf"),
            patch("sanctuary.adapters.vram_orchestrator.start_llm", side_effect=_fake_start_llm),
            patch.object(
                v1_client,
                "_discover_base_models",
                return_value={"new_model.gguf": {"context_tokens": 16384, "max_output_tokens": 4096}},
            ),
            patch.object(v1_client, "_http_post", return_value=resp),
        ):
            res = v1_client.chat_completion_step(
                [{"role": "user", "content": "hello"}],
                model=None,
                tier="local",
            )
        self.assertEqual(started_models, ["new_model.gguf"])
        self.assertEqual(res["model"], "new_model.gguf")


if __name__ == "__main__":
    unittest.main()
