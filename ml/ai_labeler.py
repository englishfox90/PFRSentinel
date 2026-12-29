#!/usr/bin/env python3
"""
AI pre-labeler for PFR Sentinel lum frames (dev tool).

Sends a stretched lum FITS frame to Claude Haiku and asks for the two labels we
actually care about: is the metal roof open, and what are the clouds like. The
result is stored as an `ai_suggestion` block in the calibration JSON — it never
overwrites a human label, it only pre-fills the form.

Credentials come from the Anthropic SDK's usual chain: `ant auth login`, or the
ANTHROPIC_API_KEY environment variable. The model is configurable via
PFR_AI_LABEL_MODEL (defaults to claude-haiku-5-5).
"""
import os
import json
import base64
import threading

import anthropic

from services.logger import app_logger
from ml.ai_label_cli import cli_path, run_cli
from ml.ai_label_cost import usage_record
from ml.labeling_io import fits_to_jpeg_bytes

DEFAULT_MODEL = "claude-haiku-5-5"
MODEL_ENV = "PFR_AI_LABEL_MODEL"
BACKEND_ENV = "PFR_AI_LABEL_BACKEND"
# Measured on Haiku 5.5 (2026-12-05, 3 frames via the CLI): $0.0004 a frame at
# list price -- a 256 px JPEG and a cached prompt in, ~300-500 tokens out.
AI_COST_PER_FRAME = 0.0004

# Must match the LabelsWidget sky_condition combo box (minus the empty entry).
SKY_CONDITIONS = ["Clear", "Partly Cloudy", "Overcast"]

CREDENTIALS_HINT = (
    "Not signed in. With the claude CLI installed, run `claude` once and /login "
    "(uses your subscription). Without it, sign in with `ant auth login` or set "
    "ANTHROPIC_API_KEY in the shell you launch the tool from, then restart it.")

SYSTEM_PROMPT = f"""You are labelling monochrome luminance frames from cameras mounted on \
telescope piers inside roll-off-roof observatories. Different sites see different things: \
some cameras look straight up at sky, some are wide or fisheye views where the telescope \
tube, mount, cables and dew shields fill much of the frame, and some show a circular \
fisheye image with dark corners. Judge ONLY from the image; the text context is a weak \
hint, not ground truth.

Decide two things:

1. roof_open: is ANY sky visible anywhere in the frame?
   - true if you can see stars (even a few, even only around the edges of equipment), \
the Moon, clouds, a sky gradient or the Milky Way in any part of the frame. Equipment \
filling most of the frame does NOT mean the roof is closed: telescope gear is in view \
whether the roof is open or not, so look at what is BEHIND and AROUND it.
   - A bright disc or glare with a starburst inside the open sky area is usually the Moon, \
not an indoor light; it means the roof is open.
   - false only when the area behind the equipment is a solid surface: roof panels, \
rafters, walls, or a uniform dark/lit enclosure interior with hard straight edges and no \
stars at all.
   - If the frame is pure sensor noise (salt-and-pepper speckle, no recognisable scene), \
you cannot tell: answer false with roof_confidence 0.1.

2. sky_condition: only meaningful when roof_open is true. Read cloud cover from \
the star field and sky texture:
   - Clear: mostly sharp pinpoint stars, dark clean background (a little haze or
     a few soft patches is still Clear).
   - Partly Cloudy: noticeable cloud patches blotting out parts of the field.
   - Overcast: most/all stars gone — large washed-out regions, uniform bright/grey
     murk, or diffuse fog/haze smearing the stars.
A bright moon can wash out faint stars WITHOUT clouds — a uniform soft glow with \
no distinct cloud edges may be moonlight, not cloud (if a moon hint is given, use \
it). If roof_open is false, set sky_condition to "" and clouds_visible to false.

Confidences are 0.0-1.0. reasoning is one short sentence. sky_condition is one of \
{SKY_CONDITIONS} or ""."""

SUGGESTION_SCHEMA = {
    "type": "object",
    "properties": {
        "roof_open": {"type": "boolean"},
        "roof_confidence": {"type": "number"},
        "sky_condition": {"type": "string", "enum": SKY_CONDITIONS + [""]},
        "clouds_visible": {"type": "boolean"},
        "sky_confidence": {"type": "number"},
        "reasoning": {"type": "string"},
    },
    "required": ["roof_open", "roof_confidence", "sky_condition",
                 "clouds_visible", "sky_confidence", "reasoning"],
    "additionalProperties": False,
}

_client = None
_client_lock = threading.Lock()


def _get_client() -> anthropic.Anthropic:
    """One client shared by every worker thread (it pools connections)."""
    global _client
    with _client_lock:
        if _client is None:
            _client = anthropic.Anthropic()
        return _client


def ai_model_name() -> str:
    return os.getenv(MODEL_ENV, DEFAULT_MODEL)


