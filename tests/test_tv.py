"""Tests for VirtualTV, TVController feedback confirmation, superseding, freshness, and TV Agent sessions."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from smart_home_energy.agents.runtime import ProviderUnavailable, SharedBudget
from smart_home_energy.agents.specialists.tv_agent import TVTools, tv_session
from smart_home_energy.control.tv_controller import TVController
from smart_home_energy.core.config import HemsSettings
from smart_home_energy.core.domain import utcnow
from smart_home_energy.devices.tv.service import VirtualTV
from smart_home_energy.http_api.app import create_app
from smart_home_energy.storage.repository import Repository
from test_control import FakeTransport


@pytest.fixture
def isolated_tv(tmp_path):
    now = utcnow()
    repo = Repository(str(tmp_path / "hems.db"))
    hems = replace(HemsSettings.from_env(), database=str(tmp_path / "hems.db"))
    tv_device = VirtualTV(Repository(str(tmp_path / "tv.db")), now)
    repo.save_device(tv_device.state)
    transport = FakeTransport()
    controller = TVController(repo, transport)
    return repo, hems, tv_device, transport, controller, now


def _deliver_tv(controller: TVController, transport: FakeTransport, device: VirtualTV, now: datetime) -> None:
    controller.tick(now)
    while transport.sent:
        _, cmd = transport.sent.pop(0)
        res = device.handle(cmd, now)
        st = device.tick(now)
        transport.inbox.extend([("result", res), ("state", st)])
    controller.tick(now)


class FailingProvider:
    name = "failing-llm"

    async def complete(self, messages, timeout=None):
        raise ProviderUnavailable("模擬模型服務暫時不可用")


def test_tv_controller_processes_durable_requests_and_confirms_feedback(isolated_tv):
    repo, hems, tv_device, transport, controller, now = isolated_tv
    client = TestClient(create_app(repo=repo, hems=hems))

    res = client.post(
        "/api/requests",
        json={
            "request_id": "req-tv-1",
            "kind": "tv_control",
            "payload": {
                "device_id": "tv-1",
                "power": True,
                "input": "HDMI2",
                "volume": 42,
                "playback": "playing",
            },
        },
    )
    assert res.status_code == 202
    assert client.get("/api/requests/req-tv-1").json()["status"] == "pending"

    _deliver_tv(controller, transport, tv_device, now)

    req_info = client.get("/api/requests/req-tv-1").json()
    assert req_info["status"] == "done"
    assert req_info["action"]["status"] == "confirmed"
    assert "開啟電視" in req_info["result"]
    assert "HDMI2" in req_info["result"]

    saved_device = repo.device("tv-1")
    assert saved_device["power"] is True
    assert saved_device["input"] == "HDMI2"
    assert saved_device["volume"] == 42
    assert saved_device["muted"] is False
    assert saved_device["playback"] == "playing"

    commands = [json.loads(r["data"]) for r in repo.records("commands", 20)]
    tv_cmds = [c for c in commands if c.get("device_id") == "tv-1"]
    assert len(tv_cmds) == 1
    assert tv_cmds[0]["authorization_ref"] == "request:req-tv-1"

    # Mute and power-off confirmation
    assert client.post(
        "/api/requests",
        json={"request_id": "req-tv-2", "kind": "tv_control", "payload": {"device_id": "tv-1", "muted": True}},
    ).status_code == 202
    _deliver_tv(controller, transport, tv_device, now + timedelta(seconds=1))
    assert repo.device("tv-1")["muted"] is True

    assert client.post(
        "/api/requests",
        json={"request_id": "req-tv-3", "kind": "tv_control", "payload": {"device_id": "tv-1", "power": False}},
    ).status_code == 202
    _deliver_tv(controller, transport, tv_device, now + timedelta(seconds=2))
    assert repo.device("tv-1")["power"] is False
    assert repo.device("tv-1")["playback"] == "stopped"


def test_tv_control_request_validation_and_staleness_freshness(isolated_tv):
    repo, hems, tv_device, transport, controller, now = isolated_tv
    client = TestClient(create_app(repo=repo, hems=hems))

    empty = client.post(
        "/api/requests",
        json={"request_id": "req-empty", "kind": "tv_control", "payload": {"device_id": "tv-1"}},
    )
    assert empty.status_code == 422

    bad_vol = client.post(
        "/api/requests",
        json={"request_id": "req-bad-vol", "kind": "tv_control", "payload": {"device_id": "tv-1", "volume": 150}},
    )
    assert bad_vol.status_code == 422

    bad_hdmi = client.post(
        "/api/requests",
        json={"request_id": "req-bad-hdmi", "kind": "tv_control", "payload": {"device_id": "tv-1", "input": "HDMI9"}},
    )
    assert bad_hdmi.status_code == 422

    # Stale telemetry (>10s old) must report fresh=False in /api/home and be rejected by TVTools
    stale = replace(tv_device.state, observed_at=now - timedelta(seconds=30))
    repo.save_device(stale)
    assert client.get("/api/home").json()["devices"]["tv-1"]["fresh"] is False
    with pytest.raises(ValueError, match="沒有收到新鮮的電視狀態"):
        TVTools(repo, "stale-root", "開電視").control_tv(power=True)


def test_tv_session_deterministic_and_llm_fallback_queue_and_confirm(isolated_tv):
    repo, hems, tv_device, transport, controller, now = isolated_tv
    event = SimpleNamespace(event_id="evt-1", payload={"text": "打開電視切到 HDMI 3 並把音量調到 35"})
    budget = SharedBudget(hems, [])

    run = asyncio.run(tv_session(repo, event, budget, "parent-1", "root-1"))
    assert run["status"] == "completed"
    assert run["provider"] == "deterministic-tv-agent"
    assert "等待設備回報確認" in run["message"]

    _deliver_tv(controller, transport, tv_device, now)
    assert repo.device("tv-1")["power"] is True
    assert repo.device("tv-1")["input"] == "HDMI3"
    assert repo.device("tv-1")["volume"] == 35

    # LLM unavailable fallback enqueues and logs tool_logs
    event2 = SimpleNamespace(event_id="evt-2", payload={"text": "幫我靜音"})
    failing_budget = SharedBudget(hems, [FailingProvider()])
    run2 = asyncio.run(tv_session(repo, event2, failing_budget, "parent-2", "root-2"))
    assert run2["status"] == "completed"
    assert run2["provider"] == "deterministic-tv-fallback"
    _deliver_tv(controller, transport, tv_device, now + timedelta(seconds=1))
    assert repo.device("tv-1")["muted"] is True

    tool_logs = [json.loads(r["data"]) for r in repo.records("tool_logs", 20)]
    assert any(log.get("provider") == "deterministic-tv-fallback" and log.get("device_id") == "tv-1" for log in tool_logs)


def test_tv_tools_scope_auto_power_on_and_supersede(isolated_tv):
    repo, hems, tv_device, transport, controller, now = isolated_tv
    tools = TVTools(repo, "root-scope", "切換 HDMI 4")

    with pytest.raises(ValueError, match="只能控制 tv-1"):
        tools.control_tv(device_id="ac-1", power=True)

    result = tools.control_tv(input="HDMI4", volume=30)
    assert result["status"] == "pending"
    assert result["target"]["power"] is True
    assert result["target"]["input"] == "HDMI4"
    assert result["target"]["volume"] == 30

    # Newer manual request supersedes older queued request
    repo.submit("manual-override", "tv_control", {"device_id": "tv-1", "power": True, "volume": 15, "source": "ui"})
    _deliver_tv(controller, transport, tv_device, now)

    older = repo.device_action(result["request_id"])
    newer = repo.device_action("manual-override")
    assert older["status"] == "superseded"
    assert newer["status"] == "confirmed"
    assert repo.device("tv-1")["volume"] == 15


def test_compat_tv_router_enqueues_durable_request(isolated_tv):
    repo, hems, tv_device, transport, controller, now = isolated_tv
    client = TestClient(create_app(repo=repo, hems=hems))

    res = client.post("/api/tv/control", json={"power": True, "input": "HDMI2", "volume": 28})
    assert res.status_code == 202
    req_id = res.json()["request_id"]

    _deliver_tv(controller, transport, tv_device, now)
    assert repo.device("tv-1")["input"] == "HDMI2"
    assert repo.device("tv-1")["volume"] == 28
    assert client.get(f"/api/requests/{req_id}").json()["action"]["status"] == "confirmed"


def test_agui_tv_and_curtain_card_serialization():
    from smart_home_energy.http_api.agui import agui_event

    tv_frames = agui_event(
        {"kind": "tv_card", "tool_call_id": "tv:run-1", "device_id": "tv-1", "request_id": "req-tv", "summary": "已切換至 HDMI2"},
        "home",
        "run-1",
    )
    assert isinstance(tv_frames, list) and len(tv_frames) == 4
    assert tv_frames[0].tool_call_name == "render_tv_card"
    assert '"device_id":"tv-1"' in tv_frames[1].delta
    assert '"request_id":"req-tv"' in tv_frames[1].delta

    curtain_frames = agui_event(
        {"kind": "curtain_card", "tool_call_id": "curtain:run-1", "device_id": "curtain-1", "request_id": "req-curtain", "summary": "已開至 50%"},
        "home",
        "run-1",
    )
    assert isinstance(curtain_frames, list) and len(curtain_frames) == 4
    assert curtain_frames[0].tool_call_name == "render_curtain_card"
    assert '"device_id":"curtain-1"' in curtain_frames[1].delta
    assert '"request_id":"req-curtain"' in curtain_frames[1].delta
