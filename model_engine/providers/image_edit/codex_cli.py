"""Image edit through the local Codex CLI (ChatGPT subscription login, no API key).

Codex is a full coding agent, and a developer's own Codex config often grants
full disk access and extra MCP tools. This client only wants the built-in image
generation tool, so every call runs behind three layers:

1. Isolation: ignore the user's config, exec-policy rules and hooks.
2. Sandbox: read-only, never ask for approval, empty scratch cwd, no session file.
3. Watchdog: read the `--json` event stream and kill Codex the moment it starts any
   item that is not plain agent text. Image generation never appears in that stream
   (checked against codex-cli 0.171.0), so any other item means a real tool call.

Layer 3 reacts after a tool has started, so layers 1-2 are what actually bound the
damage; the watchdog turns a misbehaving run into a loud failure instead of a result.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from typing import Optional

from ..registry import ImageEditRequest

CODEX_TIMEOUT_SECONDS = 300.0
# Plain text items; anything else in the stream is a tool call.
_ALLOWED_ITEM_TYPES = frozenset({"agent_message", "reasoning"})

_INSTRUCTIONS = (
    "Use your image generation tool to edit the attached image as described below. "
    "Do not run shell commands, read files, browse, or call any other tool. "
    "After the image is generated, reply with only the word DONE.\n\n"
)


class CodexToolGateError(RuntimeError):
    """Codex tried to use a tool other than image generation and was stopped."""


def edit_with_codex_cli(request_: ImageEditRequest, *, api_key: Optional[str]) -> bytes:
    del api_key  # Codex authenticates with its own login under CODEX_HOME.
    codex_bin = os.environ.get("TOWA_CODEX_BIN") or shutil.which("codex")
    if not codex_bin:
        raise RuntimeError("Codex CLI not found; install it or set TOWA_CODEX_BIN")
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")

    with tempfile.TemporaryDirectory(prefix="towa-codex-") as scratch:
        scratch_dir = Path(scratch)
        work_dir = scratch_dir / "work"
        work_dir.mkdir()
        input_path = scratch_dir / "input.png"
        input_path.write_bytes(request_.image_png)
        stderr_path = scratch_dir / "stderr.txt"

        command = [
            codex_bin, "exec",
            "--ignore-user-config", "--ignore-rules", "--disable", "hooks",
            "--sandbox", "read-only", "-c", 'approval_policy="never"',
            "--ephemeral", "--skip-git-repo-check", "--json",
            "-C", str(work_dir),
        ]
        if request_.model:
            command += ["-m", request_.model]
        # `-i` takes every following argument as an image, so the prompt goes through stdin.
        command += ["-i", str(input_path), "-"]

        with stderr_path.open("w") as stderr_file:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr_file,
                text=True,
                cwd=work_dir,
            )
            timer = threading.Timer(CODEX_TIMEOUT_SECONDS, process.kill)
            timer.start()
            try:
                assert process.stdin is not None and process.stdout is not None
                process.stdin.write(_INSTRUCTIONS + request_.prompt)
                process.stdin.close()
                thread_id = _watch_events(process)
                returncode = process.wait()
            finally:
                timer.cancel()
                if process.poll() is None:
                    process.kill()
                    process.wait()
                if process.stdout is not None:
                    process.stdout.close()

        if returncode != 0:
            stderr_tail = stderr_path.read_text(errors="replace")[-2000:]
            raise RuntimeError(f"Codex CLI exited with {returncode}: {stderr_tail}")

    if not thread_id:
        raise RuntimeError("Codex CLI did not report a thread id")
    image_dir = codex_home / "generated_images" / thread_id
    images = sorted(image_dir.glob("*.png"), key=lambda path: path.stat().st_mtime)
    if not images:
        raise RuntimeError(f"Codex CLI produced no image for thread {thread_id} in {image_dir}")
    return images[-1].read_bytes()


def _watch_events(process: subprocess.Popen[str]) -> Optional[str]:
    thread_id: Optional[str] = None
    assert process.stdout is not None
    for line in process.stdout:
        line = line.strip()
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        if event.get("type") == "thread.started":
            thread_id = event.get("thread_id")
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") not in _ALLOWED_ITEM_TYPES:
            process.kill()
            process.wait()
            raise CodexToolGateError(f"Codex started a disallowed tool item: {item.get('type')}")
    return thread_id
