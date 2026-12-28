"""Unit and integration tests for smart fan natural-mode confirmation and energy metering."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from smart_home_energy.control.fan_controller import FanController
from smart_home_energy.devices.fan.domain import FAN_ID, FanCommand
from smart_home_energy.devices.fan.service import VirtualFan, parse_fan_command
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


class FanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.repo = Repository(self.base / "hems.sqlite3")
        self.dev_repo = Repository(self.base / "fan.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_natural_mode_speed_change_confirms_without_timeout(self):
        t = datetime(2026, 10, 18, 12, 0, 0, tzinfo=UTC)
        fan = VirtualFan(self.dev_repo, real=t)
        transport = _FakeTransport()
        controller = FanController(self.repo, transport)

        # Put fan into natural mode first
        cmd_nat = FanCommand(
            command_id="cmd-nat",
            action_id="init-nat",
            action="set",
            expected_boot=fan.state.boot_id,
            expected_state_version=fan.state.state_version,
            generation=1,
            expires_at=t + timedelta(seconds=10),
            authorization_ref="request:init-nat",
            power=True,
            mode="natural",
        )
        self.assertTrue(fan.handle(cmd_nat, real=t).accepted)
        transport.inbox.append(("state", fan.tick(real=t)))
        controller.tick(real=t)
        self.assertEqual(self.repo.device(FAN_ID)["mode"], "natural")

        # User sends speed=5 while in natural mode (no explicit mode) -> should switch to normal and confirm
        self.repo.submit("req-speed-5", "set_fan", {"device_id": FAN_ID, "speed": 5})
        t += timedelta(seconds=1)
        controller.tick(real=t)
        self.assertEqual(len(transport.published), 1)
        _, cmd = transport.published.pop(0)
        self.assertEqual(cmd.mode, "normal")
        self.assertEqual(cmd.speed, 5)

        res = fan.handle(cmd, real=t)
        self.assertTrue(res.accepted)
        t += timedelta(seconds=1)
        transport.inbox.append(("result", res))
        transport.inbox.append(("state", fan.tick(real=t)))
        controller.tick(real=t)

        req = self.repo.request("req-speed-5")
        self.assertEqual(req["status"], "done")
        self.assertEqual(self.repo.device_action("req-speed-5")["status"], "confirmed")

        # User explicitly requests natural mode with speed=4 -> check_speed is False, confirms without timeout
        self.repo.submit("req-nat-4", "set_fan", {"device_id": FAN_ID, "mode": "natural", "speed": 4})
        t += timedelta(seconds=1)
        controller.tick(real=t)
        _, cmd2 = transport.published.pop(0)
        res2 = fan.handle(cmd2, real=t)
        self.assertTrue(res2.accepted)
        t += timedelta(seconds=1)
        transport.inbox.append(("result", res2))
        transport.inbox.append(("state", fan.tick(real=t)))
        controller.tick(real=t)

        req2 = self.repo.request("req-nat-4")
        self.assertEqual(req2["status"], "done")
        self.assertEqual(self.repo.device_action("req-nat-4")["status"], "confirmed")

    def test_fan_energy_kwh_accumulates_into_device_energy(self):
        t = datetime(2026, 10, 18, 13, 0, 0, tzinfo=UTC)
        fan = VirtualFan(self.dev_repo, real=t)
        cmd = FanCommand(
            command_id="cmd-on",
            action_id="on-1",
            action="set",
            expected_boot=fan.state.boot_id,
            expected_state_version=fan.state.state_version,
            generation=1,
            expires_at=t + timedelta(seconds=10),
            authorization_ref="request:on-1",
            power=True,
            speed=5,
            oscillate=True,
        )
        self.assertTrue(fan.handle(cmd, real=t).accepted)
        self.assertEqual(fan.state.power_w, 59.0)
        self.repo.save_device(fan.state)

        t += timedelta(seconds=30)
        st = fan.tick(real=t)
        self.assertGreater(st.energy_kwh, 0.0)
        self.repo.save_device(st)

        rows = [r for r in self.repo.records("device_energy", limit=50) if r["device_id"] == FAN_ID]
        self.assertTrue(rows)
        self.assertAlmostEqual(sum(r["energy_kwh"] for r in rows), st.energy_kwh, places=6)

    def test_parse_fan_command_table(self):
        cases = [
            ("先不要開電風扇", {"power": True, "speed": 2}, {"power": False}),
            ("先不要開電風扇", {"power": False, "speed": 2}, {"no_op": True}),
            ("風扇開大一點", {"power": True, "speed": 2}, {"speed": 3}),
            ("fan off", {"power": True, "speed": 2}, {"power": False}),
            ("風扇開大一點／fan off", {"power": True, "speed": 2}, {"conflict": True}),
            ("隨便講講", {"power": False, "speed": 2}, {"unknown": True}),
            ("電風扇調到 2 檔", {"power": False, "speed": 1}, {"speed": 2}),
        ]
        for text, current, expected in cases:
            with self.subTest(text=text, current=current):
                self.assertEqual(parse_fan_command(text, current), expected)


    def test_fan2_disambiguation_and_queue_isolation(self):
        from smart_home_energy.agents.specialists.fan_agent import resolve_fan_targets
        from smart_home_energy.devices.fan.domain import FanState
        # 檔位不可誤判為風扇編號
        self.assertIsNone(resolve_fan_targets("開電風扇 2 檔"))
        self.assertEqual(resolve_fan_targets("打開2號電風扇"), ["fan-2"])
        self.assertEqual(resolve_fan_targets("關閉1號電風扇"), ["fan-1"])
        self.assertEqual(resolve_fan_targets("兩台電風扇都開"), ["fan-1", "fan-2"])
        # parse_fan_command 支援帶編號與兩台都開/關
        self.assertEqual(parse_fan_command("打開2號電風扇", {"power": False}), {"power": True})
        self.assertEqual(parse_fan_command("關閉1號電風扇", {"power": True}), {"power": False})
        self.assertEqual(parse_fan_command("兩台電風扇都開", {"power": False}), {"power": True})

        # 雙風扇控制器佇列獨立：fan-2 請求不會取消 fan-1 尚未執行的請求
        now = datetime.now(UTC)
        t1, t2 = _FakeTransport(), _FakeTransport()
        repo = Repository(str(self.base / "dual_fan.sqlite3"))
        repo.save_device(FanState("b1", 1, now, power=False, speed=2, device_id="fan-1"))
        repo.save_device(FanState("b2", 1, now, power=False, speed=2, device_id="fan-2"))
        c1 = FanController(repo, t1, "fan-1")
        c2 = FanController(repo, t2, "fan-2")
        repo.submit("req-f1", "set_fan", {"device_id": "fan-1", "power": True, "speed": 3})
        repo.submit("req-f2", "set_fan", {"device_id": "fan-2", "power": True, "speed": 4})
        c1.tick(now)
        c2.tick(now)
        self.assertEqual(repo.device_action("req-f1")["status"], "dispatched")
        self.assertEqual(repo.device_action("req-f2")["status"], "dispatched")

    def test_request_arriving_during_processing_is_not_superseded(self):
        from unittest.mock import patch
        from smart_home_energy.devices.fan.domain import FanState
        now = datetime.now(UTC)
        self.repo.save_device(FanState("b1", 1, now, power=True, speed=2, device_id=FAN_ID))
        self.repo.submit("req-old", "set_fan", {"device_id": FAN_ID, "speed": 3})
        controller = FanController(self.repo, _FakeTransport())
        original = self.repo.pending_requests

        def late_submit():
            self.repo.submit("req-late", "set_fan", {"device_id": FAN_ID, "oscillate": False})
            return original()

        # 指令在計算序號之後才寫入，不可誤判為過期；應留待下一輪處理
        with patch.object(self.repo, "pending_requests", late_submit):
            controller.process_requests(now)
        self.assertEqual(self.repo.request("req-late")["status"], "pending")
        self.assertIsNone(self.repo.device_action("req-late"))


if __name__ == "__main__":
    unittest.main()