def ai_backend() -> str:
    """'cli' (Claude Code, billed to the subscription it is signed in to) when the
    `claude` CLI is installed, else 'api' (an Anthropic API account).
    PFR_AI_LABEL_BACKEND forces either."""
    forced = os.getenv(BACKEND_ENV, "").strip().lower()
    if forced in ("cli", "api"):
        return forced
    return "cli" if cli_path() else "api"


def ai_backend_label() -> str:
    """For the confirm dialogs: who is called, and what it costs."""
    if ai_backend() == "cli":
        return f"{ai_model_name()} via the claude CLI (your subscription's usage)"
    return f"{ai_model_name()} via the API"


def is_credentials_error(error) -> bool:
    """True when a failure means no usable Anthropic credentials, so every
    other frame in the batch would fail the same way."""
    if isinstance(error, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return True
    text = str(error)
    return any(marker in text for marker in (
        "Could not resolve authentication method", "Not logged in", "Please run /login",
        "claude CLI not found"))


def build_context_from_cal(cal: dict) -> dict:
    """Extract the (non-label) astronomical hints we may pass to the model.

    Only night/moon facts — never weather, roof_state, or existing labels, so the
    prediction stays independent of the answer when validated.
    """
    tc = cal.get("time_context", {})
    mc = cal.get("moon_context", {})
    return {
        "is_astronomical_night": tc.get("is_astronomical_night"),
        "moon_is_up": mc.get("moon_is_up"),
        "moon_illumination_pct": mc.get("illumination_pct"),
    }


def _context_hint(context: dict | None) -> str:
    if not context:
        return "No additional context."
    parts = []
    if context.get("is_astronomical_night") is not None:
        parts.append("astronomical night" if context["is_astronomical_night"]
                     else "not astronomical night (twilight/day)")
    if context.get("moon_is_up"):
        illum = context.get("moon_illumination_pct")
        if illum is not None:
            parts.append(f"moon is up ({illum:.0f}% illuminated)")
        else:
            parts.append("moon is up")
    else:
        parts.append("moon is down")
    return "Context hint (may be wrong): " + ", ".join(parts) + "."


def label_lum_frame(fits_path, context: dict | None = None,
                    model: str | None = None, timeout: int = 60,
                    max_retries: int = 4, effort: str = "low") -> dict:
    """Ask Claude to label a single lum frame. Raises on API/parse failure.

    The SDK retries transient failures (429, 5xx, timeouts) itself with backoff,
    which matters when several workers run at once.
    """
    model = model or ai_model_name()
    jpeg = fits_to_jpeg_bytes(fits_path)

    if ai_backend() == "cli":
        answer, result = run_cli(base64.standard_b64encode(jpeg).decode("ascii"),
                                 _context_hint(context), model, SYSTEM_PROMPT,
                                 SUGGESTION_SCHEMA, effort=effort, timeout=max(timeout, 120))
        parsed = _parse_response(json.dumps(answer))
        parsed["model"] = model
        parsed["backend"] = "cli"
        parsed["usage"] = usage_record(result.get("usage") or {}, model,
                                       cost_usd=result.get("total_cost_usd"))
        return parsed

    client = _get_client().with_options(timeout=timeout, max_retries=max_retries)
    response = client.messages.create(
        model=model,
        max_tokens=2048,
        system=SYSTEM_PROMPT,
        output_config={
            "effort": effort,
            "format": {"type": "json_schema", "schema": SUGGESTION_SCHEMA},
        },
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(jpeg).decode("ascii")}},
                {"type": "text", "text": _context_hint(context)},
            ],
        }],
    )

    if response.stop_reason == "refusal":
        raise RuntimeError(f"{model} declined to label this frame")
    if response.stop_reason == "max_tokens":
        raise RuntimeError(f"{model} ran out of tokens before answering")
    text = next((b.text for b in response.content if b.type == "text"), "")
    parsed = _parse_response(text)
    parsed["model"] = model
    parsed["backend"] = "api"
    parsed["usage"] = usage_record(response.usage, model)
    return parsed


def _confidence(value) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _parse_response(content: str) -> dict:
    """Normalise the model's JSON (structured output, so it parses; the values
    are still clamped and checked)."""
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end == -1:
        raise ValueError(f"No JSON object in model reply: {content[:200]}")

    data = json.loads(content[start:end + 1])

    sky = data.get("sky_condition", "") or ""
    if sky and sky not in SKY_CONDITIONS:
        app_logger.warning(f"AI returned unknown sky_condition {sky!r}; clearing")
        sky = ""

    return {
        "roof_open": bool(data.get("roof_open", False)),
        "roof_confidence": _confidence(data.get("roof_confidence")),
        "sky_condition": sky,
        "clouds_visible": bool(data.get("clouds_visible", False)),
        "sky_confidence": _confidence(data.get("sky_confidence")),
        "reasoning": str(data.get("reasoning", "")),
    }
