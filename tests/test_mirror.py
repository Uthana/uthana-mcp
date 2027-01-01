"""Mirrored copies: charging, recovery, verification and the client request."""

import json

import httpx
import pytest
from fakes import FakeAPI, native
from uthana.graphql import q

from uthana_mcp.api import UthanaAPI
from uthana_mcp.billing import estimate_cost
from uthana_mcp.operations import Operations


async def test_mirror_keeps_source_and_replays_without_a_second_charge(tmp_path):
    api = FakeAPI()
    ops = Operations(api, tmp_path)
    result = await ops.mirror("mirror1", "motion1", "Left-handed swing")
    assert result["source_motion_id"] == "motion1" and result["motion_id"] == "mirrored1"
    assert result["mirrored"] is True and result["review_status"] == "unreviewed"
    assert result["verification_status"] == "verified_metadata"
    assert result["billing"]["model"] == "mirror-motion"
    assert result["billing"]["cost_status"] == "unmeasured" and result["billing"]["actual_cost_usd"] is None

    async def unavailable(motion_id):
        raise RuntimeError("Metadata unavailable")

    api.motion = unavailable
    restarted = Operations(api, tmp_path)
    replay = await restarted.mirror("mirror1", "motion1", "Left-handed swing")
    assert replay["replayed"] and replay["verification_status"] == "not_rechecked"
    assert restarted.recover_request("mirror1")["result"]["motion_id"] == "mirrored1"
    assert [name for name, _ in api.calls] == ["mirror"]
    with pytest.raises(ValueError, match="different arguments"):
        await restarted.mirror("mirror1", "motion1", "Another name")


async def test_mirror_reports_a_changed_length(tmp_path):
    api = FakeAPI()

    async def shortened(motion_id, name):
        api.motions["mirrored1"] = native("mirrored1", count=60)
        return {"motion_id": "mirrored1"}

    api.mirror = shortened
    result = await Operations(api, tmp_path).mirror("mirror1", "motion1")
    assert result["verification_status"] == "failed" and result["motion_id"] == "mirrored1"
    assert "timing" in result["verification_errors"][0]


@pytest.mark.parametrize(("motion_id", "name"), [("bad id", None), ("motion1", ""), ("motion1", "x" * 201)])
async def test_mirror_rejects_invalid_inputs_before_submission(tmp_path, motion_id, name):
    api = FakeAPI()
    with pytest.raises(ValueError):
        await Operations(api, tmp_path).mirror("mirror1", motion_id, name)
    assert not api.calls


@pytest.mark.parametrize("name", [None, "Left-handed swing"])
async def test_mirror_client_request(name):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"data": {"mirror_motion": {"motion": {"id": "mirrored1"}}}})

    api = UthanaAPI("synthetic", transport=httpx.MockTransport(handler))
    try:
        assert await api.mirror("motion1", name) == {"motion_id": "mirrored1"}
        payload = json.loads(calls[0].content)
        assert payload["query"] == q.MIRROR_MOTION
        assert payload["variables"] == {"motion_id": "motion1", "motion_name": name}
        assert calls[0].extensions["timeout"]["read"] == 360 and len(calls) == 1
    finally:
        await api.close()


def test_mirror_estimate_uses_the_backend_rate():
    rates = [{"model_key": "mirror-motion", "billing_unit": "second", "unit_price": "0.005"}]
    assert estimate_cost(rates, "mirror-motion", 4)["estimated_cost_usd"] == "0.0200"
