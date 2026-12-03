"""Headless Claude Code on the owner's SUBSCRIPTION (CLAUDE_CODE_OAUTH_TOKEN). Never an API key.

    claude -p "<prompt>" --output-format json --tools "" ...

- one request at a time (queue of 1), timeout, no tools, no MCP, empty working dir;
- API-key variables are stripped from the child environment even if someone sets them;
- subscription limit / auth errors become a clear message instead of a crash.
Claude only reads and proposes. It has no way to reach Ozon or the sheet.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from dataclasses import dataclass

from app.config import FORBIDDEN_ENV

log = logging.getLogger(__name__)

LIMIT_MARKERS = ("usage limit", "rate limit", "limit reached", "quota", "5-hour limit", "weekly limit")
AUTH_MARKERS = ("invalid api key", "oauth", "unauthorized", "authentication", "please run /login", "401")


@dataclass
class ClaudeResult:
    ok: bool
    text: str
    error: str | None = None  # "limit" | "auth" | "timeout" | "busy" | "failed"


def child_env(token: str, base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    for k in FORBIDDEN_ENV:
        env.pop(k, None)
    env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    env["DISABLE_AUTOUPDATER"] = "1"
    env["DISABLE_TELEMETRY"] = "1"
    return env


def build_cmd(bin_: str, prompt: str, system: str, model: str | None = None) -> list[str]:
    cmd = [
        bin_, "-p", prompt,
        "--output-format", "json",
        "--tools", "",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--system-prompt", system,
    ]  # fmt: skip
    if model:
        cmd += ["--model", model]
    return cmd


def parse_output(stdout: str, stderr: str, returncode: int) -> ClaudeResult:
    data = None
    try:
        data = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else None
    except (ValueError, IndexError):
        data = None
    text = (data or {}).get("result") or ""
    is_err = bool((data or {}).get("is_error")) or returncode != 0 or data is None
    if not is_err:
        return ClaudeResult(True, text)
    blob = f"{text} {stderr} {stdout}".lower()
    if any(m in blob for m in LIMIT_MARKERS):
        return ClaudeResult(False, "", "limit")
    if any(m in blob for m in AUTH_MARKERS):
        return ClaudeResult(False, "", "auth")
    return ClaudeResult(False, "", "failed")


class ClaudeRunner:
    def __init__(self, token: str, bin_: str = "claude", timeout_s: int = 180, model: str | None = None):
        self.token, self.bin, self.timeout_s, self.model = token, bin_, timeout_s, model
        self._lock = asyncio.Lock()
        self._workdir = tempfile.mkdtemp(prefix="claude-empty-")

    @property
    def available(self) -> bool:
        return bool(self.token)

    async def ask(self, prompt: str, system: str) -> ClaudeResult:
        if not self.available:
            return ClaudeResult(False, "", "auth")
        if self._lock.locked():
            return ClaudeResult(False, "", "busy")
        async with self._lock:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *build_cmd(self.bin, prompt, system, self.model),
                    cwd=self._workdir,
                    env=child_env(self.token),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except FileNotFoundError:
                log.error("Claude CLI not found: %s", self.bin)
                return ClaudeResult(False, "", "failed")
            try:
                out, err = await asyncio.wait_for(proc.communicate(), self.timeout_s)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                return ClaudeResult(False, "", "timeout")
            res = parse_output(out.decode(errors="replace"), err.decode(errors="replace"), proc.returncode)
            if not res.ok:
                log.warning("Claude failed: %s (rc=%s)", res.error, proc.returncode)
            return res


ERROR_TEXT = {
    "limit": "Лимит подписки Claude исчерпан. Кнопки и команды работают, анализ — позже.",
    "auth": "Claude не авторизован: проверьте CLAUDE_CODE_OAUTH_TOKEN в Railway (claude setup-token).",
    "timeout": "Claude не ответил вовремя. Попробуйте короче.",
    "busy": "Claude занят предыдущим вопросом, подождите минуту.",
    "failed": "Claude сейчас недоступен. Кнопки и команды работают.",
}
