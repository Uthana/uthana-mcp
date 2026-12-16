"""Coverage for exposed rigging options: front_facing, include_fingers, rerig_target."""

import asyncio
import json

import httpx
import pytest
from fakes import FakeAPI
from PIL import Image

from uthana_mcp import operations
from uthana_mcp.api import UthanaAPI
from uthana_mcp.billing import receipt_billing
from uthana_mcp.errors import APIError
from uthana_mcp.operations import Operations


def make_inputs(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    selected = inputs / "rig.fbx"
    selected.write_bytes(b"offline fixture")
    return inputs, selected


async def test_rigging_options_reach_the_api(tmp_path):
    inputs, selected = make_inputs(tmp_path)
    api = FakeAPI()
    ops = Operations(api, tmp_path / "state", inputs)
    await ops.upload_character(
        "upload-options",
        str(selected),
        "Rig",
        auto_rig=True,
        front_facing=False,
        include_fingers=False,
        rerig_target="r15",
    )
    call = next(args for name, args in api.calls if name == "upload_character")
    assert call["auto_rig"] is True
    assert call["front_facing"] is False
    assert call["include_fingers"] is False
    assert call["rerig_target"] == "r15"


async def test_default_options_reach_the_api_unchanged(tmp_path):
    inputs, selected = make_inputs(tmp_path)
    api = FakeAPI()
    ops = Operations(api, tmp_path / "state", inputs)
    await ops.upload_character("upload-defaults", str(selected), "Rig")
    call = next(args for name, args in api.calls if name == "upload_character")
    assert call["front_facing"] is True
    assert call["include_fingers"] is True
    assert call["rerig_target"] is None


async def test_invalid_rerig_target_rejected_before_upload(tmp_path):
    inputs, selected = make_inputs(tmp_path)
    api = FakeAPI()
    ops = Operations(api, tmp_path / "state", inputs)
    with pytest.raises(ValueError, match="rerig_target"):
        await ops.upload_character("upload-bad-target", str(selected), "Rig", rerig_target="r6")
    assert not any(name == "upload_character" for name, _ in api.calls)


async def test_pre_expansion_receipt_replays_with_explicit_defaults(tmp_path):
    """A receipt recorded before these options existed must replay when the
    caller now passes the explicit defaults, and must reject changed options."""
    inputs, selected = make_inputs(tmp_path)
    api = FakeAPI()
    ops = Operations(api, tmp_path / "state", inputs)
    original = await ops.upload_character("upload-legacy", str(selected), "Rig")

    restarted = Operations(api, tmp_path / "state", inputs)
    replay = await restarted.upload_character(
        "upload-legacy", str(selected), "Rig", auto_rig=False, front_facing=True, include_fingers=True
    )
    assert replay["replayed"] and replay["character_id"] == original["character_id"]
    assert sum(name == "upload_character" for name, _ in api.calls) == 1

    with pytest.raises(ValueError):
        await restarted.upload_character("upload-legacy", str(selected), "Rig", rerig_target="ue5")


async def test_rerig_target_forwarded_in_mutation(tmp_path):
    inputs, selected = make_inputs(tmp_path)
    bodies = []

    def respond(request):
        # The upload is a multipart form; keep the raw bytes for inspection.
        bodies.append(request.content.decode("latin-1"))
        return httpx.Response(
            200,
            json={"data": {"create_character": {"character": {"id": "character9"}, "message": ""}}},
        )

    api = UthanaAPI("fake", transport=httpx.MockTransport(respond))
    try:
        ops = Operations(api, tmp_path / "state", inputs)
        await ops.upload_character("upload-wire", str(selected), "Rig", rerig_target="ue5")
    finally:
        await api.close()
    payload = "".join(bodies)
    assert "ue5" in payload
    assert "include_fingers" in payload or "includeFingers" in payload


def test_rerig_billing_policy():
    # Converting an already-rigged character is not charged by the backend.
    rerig = receipt_billing("upload_character", {"auto_rig": False, "rerig_target": "r15"})
    assert rerig["model"] is None and rerig["cost_status"] == "free_by_policy"
    # Choosing a target during initial auto-rig stays a single auto-rig charge.
    both = receipt_billing("upload_character", {"auto_rig": True, "rerig_target": "ue5"})
    assert both["model"] == "autorig" and both["cost_status"] == "unmeasured"
    # A plain rigged upload remains free.
    plain = receipt_billing("upload_character", {"auto_rig": False})
    assert plain["cost_status"] == "free_by_policy" and plain["model"] is None


@pytest.mark.parametrize("limit_mib", [30, 50])
async def test_character_upload_obeys_current_org_limit(tmp_path, limit_mib):
    class OrganizationAPI(FakeAPI):
        async def upload_limit(self, category: str) -> int | None:
            assert category == "character_mesh"
            return limit_mib * 1024 * 1024

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    selected = inputs / "big.glb"
    with selected.open("wb") as file:
        file.truncate(30 * 1024 * 1024 + 1)
    api = OrganizationAPI()
    ops = Operations(api, tmp_path / "state", inputs)
    if limit_mib == 30:
        with pytest.raises(ValueError, match="30 MiB"):
            await ops.upload_character("upload", str(selected), "Rig")
        assert not api.calls
    else:
        await ops.upload_character("upload", str(selected), "Rig")
        assert any(name == "upload_character" for name, _ in api.calls)


@pytest.mark.parametrize("image", [False, True])
async def test_completed_upload_replays_when_policy_changes_during_lookup(tmp_path, image):
    source = tmp_path / ("selected.png" if image else "selected.glb")
    if image:
        Image.new("RGB", (8, 8)).save(source)
    else:
        source.write_bytes(b"character")
    waiting = asyncio.Event()
    release = asyncio.Event()

    class ChangingPolicyAPI(FakeAPI):
        async def upload_limit(self, category):
            if waiting.is_set():
                return None
            waiting.set()
            await release.wait()
            return 1

    api = ChangingPolicyAPI()
    ops = Operations(api, tmp_path / "state", tmp_path)
    upload = ops.create_character_from_image if image else ops.upload_character
    pending = asyncio.create_task(upload("shared", str(source), "Rig"))
    try:
        await asyncio.wait_for(waiting.wait(), timeout=1)
        await upload("shared", str(source), "Rig")
    finally:
        release.set()
    assert (await pending)["replayed"]


async def test_pending_character_upload_checks_changed_arguments_first(tmp_path):
    source = tmp_path / "selected.glb"
    source.write_bytes(b"character")
    started = asyncio.Event()
    release = asyncio.Event()

    class PendingUploadAPI(FakeAPI):
        async def upload_character(self, *args):
            started.set()
            await release.wait()
            return await super().upload_character(*args)

    api = PendingUploadAPI()
    ops = Operations(api, tmp_path / "state", tmp_path)
    pending = asyncio.create_task(ops.upload_character("shared", str(source), "Rig"))
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        with pytest.raises(ValueError, match="different arguments"):
            await ops.upload_character("shared", str(source), "Another Rig")
    finally:
        release.set()
        await pending


@pytest.mark.parametrize("policy_unavailable", [False, True])
async def test_retryable_receipt_checks_size_after_claim(tmp_path, monkeypatch, policy_unavailable):
    source = tmp_path / "selected.glb"
    with source.open("wb") as handle:
        handle.truncate(30 * 1024 * 1024 + 1)
    started = asyncio.Event()
    release = asyncio.Event()

    class ChangingPolicyAPI(FakeAPI):
        async def upload_limit(self, category):
            if not started.is_set():
                return 50 * 1024 * 1024
            return None if policy_unavailable else 1

        async def upload_character(self, *args):
            assert not started.is_set()
            started.set()
            await release.wait()
            return await super().upload_character(*args)

    api = ChangingPolicyAPI()
    ops = Operations(api, tmp_path / "state", tmp_path)
    pending = asyncio.create_task(ops.upload_character("shared", str(source), "Rig"))
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        read_input = ops.read_input

        def read_after_rejection(*args):
            snapshot = read_input(*args)
            with ops.store.connect() as db:
                db.execute("UPDATE requests SET state='rejected' WHERE id='shared'")
            return snapshot

        monkeypatch.setattr(ops, "read_input", read_after_rejection)
        with pytest.raises(ValueError, match="rejected while this call was in progress"):
            await ops.upload_character("shared", str(source), "Rig")
        monkeypatch.setattr(ops, "read_input", read_input)
        expected = (
            "Retry the original file later with the same request ID" if policy_unavailable else "current upload limit"
        )
        with pytest.raises(APIError, match=expected):
            await ops.upload_character("shared", str(source), "Rig")
        receipt = ops.recover_request("shared")
        assert receipt["state"] == "rejected"
        if policy_unavailable:
            assert expected in receipt["next_action"]
            assert "new request ID for a smaller file" in receipt["next_action"]
    finally:
        release.set()
        await pending


async def test_image_character_include_fingers_choice(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    selected = inputs / "ref.png"
    Image.new("RGB", (64, 64)).save(selected)
    api = FakeAPI()
    ops = Operations(api, tmp_path / "state", inputs)
    await ops.create_character_from_image("image-no-fingers", str(selected), "Snapshot", include_fingers=False)
    call = next(args for name, args in api.calls if name == "finalize_image")
    assert call["include_fingers"] is False

    # A pre-expansion receipt replays with explicit default fingers and rejects a change.
    await ops.create_character_from_image("image-default", str(selected), "Snapshot")
    replay = await ops.create_character_from_image("image-default", str(selected), "Snapshot", include_fingers=True)
    assert replay["replayed"]
    with pytest.raises(ValueError):
        await ops.create_character_from_image("image-default", str(selected), "Snapshot", include_fingers=False)


async def test_schema_documents_every_rigging_option():
    from uthana_mcp.server import create_server

    server = create_server()
    tools = {tool.name: tool for tool in await server.list_tools()}
    properties = tools["upload_character"].inputSchema["properties"]
    for field in ("front_facing", "include_fingers", "rerig_target"):
        assert properties[field].get("description"), field
    rerig = json.dumps(properties["rerig_target"])
    assert "r15" in rerig and "ue5" in rerig
    image = tools["create_character_from_image"].inputSchema["properties"]
    assert image["include_fingers"].get("description")
    assert image["include_fingers"].get("default") is True


@pytest.mark.parametrize("policy", ["missing", "error", "timeout", "available"])
async def test_large_character_image_requires_available_policy(tmp_path, monkeypatch, policy):
    monkeypatch.setattr(operations, "UPLOAD_POLICY_TIMEOUT_SECONDS", 0.01)
    source = tmp_path / "reference.png"
    Image.new("RGB", (8, 8)).save(source)
    with source.open("r+b") as image_file:
        image_file.truncate(16 * 1024 * 1024 + 1)

    class OrganizationAPI(FakeAPI):
        async def upload_limit(self, category: str) -> int | None:
            assert category == "character_image"
            if policy == "available":
                return 20 * 1024 * 1024
            if policy == "missing":
                return None
            if policy == "timeout":
                await asyncio.Event().wait()
            raise APIError("Policy lookup unavailable")

    api = OrganizationAPI()
    ops = Operations(api, tmp_path / "state", tmp_path)
    if policy == "available":
        result = await ops.create_character_from_image("upload-reference", str(source), "Rig")
        assert result["character_id"] == "imagechar1"
    else:
        with pytest.raises(ValueError, match="organization limit is unavailable.*temporary 16 MiB"):
            await ops.create_character_from_image("upload-reference", str(source), "Rig")
        assert not api.calls


def test_upload_precheck_reports_the_exact_fractional_mib_limit(tmp_path):
    source = tmp_path / "character.glb"
    limit = 3 * 1024 * 1024 // 2
    with source.open("wb") as file:
        file.truncate(limit + 1)
    ops = Operations(FakeAPI(), tmp_path / "state", tmp_path)
    with pytest.raises(ValueError, match="1,572,864 bytes"):
        ops.read_input(str(source), {".glb"}, limit)


async def test_cancelling_as_policy_lookup_completes_does_not_claim_upload(tmp_path):
    source = tmp_path / "character.glb"
    source.write_bytes(b"glTF")

    class CancellingPolicyAPI(FakeAPI):
        async def upload_limit(self, category: str) -> int | None:
            asyncio.get_running_loop().call_soon(upload.cancel)
            await asyncio.sleep(0)
            return 50 * 1024 * 1024

    api = CancellingPolicyAPI()
    ops = Operations(api, tmp_path / "state", tmp_path)
    upload = asyncio.create_task(ops.upload_character("cancelled-upload", str(source), "Rig", auto_rig=True))
    with pytest.raises(asyncio.CancelledError):
        await upload
    assert not api.calls
    assert ops.recover_request("cancelled-upload")["state"] == "not_found"
