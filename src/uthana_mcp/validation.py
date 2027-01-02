"""Validation shared by the protocol and ordinary Python callers."""

import json
import math
import re
from typing import Literal, TypedDict, get_args

TAR = "cXi2eAP19XwQ"
UTHANA_DOMAIN = "uthana.com"
Ttm3Model = Literal["text-to-motion-3.0", "text-to-motion-3.0-lite", "text-to-motion-3.0-mini"]
TTM3_MODELS = get_args(Ttm3Model)
MIN_TTM3_DURATION_SECONDS = 4
MIN_LITE_MINI_DURATION_SECONDS = 5


def identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("Use an identifier of 1–128 letters, digits, underscores, or hyphens")
    return value


def text(value: str, maximum: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"Supply nonempty text of at most {maximum} characters")
    return value


def number(value, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Expected a finite number")
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"Expected a finite number from {minimum} to {maximum}")
    return value


def object_value(value):
    """GenericScalar values have appeared as dictionaries and JSON strings."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return value


def normalize_job(job: dict) -> dict:
    job_id = identifier(job.get("id"))
    status = job.get("status")
    if not isinstance(status, str):
        raise ValueError("Job response is missing its status")
    result = object_value(job.get("result"))
    next_action = None
    if status == "FAILED" and isinstance(result, dict) and result.get("code") == "invalid_input":
        message = result.get("exc")
        if message in (
            "No person detected. Choose an image with a visible person.",
            "Expected one pose frame. Upload a single still image.",
            "Could not reconstruct one pose. Choose a clearer image.",
        ):
            next_action = f"{message} Submit the replacement image with a new request ID."
    # Unwrap only known job envelopes; never mistake arbitrary nested character IDs for motions.
    warnings = []
    for depth in range(5):
        if not isinstance(result, dict):
            break
        warning = result.get("warning")
        if isinstance(warning, str) and warning.strip() and warning not in warnings:
            warnings.append(warning)
        if depth == 4 or "result" not in result:
            break
        result = object_value(result["result"])
    motion_id = None
    if isinstance(result, dict):
        motion_id = result.get("motion_id") or result.get("id")
    if motion_id is not None:
        motion_id = identifier(motion_id)
    terminal = status in {"FINISHED", "FAILED", "CANCELLED", "CANCELED"}
    state = "pending"
    if status in {"FAILED", "CANCELLED", "CANCELED"}:
        state = "failed"
    elif status == "FINISHED":
        state = "complete" if motion_id else "unresolved"
        if not motion_id:
            next_action = "Inspect the existing job; do not regenerate"
    return {
        "job_id": job_id,
        "provider_status": status,
        "state": state,
        "motion_id": motion_id,
        **({"warning": "\n".join(warnings)} if state == "complete" and warnings else {}),
        "terminal": terminal,
        "poll_after_seconds": None if terminal else 15,
        "credits_used": None,
        "next_action": next_action,
    }


class AssetRecord(TypedDict):
    id: str
    name: str | None
    org_id: str
    deleted: str | None


def asset_record(row: object) -> AssetRecord:
    """Normalize a character or motion record returned by a read or lifecycle mutation."""
    if not isinstance(row, dict):
        raise ValueError("Expected a character or motion record")
    name, deleted = row.get("name"), row.get("deleted")
    if not (name is None or isinstance(name, str)) or not (deleted is None or isinstance(deleted, str)):
        raise ValueError("Character or motion record has an invalid name or deletion time")
    return {"id": identifier(row.get("id")), "name": name, "org_id": identifier(row.get("org_id")), "deleted": deleted}


def motion_metadata(motion: dict) -> dict:
    motion_id = identifier(motion.get("id"))
    bundles = [a for a in motion.get("assets", []) if a.get("type") == "bundle" and a.get("uid") == motion_id]
    if len(bundles) != 1:
        raise ValueError("Expected one authoritative native motion bundle")
    bundle = bundles[0]
    metadata = object_value(bundle.get("metadata"))
    if not isinstance(metadata, dict):
        raise ValueError("Native motion bundle metadata is missing")
    fps = number(metadata.get("fps"), 1, 1000)
    count = metadata.get("frame_count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("Native bundle frame_count is missing or invalid")
    duration = count / fps
    reported = metadata.get("duration")
    if reported is not None and not math.isclose(number(reported, 0, 1e9), duration, abs_tol=1e-6):
        raise ValueError("Native bundle duration disagrees with frame_count / fps")
    digest = bundle.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError("Native bundle SHA-256 is missing or invalid")
    return {
        "motion_id": motion_id,
        "name": motion.get("name"),
        "bundle_id": identifier(bundle.get("id")),
        "bundle_sha256": digest,
        "fps": fps,
        "frame_count": count,
        "duration_seconds": duration,
        "last_sample_seconds": (count - 1) / fps,
        "duration_basis": "native bundle frame_count / fps; native trim includes its last selected frame",
    }
