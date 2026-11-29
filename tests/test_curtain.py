"""Tests for VirtualCurtain, CurtainController feedback confirmation, 60x logical-clock schedules, and Curtain Agent."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient

from smart_home_energy.agents.orchestrator import run_household
from smart_home_energy.control.curtain_controller import CurtainController
from smart_home_energy.core.config import HemsSettings
from smart_home_energy.core.domain import TAIPEI, LogicalClock, encode, utcnow
from smart_home_energy.devices.curtain import service as curtain
from smart_home_energy.devices.curtain.domain import lift_100ths_to_percent, percent_to_lift_100ths
from smart_home_energy.devices.curtain.service import VirtualCurtain
from smart_home_energy.http_api.app import create_app
from smart_home_energy.storage.repository import Repository
from test_agent import FakeModel, action
from test_control import FakeTransport


class CurtainIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.repo = Repository(self.directory / "hems.db")
        self.hems = replace(HemsSettings.from_env(), database=str(self.directory / "hems.db"))
        self.real = utcnow()
        self.curtain_device = VirtualCurtain(Repository(self.directory / "curtain.db"), self.real)
        self.repo.save_device(self.curtain_device.state)
        self.transport = FakeTransport()
        self.controller = CurtainController(self.repo, self.transport)
        self.app = create_app(self.repo, self.hems, self.directory / "empty-dist")
        self.client = TestClient(self.app)

    def tearDown(self):
        self.temp.cleanup()

    def _deliver(self, at: datetime, settle_seconds: float = 0.0) -> None:
        self.controller.tick(at)
        while self.transport.sent:
            _, cmd = self.transport.sent.pop(0)
            res = self.curtain_device.handle(cmd, at)
            st = self.curtain_device.tick(at + timedelta(seconds=settle_seconds))
            self.transport.inbox.extend([("result", res), ("state", st)])
        self.controller.tick(at + timedelta(seconds=settle_seconds))

    def test_matter_lift_percent100ths_roundtrip(self):
        self.assertEqual(percent_to_lift_100ths(100), 0)
        self.assertEqual(percent_to_lift_100ths(0), 10000)
        self.assertEqual(percent_to_lift_100ths(50), 5000)
        self.assertEqual(lift_100ths_to_percent(0), 100.0)
        self.assertEqual(lift_100ths_to_percent(10000), 0.0)
        self.assertEqual(lift_100ths_to_percent(4000), 60.0)

    def test_durable_requests_controller_feedback_and_stop_during_transition(self):
        # 1. Submit curtain_position via /api/requests and confirm via VirtualCurtain feedback
        r1 = self.client.post(
            "/api/requests",
            json={
                "request_id": "curtain-pos-1",
                "kind": "curtain_position",
                "payload": {"device_id": "curtain-1", "position": 60, "duration_seconds": 2.0},
            },
        )
        self.assertEqual(r1.status_code, 202)
        self._deliver(self.real, settle_seconds=2.5)
        req1 = self.client.get("/api/requests/curtain-pos-1").json()
        self.assertEqual(req1["status"], "done")
        self.assertEqual(req1["action"]["status"], "confirmed")
        self.assertEqual(self.client.get("/api/curtain/status").json()["position"], 60.0)

        # 2. Mid-transition stop supersedes moving command cleanly
        t1 = self.real + timedelta(seconds=3)
        self.assertEqual(
            self.client.post(
                "/api/requests",
                json={
                    "request_id": "curtain-move-long",
                    "kind": "curtain_position",
                    "payload": {"device_id": "curtain-1", "position": 100, "duration_seconds": 4.0},
                },
            ).status_code,
            202,
        )
        self.controller.tick(t1)
        _, cmd_move = self.transport.sent.pop(0)
        res_move = self.curtain_device.handle(cmd_move, t1)
        mid_state = self.curtain_device.tick(t1 + timedelta(seconds=2))
        self.assertTrue(mid_state.transitioning)
        self.assertAlmostEqual(mid_state.position, 80.0, delta=0.5)
        self.transport.inbox.extend([("result", res_move), ("state", mid_state)])
        self.controller.tick(t1 + timedelta(seconds=2))

        self.assertEqual(
            self.client.post(
                "/api/requests",
                json={"request_id": "curtain-stop-mid", "kind": "curtain_stop", "payload": {"device_id": "curtain-1"}},
            ).status_code,
            202,
        )
        self._deliver(t1 + timedelta(seconds=2.5), settle_seconds=0.0)
        self.assertEqual(self.client.get("/api/requests/curtain-move-long").json()["action"]["status"], "superseded")
        self.assertEqual(self.client.get("/api/requests/curtain-stop-mid").json()["action"]["status"], "confirmed")
        self.assertEqual(self.repo.device("curtain-1")["status"], "stopped")

        # 3. Schedule create / toggle / delete via /api/requests
        t2 = self.real + timedelta(seconds=6)
        self.assertEqual(
            self.client.post(
                "/api/requests",
                json={
                    "request_id": "curtain-sched-create",
                    "kind": "curtain_schedule_create",
                    "payload": {"device_id": "curtain-1", "time": "07:30", "position": 100, "enabled": True},
                },
            ).status_code,
            202,
        )
        self.controller.tick(t2)
        schedules = self.client.get("/api/curtain/schedules").json()
        self.assertEqual(len(schedules), 1)
        sched_id = schedules[0]["id"]

        self.assertEqual(
            self.client.post(
                "/api/requests",
                json={
                    "request_id": "curtain-sched-toggle",
                    "kind": "curtain_schedule_toggle",
                    "payload": {"device_id": "curtain-1", "schedule_id": sched_id, "enabled": False},
                },
            ).status_code,
            202,
        )
        self.controller.tick(t2 + timedelta(seconds=1))
        self.assertFalse(self.client.get("/api/curtain/schedules").json()[0]["enabled"])

        self.assertEqual(
            self.client.post(
                "/api/requests",
                json={
                    "request_id": "curtain-sched-delete",
                    "kind": "curtain_schedule_delete",
                    "payload": {"device_id": "curtain-1", "schedule_id": sched_id},
                },
            ).status_code,
            202,
        )
        self.controller.tick(t2 + timedelta(seconds=2))
        self.assertEqual(self.client.get("/api/curtain/schedules").json(), [])

        # 4. Verify durable operation logs in /api/diagnostics
        diag = self.client.get("/api/diagnostics").json()
        audit_kinds = {row["kind"] for row in diag["audit"]}
        self.assertTrue(
            {
                "curtain_command_dispatched",
                "curtain_schedule_created",
                "curtain_schedule_toggled",
                "curtain_schedule_deleted",
            }
            <= audit_kinds
        )

    def test_60x_demo_clock_triggers_curtain_schedule_once_per_logical_day(self):
        base = datetime(2026, 11, 28, 6, 58, 0, tzinfo=TAIPEI)
        clock = LogicalClock(clock_id="demo-60x", real_base=base, logical_base=base, speed=60.0)
        self.repo.set_meta("clock", encode(clock))
        self.curtain_device = VirtualCurtain(Repository(self.directory / "curtain60.db"), base)
        self.repo.save_device(self.curtain_device.state)

        # Schedule 07:00 -> 100% open
        curtain.create_schedule_entry("07:00", 100.0, enabled=True, repo=self.repo, source="test", real=base)
        self.assertEqual(curtain.get_status(repo=self.repo)["position"], 0.0)

        # Tick 1 at base (06:58 logical) -> establishes baseline
        self._deliver(base)
        self.assertEqual(curtain.get_status(repo=self.repo)["target"], 0.0)

        # Tick 2 at base + 1 real second -> 06:59 logical, still before 07:00
        self._deliver(base + timedelta(seconds=1))
        self.assertEqual(curtain.get_status(repo=self.repo)["target"], 0.0)

        # Tick 3 at base + 2.5 real seconds -> 07:00:30 logical (crossed 07:00 under 60x speed!)
        self._deliver(base + timedelta(seconds=2.5), settle_seconds=2.5)
        self.assertEqual(curtain.get_status(repo=self.repo)["position"], 100.0)

        audits = [row for row in self.repo.records("audit", 50) if row["kind"] == "curtain_schedule_triggered"]
        self.assertEqual(len(audits), 1)
        payload = json.loads(audits[0]["data"])
        self.assertEqual(payload["time"], "07:00")
        self.assertEqual(payload["clock_speed"], 60.0)

        # Switching clock_id resets baseline without misfiring
        clock2 = LogicalClock(clock_id="demo-1x", real_base=base + timedelta(seconds=10), logical_base=base + timedelta(hours=25), speed=1.0)
        self.repo.set_meta("clock", encode(clock2))
        self.controller.tick(base + timedelta(seconds=10))
        resets = [row for row in self.repo.records("audit", 50) if row["kind"] == "curtain_scheduler_clock_reset"]
        self.assertEqual(len(resets), 1)

    def test_main_agent_delegates_curtain_schedule_create_disable_and_delete_with_llm(self):
        self.repo.event("household:c-sched-1", None, {"root_id": "c-sched-1", "text": "每天早上 07:00 打開窗簾"})
        replies_create = [
            action("get_home_state"),
            action("delegate_tasks", requests=[{"device_id": "curtain-1", "text": "每天早上 07:00 打開窗簾"}]),
            action("schedule_curtain", device_id="curtain-1", time="07:00", position=100, enabled=True),
        ]
        run1 = asyncio.run(run_household(self.repo, self.repo.claim_event(), self.hems, [FakeModel(replies_create)]))
        self.assertEqual(run1.status, "completed")
        scheds = curtain.list_schedules_data(self.repo)
        self.assertEqual(len(scheds), 1)
        self.assertTrue(scheds[0]["enabled"])

        self.repo.event("household:c-sched-2", None, {"root_id": "c-sched-2", "text": "停用 07:00 的窗簾排程"})
        replies_disable = [
            action("get_home_state"),
            action("delegate_tasks", requests=[{"device_id": "curtain-1", "text": "停用 07:00 的窗簾排程"}]),
            action("set_curtain_schedule_enabled", device_id="curtain-1", time="07:00", enabled=False),
        ]
        run2 = asyncio.run(run_household(self.repo, self.repo.claim_event(), self.hems, [FakeModel(replies_disable)]))
        self.assertEqual(run2.status, "completed")
        self.assertIn("停用", run2.message)
        self.assertFalse(curtain.list_schedules_data(self.repo)[0]["enabled"])

        self.repo.event("household:c-sched-3", None, {"root_id": "c-sched-3", "text": "刪除 07:00 的窗簾排程"})
        replies_delete = [
            action("get_home_state"),
            action("delegate_tasks", requests=[{"device_id": "curtain-1", "text": "刪除 07:00 的窗簾排程"}]),
            action("delete_curtain_schedule", device_id="curtain-1", time="07:00"),
        ]
        run3 = asyncio.run(run_household(self.repo, self.repo.claim_event(), self.hems, [FakeModel(replies_delete)]))
        self.assertEqual(run3.status, "completed")
        self.assertIn("刪除", run3.message)
        self.assertEqual(curtain.list_schedules_data(self.repo), [])

        manifest = self.client.get("/api/mcp/manifest").json()
        curtain_tool_names = {t["name"] for t in manifest["tools_by_role"]["Curtain Agent"]}
        self.assertTrue(
            {"get_curtain_context", "set_curtain_position", "stop_curtain_movement", "schedule_curtain", "delete_curtain_schedule", "set_curtain_schedule_enabled"}
            <= curtain_tool_names
        )

    def test_deterministic_curtain_agent_supports_schedule_disable_enable_and_delete(self):
        self.repo.event("household:det-1", None, {"root_id": "det-1", "text": "設定窗簾每天 08:30 半開排程"})
        r1 = asyncio.run(run_household(self.repo, self.repo.claim_event(), self.hems, providers=[]))
        self.assertEqual(r1.status, "completed")
        self.assertEqual(len(curtain.list_schedules_data(self.repo)), 1)

        self.repo.event("household:det-2", None, {"root_id": "det-2", "text": "停用 08:30 窗簾排程"})
        r2 = asyncio.run(run_household(self.repo, self.repo.claim_event(), self.hems, providers=[]))
        self.assertEqual(r2.status, "completed")
        self.assertFalse(curtain.list_schedules_data(self.repo)[0]["enabled"])

        self.repo.event("household:det-3", None, {"root_id": "det-3", "text": "啟用 08:30 窗簾排程"})
        r3 = asyncio.run(run_household(self.repo, self.repo.claim_event(), self.hems, providers=[]))
        self.assertEqual(r3.status, "completed")
        self.assertTrue(curtain.list_schedules_data(self.repo)[0]["enabled"])

        self.repo.event("household:det-4", None, {"root_id": "det-4", "text": "刪除 08:30 窗簾排程"})
        r4 = asyncio.run(run_household(self.repo, self.repo.claim_event(), self.hems, providers=[]))
        self.assertEqual(r4.status, "completed")
        self.assertEqual(curtain.list_schedules_data(self.repo), [])

    def test_mixed_curtain_and_light_request_is_not_hijacked_by_light_only_shortcut(self):
        from smart_home_energy.agents.specialists.light_agent import is_explicit_light_only_request

        text = "裡面太暗了開一點窗簾，順便把客廳燈打開調到 60%"
        self.assertFalse(is_explicit_light_only_request(text))
        self.assertFalse(is_explicit_light_only_request("打開電視並把客廳燈調到 50%"))
        self.assertTrue(is_explicit_light_only_request("把客廳燈打開調到 60%"))


if __name__ == "__main__":
    unittest.main()
