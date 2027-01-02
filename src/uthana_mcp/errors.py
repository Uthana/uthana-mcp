"""Redacted upstream errors with conservative submission outcomes."""

import asyncio
import re


class UnsubmittedCancellation(asyncio.CancelledError):
    """Cancellation before an upstream mutation could have been submitted."""


class APIError(RuntimeError):
    def __init__(
        self,
        message,
        *,
        category="provider_error",
        outcome="unknown",
        http_status=None,
        upstream_summary=None,
        job_id=None,
    ):
        super().__init__(message)
        self.category = category
        self.outcome = outcome
        self.http_status = http_status
        self.upstream_summary = upstream_summary
        self.job_id = job_id

    def details(self):
        return {
            "category": self.category,
            "outcome": self.outcome,
            "http_status": self.http_status,
            "message": str(self),
            "safe_to_resubmit": self.outcome == "rejected",
            **({"job_id": self.job_id} if self.job_id else {}),
            **({"upstream_summary": self.upstream_summary} if self.upstream_summary else {}),
        }


COMMON_REJECTIONS = {
    "JobLimitExceeded": (
        "rate_limit",
        "Uthana rejected this generation because its job limit is reached. Wait for existing jobs to complete before submitting again.",
    ),
    "LoginRequired": (
        "authentication",
        "Uthana rejected authentication. Check the API key for the configured Uthana environment.",
    ),
    "RoleRequired": ("permission", "Uthana rejected this request because the account lacks permission."),
    "UserAccessRequired": ("permission", "Uthana rejected access to the requested asset."),
    "RegionRestricted": ("region", "Uthana rejected this model for the account's region."),
    "InsufficientBalance": ("balance", "Uthana rejected this request because the account has insufficient balance."),
}


REJECTIONS = {
    **COMMON_REJECTIONS,
    "VideoTrimValidationError": ("video_trim", "Choose a nonempty clip range within the source video."),
    "VideoPreparationBusy": ("rate_limit", "Video preparation is busy. Try again shortly."),
}

POSE_REJECTIONS = {
    **COMMON_REJECTIONS,
    "PoseImageError": ("pose_input", "Check the image, motion name, character and request ID before submitting."),
}


CHARACTER_UPLOAD_PURPOSES = {
    "create_character": "character upload",
    "create_image_from_image": "character image upload",
}


READ_FAILURES = {
    "not_found": "Motion, character, or job not found. Verify the ID.",
    "authentication": "Uthana could not authenticate this read request. Check the API key for the configured Uthana environment.",
    "permission": "Uthana denied this read request. Check account and asset permissions.",
    "region": "Uthana denied this read request for the account's region.",
    "balance": "Uthana denied this read request because the account has insufficient balance.",
    "connection": "Could not retrieve Uthana data because the connection failed. Retry the read when available.",
    "rate_limit": "Uthana rate-limited this read request. Wait before retrying the read.",
    "http_error": "Uthana could not serve this read request. Retry the read when the service is available.",
    "graphql_error": "Uthana GraphQL request failed while reading data. No complete result was returned.",
}


def read_error(category="graphql_error", *, http_status=None):
    message = READ_FAILURES[category]
    if http_status is not None:
        message += f" HTTP {http_status}."
    return APIError(message, category=category, outcome="not_applicable", http_status=http_status)


