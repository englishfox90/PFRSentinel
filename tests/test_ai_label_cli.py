"""AI pre-label through the Claude Code CLI, and the token/cost accounting."""
import json

import numpy as np
import pytest

from ml import ai_labeler
from ml.ai_label_cli import build_command, build_input, parse_events
from ml.ai_label_cost import CostTally, usage_record
from services.fits_writer import write_fits

ANSWER = {"roof_open": False, "roof_confidence": 0.9, "sky_condition": "",
          "clouds_visible": False, "sky_confidence": 0.9, "reasoning": "Roof fills the frame."}

# The shape of the CLI's final stream-json event (claude 2.1.334, one frame, Haiku).
RESULT_EVENT = {
    "type": "result", "subtype": "success", "is_error": False,
    "result": json.dumps(ANSWER), "structured_output": ANSWER,
    "total_cost_usd": 0.00029553, "num_turns": 2,
    "usage": {"input_tokens": 2, "cache_creation_input_tokens": 668,
              "cache_read_input_tokens": 1473, "output_tokens": 294},
}


def _stream(*events):
    return "\n".join(json.dumps(e) for e in events) + "\n"


def test_command_allows_only_the_structured_output_tool():
    cmd = build_command("claude", "claude-haiku-5-5", "prompt", {"type": "object"}, "low")

    assert cmd[1] == "-p"
    assert cmd[cmd.index("--tools") + 1] == "StructuredOutput"
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-5-5"
    assert "--no-session-persistence" in cmd and "--strict-mcp-config" in cmd
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == {"type": "object"}


def test_input_is_one_stream_json_user_message_with_the_image():
    line = build_input("QUJD", "hint")
    message = json.loads(line)

    assert line.endswith("\n") and line.count("\n") == 1
    image, text = message["message"]["content"]
    assert image["source"] == {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}
    assert text == {"type": "text", "text": "hint"}


def test_answer_and_result_come_from_the_final_event():
    stdout = _stream({"type": "system", "subtype": "init"}, RESULT_EVENT) + "not json\n"

    answer, result = parse_events(stdout)

    assert answer == ANSWER
    assert result["total_cost_usd"] == 0.00029553


@pytest.mark.parametrize("event", [
    {"type": "result", "is_error": True, "result": "Not logged in · Please run /login"},
    {"type": "result", "is_error": False, "result": "I couldn't submit", "structured_output": None},
])
def test_no_structured_answer_raises_with_the_cli_words(event):
    with pytest.raises(RuntimeError) as info:
        parse_events(_stream(event))
    assert event["result"][:10] in str(info.value)


def test_no_result_event_raises():
    with pytest.raises(RuntimeError):
        parse_events(_stream({"type": "system", "subtype": "init"}))


def test_cli_not_signed_in_is_a_credentials_error():
    assert ai_labeler.is_credentials_error(RuntimeError("claude CLI: Not logged in · Please run /login"))
    assert ai_labeler.is_credentials_error(RuntimeError("claude CLI not found on PATH"))


def test_backend_follows_the_override_then_the_cli_on_path(monkeypatch):
    monkeypatch.setenv(ai_labeler.BACKEND_ENV, "api")
    assert ai_labeler.ai_backend() == "api"
    monkeypatch.delenv(ai_labeler.BACKEND_ENV)
    monkeypatch.setattr(ai_labeler, "cli_path", lambda: "C:/bin/claude.exe")
    assert ai_labeler.ai_backend() == "cli"
    monkeypatch.setattr(ai_labeler, "cli_path", lambda: None)
    assert ai_labeler.ai_backend() == "api"


def test_cli_label_carries_the_cli_cost(tmp_path, monkeypatch):
    fits = tmp_path / "lum_20261201_010101.fits"
    write_fits(str(fits), np.random.default_rng(3).random((64, 64)).astype(np.float32))
    seen = {}

    def fake_run_cli(jpeg_b64, text, model, system_prompt, schema, effort, timeout):
        seen.update(model=model, schema=schema, effort=effort)
        return ANSWER, RESULT_EVENT

    monkeypatch.setenv(ai_labeler.BACKEND_ENV, "cli")
    monkeypatch.delenv(ai_labeler.MODEL_ENV, raising=False)
    monkeypatch.setattr(ai_labeler, "run_cli", fake_run_cli)

    result = ai_labeler.label_lum_frame(fits)

    assert seen["model"] == "claude-haiku-5-5" and seen["effort"] == "low"
    assert seen["schema"] is ai_labeler.SUGGESTION_SCHEMA
    assert result["backend"] == "cli" and result["roof_open"] is False
    assert result["usage"]["cost_usd"] == pytest.approx(0.00029553)
    assert result["usage"]["cache_read_tokens"] == 1473


def test_usage_record_prices_cache_and_leaves_unknown_models_unpriced():
    usage = {"input_tokens": 1_000_000, "output_tokens": 0,
             "cache_creation_input_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000}
    assert usage_record(usage, "claude-haiku-5-5")["cost_usd"] == pytest.approx(0.10 + 0.125 + 0.01)
    assert usage_record(usage, "some-other-model")["cost_usd"] is None


def test_tally_sums_calls_and_reports_per_frame():
    tally = CostTally()
    tally.add({"input_tokens": 10, "output_tokens": 300, "cache_read_tokens": 1500, "cost_usd": 0.0003})
    tally.add({"input_tokens": 10, "output_tokens": 100, "cost_usd": 0.0001})
    tally.add({"input_tokens": 5, "output_tokens": 5, "cost_usd": None})
    tally.add(None)

    assert tally.calls == 3 and tally.unpriced_calls == 1
    assert tally.cost_usd == pytest.approx(0.0004)
    assert tally.per_call() == pytest.approx(0.0002)
    assert "3 calls" in tally.summary() and "1 unpriced" in tally.summary()
