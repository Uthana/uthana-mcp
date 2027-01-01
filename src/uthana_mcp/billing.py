"""Published-capability pricing policy; no separate API/MCP or agent-token fee."""

from decimal import Decimal, InvalidOperation

from .api import APIError
from .validation import number

PRICING_URL = "https://uthana.com/pricing"
# Public names -> backend rate keys.
# Rates themselves are fetched, never hardcoded here. Hidden backend SKUs are not public prices.
PUBLISHED_MODELS = {
    "text-to-motion-1.0": "text-to-motion",
    "text-to-motion-2.0": "text-to-motion-bucmd",
    "text-to-motion-3.0": "text-to-motion-3.0",
    "text-to-motion-3.0-lite": "text-to-motion-3.0-lite",
    "text-to-motion-3.0-mini": "text-to-motion-3.0-mini",
    # Library search copies the best library match and is billed per second of that clip.
    "library-search-1.0": "nearest-neighbor",
    "video-to-motion-2.0": "video-to-motion-2.0",
    "video-to-motion-2.1": "video-to-motion-2.1",
    "image-to-pose-1.0": "image-to-pose-1.0",
    "video-to-motion-3.0": "video-to-motion-3.0",
    "locomotion-1.0": "locomotion",
    "motion-edit-1.0": "motion-edit-1.0",
    "stitch-loop-2.0": "stitch-loop",
    "mirror-motion": "mirror-motion",
    "autorig": "autorig",
    "character-gen-1.0": "character-gen-1.0",
}


def estimate_cost(rates, model, quantity):
    if model not in PUBLISHED_MODELS:
        raise ValueError("model must be one of: " + ", ".join(PUBLISHED_MODELS))
    quantity = number(quantity, 0, 3600)
    if quantity == 0:
        raise ValueError("quantity must be positive")
    key = PUBLISHED_MODELS[model]
    expected_unit = {
        "autorig": "rig",
        "character-gen-1.0": "character",
        "motion-edit-1.0": "edit",
        "image-to-pose-1.0": "pose",
    }.get(model, "second")
    if expected_unit != "second" and quantity != int(quantity):
        raise ValueError("Rig, character, pose and edit quantities must be whole numbers")
    matches = [r for r in rates if r.get("model_key") == key] if isinstance(rates, list) else []
    if len(matches) != 1 or matches[0].get("billing_unit") != expected_unit:
        raise APIError("Published model rate is unavailable or ambiguous; do not assume zero")
    try:
        rate = Decimal(str(matches[0]["unit_price"]))
    except (KeyError, InvalidOperation):
        raise APIError("Invalid published model rate") from None
    if not rate.is_finite() or rate < 0:
        raise APIError("Invalid published model rate")
    return {
        "model": model,
        "quantity": quantity,
        "billing_unit": expected_unit,
        "unit_price_usd": str(rate),
        "estimated_cost_usd": str((rate * Decimal(str(quantity))).quantize(Decimal("0.0001"))),
        "actual_cost_usd": None,
        "status": "estimate",
        "api_mcp_fee_usd": "0",
        "agent_token_fee_usd": "0",
        "pricing_url": PRICING_URL,
        "rate_source": "configured Uthana environment: GraphQL payg_prices",
        "note": "Estimate for the supplied output quantity, not a measured debit. "
        "Reconcile any rate mismatch with the public pricing page; "
        "never invent a credits-to-USD conversion. Actual generated duration and account terms may differ.",
    }


def receipt_billing(operation, args):
    model = {
        "generate": args.get("model", "text-to-motion-3.0"),
        "generate_v2": "text-to-motion-2.0",
        "library_search": "library-search-1.0",
        "locomotion": "locomotion-1.0",
        "video": args.get("model"),
        "image_pose": "image-to-pose-1.0",
        "character_from_image": "character-gen-1.0",
        "character_from_prompt": "character-gen-1.0",
        # Text-to-image previews have no published price of their own; leave the charge unmeasured.
        "character_prompt_preview": None,
        "edit": "motion-edit-1.0",
        "loop": "stitch-loop-2.0",
        "stitch": "stitch-loop-2.0",
        "mirror": "mirror-motion",
    }.get(operation)
    # The backend charges auto-rig only when it builds a skeleton for an unrigged mesh. Choosing a
    # target skeleton adds nothing, and converting an already-rigged character (rerig_target without
    # auto_rig) is not charged. auto_rig=true on a file that already has a rig is not charged either,
    # but the MCP cannot tell in advance, so that cost stays unmeasured.
    if operation == "upload_character" and args.get("auto_rig") is True:
        model = "autorig"
    free = operation in {"trim", "save", "download", "robot_download", "preview", "character_download"} or (
        operation == "upload_character" and args.get("auto_rig") is not True
    )
    return {
        "api_mcp_fee_usd": "0",
        "agent_token_fee_usd": "0",
        "pricing_url": PRICING_URL,
        "model": model,
        "cost_status": "free_by_policy" if free else "unmeasured",
        "actual_cost_usd": "0" if free else None,
        "note": "Published capabilities retain their prices; unlisted platform operations are free. "
        "This does not remove backend access or legacy account limits.",
    }
