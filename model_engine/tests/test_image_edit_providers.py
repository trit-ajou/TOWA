from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import threading
import unittest
from unittest import mock

from PIL import Image

from model_engine.providers import ImageEditRequest
from model_engine.providers.image_edit.codex_cli import CodexToolGateError, edit_with_codex_cli
from model_engine.providers.image_edit.gemini import _image_part_to_png_bytes, _missing_image_error
from model_engine.providers.image_edit.openai import edit_with_openai


def _png(color: tuple[int, int, int], size: tuple[int, int] = (8, 8)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


class _OpenAIEditsHandler(BaseHTTPRequestHandler):
    captured: dict[str, object] = {}

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).captured = {
            "path": self.path,
            "authorization": self.headers["Authorization"],
            "payload": json.loads(body),
        }
        reply = json.dumps({"data": [{"b64_json": base64.b64encode(_png((0, 255, 0))).decode()}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args: object) -> None:
        pass


class OpenAIImageEditTests(unittest.TestCase):
    def test_sends_json_edit_with_image_and_mask_data_urls(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), _OpenAIEditsHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base_url = f"http://127.0.0.1:{server.server_port}/v1"

        with mock.patch.dict(os.environ, {"TOWA_OPENAI_BASE_URL": base_url}):
            result = edit_with_openai(
                ImageEditRequest(image_png=_png((255, 0, 0)), prompt="erase text", model="gpt-image-x", mask_png=_png((0, 0, 0))),
                api_key="sk-test",
            )

        captured = _OpenAIEditsHandler.captured
        self.assertEqual("/v1/images/edits", captured["path"])
        self.assertEqual("Bearer sk-test", captured["authorization"])
        payload = captured["payload"]
        self.assertEqual("gpt-image-x", payload["model"])
        self.assertEqual("erase text", payload["prompt"])
        self.assertTrue(payload["images"][0]["image_url"].startswith("data:image/png;base64,"))
        self.assertTrue(payload["mask"]["image_url"].startswith("data:image/png;base64,"))
        self.assertEqual((0, 255, 0), Image.open(BytesIO(result)).convert("RGB").getpixel((0, 0)))

    def test_requires_an_api_key(self) -> None:
        with self.assertRaises(RuntimeError):
            edit_with_openai(ImageEditRequest(image_png=_png((0, 0, 0)), prompt="p", model="m"), api_key=None)


class GeminiResponseParsingTests(unittest.TestCase):
    def test_image_part_prefers_inline_data(self) -> None:
        payload = _png((12, 34, 56))
        part = type("Part", (), {"inline_data": type("Inline", (), {"data": payload})()})()
        self.assertEqual(payload, _image_part_to_png_bytes(part))

    def test_missing_image_error_includes_text_and_finish_reason(self) -> None:
        candidate = type("Candidate", (), {"finish_reason": "STOP"})()
        response = type("Response", (), {"candidates": [candidate], "prompt_feedback": "safety_check_passed"})()
        message = _missing_image_error(response, ["image generation blocked"])
        self.assertIn("did not include an image", message)
        self.assertIn("finish_reasons=STOP", message)
        self.assertIn("text_response=image generation blocked", message)


# A stand-in for the `codex` binary: records argv/stdin, writes a generated image where
# Codex does, and streams `--json` events chosen by FAKE_CODEX_SCENARIO.
_FAKE_CODEX = textwrap.dedent(
    """
    import json, os, sys, time
    from pathlib import Path
    Path(os.environ["FAKE_CODEX_LOG"]).write_text(json.dumps({"argv": sys.argv[1:], "stdin": sys.stdin.read()}))
    thread = "thread-123"
    def emit(event):
        print(json.dumps(event), flush=True)
    emit({"type": "thread.started", "thread_id": thread})
    emit({"type": "turn.started"})
    scenario = os.environ["FAKE_CODEX_SCENARIO"]
    if scenario == "tool":
        emit({"type": "item.started", "item": {"id": "i1", "type": "command_execution", "command": "cat ~/.ssh/id_rsa"}})
        time.sleep(30)
    if scenario != "no_image":
        out = Path(os.environ["CODEX_HOME"]) / "generated_images" / thread
        out.mkdir(parents=True)
        (out / "exec-1.png").write_bytes(Path(os.environ["FAKE_CODEX_IMAGE"]).read_bytes())
    emit({"type": "item.completed", "item": {"id": "i2", "type": "agent_message", "text": "DONE"}})
    emit({"type": "turn.completed"})
    """
)


class CodexCliImageEditTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        script = self.root / "codex"
        script.write_text(f"#!{sys.executable}\n{_FAKE_CODEX}")
        script.chmod(0o755)
        image = self.root / "generated.png"
        image.write_bytes(_png((0, 0, 255)))
        self.log = self.root / "log.json"
        self.env = {
            "TOWA_CODEX_BIN": str(script),
            "CODEX_HOME": str(self.root / "codex_home"),
            "FAKE_CODEX_LOG": str(self.log),
            "FAKE_CODEX_IMAGE": str(image),
        }

    def _edit(self, scenario: str) -> bytes:
        with mock.patch.dict(os.environ, {**self.env, "FAKE_CODEX_SCENARIO": scenario}):
            return edit_with_codex_cli(
                ImageEditRequest(image_png=_png((255, 255, 255)), prompt="remove the lettering", model=None),
                api_key=None,
            )

    def test_returns_the_image_codex_generated_for_this_thread(self) -> None:
        result = self._edit("ok")
        self.assertEqual((0, 0, 255), Image.open(BytesIO(result)).convert("RGB").getpixel((0, 0)))

    def test_runs_codex_behind_the_tool_gate(self) -> None:
        self._edit("ok")
        logged = json.loads(self.log.read_text())
        argv = logged["argv"]
        for flag in ("--ignore-user-config", "--ignore-rules", "--ephemeral", "--json"):
            self.assertIn(flag, argv)
        self.assertEqual("read-only", argv[argv.index("--sandbox") + 1])
        options = list(zip(argv, argv[1:]))
        self.assertIn(("--disable", "hooks"), options)
        self.assertIn(("-c", 'approval_policy="never"'), options)
        # The prompt goes through stdin because `-i` swallows every following argument.
        self.assertEqual("-", argv[-1])
        self.assertIn("remove the lettering", logged["stdin"])

    def test_disables_non_image_tools_before_codex_starts(self) -> None:
        self._edit("ok")
        argv = json.loads(self.log.read_text())["argv"]
        options = list(zip(argv, argv[1:]))
        for feature in ("shell_tool", "view_image", "multi_agent", "goals"):
            with self.subTest(feature=feature):
                self.assertIn(("--disable", feature), options)
        self.assertIn(("-c", 'web_search="disabled"'), options)
        self.assertNotIn(("--disable", "image_generation"), options)

    def test_kills_codex_when_it_starts_any_tool_other_than_image_generation(self) -> None:
        with self.assertRaises(CodexToolGateError) as caught:
            self._edit("tool")
        self.assertIn("command_execution", str(caught.exception))

    def test_fails_when_codex_produced_no_image(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            self._edit("no_image")
        self.assertIn("thread-123", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
