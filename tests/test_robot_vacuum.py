"""Unit and integration tests for robot vacuum device, controller, router, and energy metering."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from smart_home_energy.agents.specialists.robot_vacuum_agent import parse_robot_vacuum_command
from smart_home_energy.control.robot_vacuum_controller import RobotVacuumController
from smart_home_energy.core.config import HemsSettings
from smart_home_energy.devices.robot_vacuum.domain import (
    ROBOT_VACUUM_ID,
    RobotVacuumCommand,
)
from smart_home_energy.devices.robot_vacuum.service import (
    RETURN_SECONDS,
    VirtualRobotVacuum,
)
from smart_home_energy.http_api.app import create_app
from smart_home_energy.storage.repository import Repository


class _FakeTransport:
    def __init__(self):
        self.connected = True
        self.inbox: list[tuple[str, object]] = []
        self.published: list[tuple[str, object]] = []

    def drain(self):
        items = list(self.inbox)
        self.inbox.clear()
        return items

    def publish(self, kind: str, payload: object) -> bool:
        self.published.append((kind, payload))
        return True


class RobotVacuumTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.repo = Repository(self.base / "hems.sqlite3")
        self.dev_repo = Repository(self.base / "vacuum.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def _cmd(self, vacuum: VirtualRobotVacuum, now: datetime, operation: str, mode: str | None = None, action_id: str = "act-1"):
        return RobotVacuumCommand(
            command_id=f"cmd-{action_id}-{vacuum.state.state_version}",
            action_id=action_id,
            action="set",
            expected_boot=vacuum.state.boot_id,
            expected_state_version=vacuum.state.state_version,
            generation=vacuum.state.generation + 1,
            expires_at=now + timedelta(seconds=10),
            authorization_ref=f"request:{action_id}",
            operation=operation,
            mode=mode,
        )

    def test_dock_returns_and_auto_charges_and_low_battery_recovers(self):
        t = datetime(2026, 10, 18, 8, 0, 0, tzinfo=UTC)
        vacuum = VirtualRobotVacuum(self.dev_repo, real=t)

        # Start cleaning, then dock -> returning -> after RETURN_SECONDS -> charging
        res = vacuum.handle(self._cmd(vacuum, t, "start", action_id="start-1"), real=t)
        self.assertTrue(res.accepted)
        self.assertEqual(vacuum.state.status, "cleaning")

        t += timedelta(seconds=2)
        res = vacuum.handle(self._cmd(vacuum, t, "dock", action_id="dock-1"), real=t)
        self.assertTrue(res.accepted)
        self.assertEqual(vacuum.state.status, "returning")

        t += timedelta(seconds=RETURN_SECONDS - 1)
        st = vacuum.tick(real=t)
        self.assertEqual(st.status, "returning")

        t += timedelta(seconds=2)
        st = vacuum.tick(real=t)
        self.assertEqual(st.status, "charging")
        self.assertEqual(st.power_w, 3.0)
        self.assertTrue(st.dock_connected)

        # Low battery auto-return -> charging -> recovers >= 10% -> start accepted
        vacuum.state = replace(vacuum.state, status="cleaning", power=True, battery=5.1, dock_connected=False)
        t += timedelta(seconds=5)
        st = vacuum.tick(real=t)
        self.assertEqual(st.status, "returning")

        # Cannot start while battery < 10
        res_low = vacuum.handle(self._cmd(vacuum, t, "start", action_id="start-low"), real=t)
        self.assertFalse(res_low.accepted)

        # After RETURN_SECONDS transitions to charging
        t += timedelta(seconds=RETURN_SECONDS + 1)
        st = vacuum.tick(real=t)
        self.assertEqual(st.status, "charging")

        # Charge in 5-second steps until battery >= 10%
        for _ in range(15):
            t += timedelta(seconds=5)
            st = vacuum.tick(real=t)
            if st.battery >= 10.0:
                break
        self.assertGreaterEqual(vacuum.state.battery, 10.0)

        res_ok = vacuum.handle(self._cmd(vacuum, t, "start", action_id="start-ok"), real=t)
        self.assertTrue(res_ok.accepted)
        self.assertEqual(vacuum.state.status, "cleaning")

    def test_start_with_strong_mode_single_command(self):
        t = datetime(2026, 10, 18, 9, 0, 0, tzinfo=UTC)
        vacuum = VirtualRobotVacuum(self.dev_repo, real=t)
        res = vacuum.handle(self._cmd(vacuum, t, "start", mode="strong", action_id="start-strong"), real=t)
        self.assertTrue(res.accepted)
        self.assertEqual(vacuum.state.status, "cleaning")
        self.assertEqual(vacuum.state.mode, "strong")
        self.assertEqual(vacuum.state.power_w, 42.0)

    def test_controller_dispatches_confirms_and_handles_rejection(self):
        t = datetime(2026, 10, 18, 10, 0, 0, tzinfo=UTC)
        vacuum = VirtualRobotVacuum(self.dev_repo, real=t)
        transport = _FakeTransport()
        controller = RobotVacuumController(self.repo, transport)

        # Seed fresh state into controller repo
        transport.inbox.append(("state", vacuum.tick(real=t)))
        controller.tick(real=t)

        # Submit combined start + strong mode request
        self.repo.submit(
            "req-1",
            "set_robot_vacuum",
            {"device_id": ROBOT_VACUUM_ID, "action": "start", "mode": "strong", "source": "Robot Vacuum Agent"},
        )
        t += timedelta(seconds=1)
        controller.tick(real=t)
        self.assertEqual(len(transport.published), 1)
        kind, cmd = transport.published.pop(0)
        self.assertEqual(kind, "command")
        self.assertEqual(cmd.operation, "start")
        self.assertEqual(cmd.mode, "strong")

        # Device handles command and publishes result + new state
        result = vacuum.handle(cmd, real=t)
        self.assertTrue(result.accepted)
        t += timedelta(seconds=1)
        transport.inbox.append(("result", result))
        transport.inbox.append(("state", vacuum.tick(real=t)))
        controller.tick(real=t)

        req = self.repo.request("req-1")
        self.assertEqual(req["status"], "done")
        self.assertEqual(self.repo.device_action("req-1")["status"], "confirmed")

        # Rejection case: pause when already docked (simulate by lowering battery & trying start)
        vacuum.state = replace(vacuum.state, status="docked", power=False, battery=4.0, power_w=0.0, dock_connected=True)
        t += timedelta(seconds=1)
        transport.inbox.append(("state", vacuum.tick(real=t)))
        controller.tick(real=t)

        self.repo.submit(
            "req-2",
            "set_robot_vacuum",
            {"device_id": ROBOT_VACUUM_ID, "action": "start", "source": "api_compat"},
        )
        t += timedelta(seconds=1)
        controller.tick(real=t)
        _, cmd2 = transport.published.pop(0)
        result2 = vacuum.handle(cmd2, real=t)
        self.assertFalse(result2.accepted)
        transport.inbox.append(("result", result2))
        controller.tick(real=t + timedelta(seconds=1))

        req2 = self.repo.request("req-2")
        self.assertEqual(req2["status"], "error")
        self.assertEqual(self.repo.device_action("req-2")["status"], "rejected")

    def test_router_queues_request_without_mqtt(self):
        hems = replace(
            HemsSettings.from_env(),
            database=str(self.base / "hems.sqlite3"),
            device_database=str(self.base / "dev.sqlite3"),
        )
        client = TestClient(create_app(self.repo, hems))
        resp = client.post("/api/robot-vacuum/control", json={"action": "start", "value": "strong"})
        self.assertEqual(resp.status_code, 202)
        body = resp.json()
        self.assertEqual(body["status"], "queued")
        self.assertEqual(body["device_id"], ROBOT_VACUUM_ID)
        row = self.repo.request(body["request_id"])
        self.assertIsNotNone(row)
        self.assertEqual(row["kind"], "set_robot_vacuum")

    def test_energy_kwh_accumulates_into_device_energy(self):
        t = datetime(2026, 10, 18, 11, 0, 0, tzinfo=UTC)
        vacuum = VirtualRobotVacuum(self.dev_repo, real=t)
        res = vacuum.handle(self._cmd(vacuum, t, "start", mode="strong", action_id="e-1"), real=t)
        self.assertTrue(res.accepted)
        self.repo.save_device(vacuum.state)

        t += timedelta(seconds=30)
        st = vacuum.tick(real=t)
        self.assertGreater(st.energy_kwh, 0.0)
        self.repo.save_device(st)

        rows = [r for r in self.repo.records("device_energy", limit=50) if r["device_id"] == ROBOT_VACUUM_ID]
        self.assertTrue(rows)
        self.assertAlmostEqual(sum(r["energy_kwh"] for r in rows), st.energy_kwh, places=6)

    def test_parse_robot_vacuum_command_table(self):
        cases = [
            ("掃地機器人電量多少？", {"query_only": True}),
            ("充電好了嗎", {"query_only": True}),
            ("掃地機器人現在在做什麼", {"query_only": True}),
            ("幫我開始掃地", {"query_only": False, "action": "start"}),
            ("用強力模式開始掃地", {"query_only": False, "action": "start", "mode": "strong"}),
            ("讓掃地機器人回充電座", {"query_only": False, "action": "dock"}),
            ("先不要掃地", {"no_op": True}),
            ("開始掃地並馬上回充電座", {"conflict": True}),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_robot_vacuum_command(text, None), expected)


if __name__ == "__main__":
    unittest.main()