def graphql_error(result, mutation_field=None, *, read_only=False, resource=None):
    errors = result.get("errors")
    rejections = POSE_REJECTIONS if mutation_field == "create_image_to_pose" and not read_only else REJECTIONS
    recognized = (
        isinstance(errors, list)
        and bool(errors)
        and all(
            isinstance(error, dict) and isinstance(error.get("type"), str) and error["type"] in rejections
            for error in errors
        )
    )
    if (
        mutation_field == "create_video_to_motion"
        and result.get("data") in (None, {}, {mutation_field: None})
        and isinstance(errors, list)
        and len(errors) == 1
        and isinstance(errors[0], dict)
        and errors[0].get("type") == "VideoLengthExceeded"
        and errors[0].get("path") == [mutation_field]
    ):
        details = errors[0].get("details")
        if isinstance(details, dict):
            values = [details.get(key) for key in ("duration_seconds", "source_fps", "max_seconds", "processing_fps")]
            if all(type(value) in (int, float) and 0 < value < 1e9 for value in values):
                duration, source_fps, maximum, processing_fps = values
                return APIError(
                    f"The selected clip is {duration:.3f} seconds at {source_fps:.3f} FPS. "
                    f"Choose a clip up to {maximum:.3f} seconds at {processing_fps:.3f} processing FPS "
                    "or shorten the source video.",
                    category="video_length",
                    outcome="rejected",
                )
    categories = {rejections[error["type"]][0] for error in errors} if recognized else set()
    category = next(iter(categories)) if len(categories) == 1 else "graphql_error"
    if read_only:
        rows = errors if isinstance(errors, list) else []
        data = result.get("data")
        missing = isinstance(data, dict) and resource in data and data[resource] is None

        def missing_error(error):
            if not isinstance(error, dict):
                return False
            kind = error.get("type")
            message = str(error.get("message", "")).lower().rstrip(".")
            if kind in {"NotFound", "ResourceNotFound", "InvalidJobId"}:
                return True
            if resource == "motion" and kind == "UserAccessRequired":
                return True
            # The job resolver currently dereferences None for an absent job.
            # Match its exact known signature and null job data, not arbitrary TypeErrors.
            return resource == "job" and kind == "TypeError" and message == "'nonetype' object is not subscriptable"

        if rows and missing and all(missing_error(error) for error in rows):
            return read_error("not_found")
        return read_error(category if category in READ_FAILURES else "graphql_error")
    data = result.get("data")
    no_success = data is None or isinstance(data, dict) and all(value is None for value in data.values())
    if mutation_field == "create_image_to_pose":
        no_success = (
            "data" in result
            and data in (None, {mutation_field: None})
            and recognized
            and all(isinstance(error.get("message"), str) and error["message"].strip() for error in errors)
        )
    purpose = CHARACTER_UPLOAD_PURPOSES.get(mutation_field)
    if purpose and data in (None, {}, {mutation_field: None}) and isinstance(errors, list) and len(errors) == 1:
        error = errors[0]
        # This resolver error is raised by the bounded read before storing or processing the upload.
        if (
            isinstance(error, dict)
            and error.get("type") == "ValueError"
            and error.get("path") == [mutation_field]
            and re.fullmatch(
                rf"File is too large for {purpose}(?: \([0-9,]+\.[0-9]{{2}} MiB\))?\."
                r" Upload a file of [0-9]+(?:\.[0-9]+)? MiB or less\.",
                str(error.get("message", "")),
                flags=re.IGNORECASE,
            )
        ):
            return APIError(
                "The file exceeds the organization's upload limit. Choose a smaller file.",
                category="character_file",
                outcome="rejected",
            )
    if mutation_field and no_success and recognized and all(error.get("path") == [mutation_field] for error in errors):
        rejection_category, message = rejections[errors[0]["type"]]
        return APIError(message, category=rejection_category, outcome="rejected")
    if mutation_field == "create_character" and category == "graphql_error":
        rows = errors if isinstance(errors, list) else []
        summary = "Character processing did not return a confirmed result."
        category = "character_processing"
        signatures = (
            (
                "no rig found in scene",
                "character_rig",
                "No skeleton was found. Check the file rig or auto-rig setting after reconciling this request.",
            ),
            (
                "essential joints missing",
                "character_rig",
                "The skeleton is missing required pelvis, shoulder, or hip joints. Check the character's joint mapping.",
            ),
            ("auto-rigging failed", "character_rig", "Auto-rigging failed. Check the character's geometry and pose."),
            (
                "maximum number of characters",
                "character_limit",
                "The account character allowance is exhausted. Check account usage.",
            ),
            (
                "provided file is too large",
                "character_file",
                "The character exceeds the service upload limit. Reduce the file size.",
            ),
        )
        for error in rows:
            message = str(error.get("message", "")).lower() if isinstance(error, dict) else ""
            for signature, safe_category, safe_summary in signatures:
                if signature in message:
                    category, summary = safe_category, safe_summary
                    break
        return APIError(
            summary + " Inspect list_characters by name and get_request_status before another upload. "
            "If no usable character is found, contact Uthana support with the request ID.",
            category=category,
            upstream_summary=summary,
        )
    if category != "graphql_error":
        return APIError(
            f"Uthana reported {category} errors; submission may have been accepted. "
            "Inspect the saved request; do not resubmit.",
            category=category,
        )
    return APIError(
        "Uthana GraphQL request failed; submission may have been accepted. Inspect the saved request.",
        category="graphql_error",
    )
