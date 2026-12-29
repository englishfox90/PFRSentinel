"""Run one AI label request through the Claude Code CLI (`claude -p`).

This bills the Claude subscription the CLI is signed in to, not an API account.
The frame goes in as a base64 image over stream-json input, the answer comes
back through the CLI's `--json-schema` structured output, and every other tool,
MCP server, setting and session file is switched off so a labelling call can
only ever answer the question.
"""
import json
import shutil
import subprocess
import tempfile

CLI_NAME = "claude"


def cli_path() -> str | None:
    return shutil.which(CLI_NAME)


def build_command(exe: str, model: str, system_prompt: str, schema: dict, effort: str) -> list:
    return [
        exe, "-p",
        "--model", model,
        "--effort", effort,
        "--input-format", "stream-json",
        "--output-format", "stream-json", "--verbose",
        "--json-schema", json.dumps(schema),
        "--system-prompt", system_prompt,
        # StructuredOutput is how --json-schema answers; it is the only tool.
        "--tools", "StructuredOutput",
        "--allowedTools", "StructuredOutput",
        "--strict-mcp-config",
        "--setting-sources", "",
        "--no-session-persistence",
    ]


def build_input(jpeg_b64: str, text: str) -> str:
    message = {"type": "user", "message": {"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                     "data": jpeg_b64}},
        {"type": "text", "text": text},
    ]}}
    return json.dumps(message) + "\n"


def parse_events(stdout: str) -> tuple[dict, dict]:
    """The structured answer and the `result` event it came in (tokens and
    `total_cost_usd`). Raises with the CLI's own words when there is no answer
    (not signed in, refusal, limit reached)."""
    result = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            result = event
    if result is None:
        raise RuntimeError("claude CLI produced no result")
    answer = result.get("structured_output")
    if result.get("is_error") or not isinstance(answer, dict):
        raise RuntimeError(f"claude CLI: {str(result.get('result') or result.get('subtype'))[:300]}")
    return answer, result


def run_cli(jpeg_b64: str, text: str, model: str, system_prompt: str, schema: dict,
            effort: str = "low", timeout: int = 120) -> tuple[dict, dict]:
    exe = cli_path()
    if not exe:
        raise RuntimeError("claude CLI not found on PATH")
    proc = subprocess.run(
        build_command(exe, model, system_prompt, schema, effort),
        input=build_input(jpeg_b64, text),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
        # Outside the repo, so no project CLAUDE.md or hooks reach the call.
        cwd=tempfile.gettempdir(),
    )
    try:
        return parse_events(proc.stdout)
    except RuntimeError:
        if proc.returncode and proc.stderr.strip():
            raise RuntimeError(f"claude CLI exit {proc.returncode}: {proc.stderr.strip()[-300:]}")
        raise
