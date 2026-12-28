"""Fan Agent target resolution, clarification follow-up, and per-fan execution."""

import asyncio
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from smart_home_energy.agents.orchestrator import run_household
from smart_home_energy.agents.specialists.fan_agent import (
    PENDING_KEY,
    PENDING_TTL_SECONDS,
    fan_session,
    resolve_fan_targets,
)
from smart_home_energy.core.domain import utcnow
from smart_home_energy.devices.fan.domain import FanState
from smart_home_energy.devices.fan.service import parse_fan_command
from smart_home_energy.storage.repository import Repository


class _Budget:
    index = 0

    def __init__(self, replies=()):
        self.replies, self.count, self.sent = list(replies), 0, []
        self.providers = [SimpleNamespace(name="fake")] if replies else []

    def monotonic(self):
        return time.monotonic()

    async def complete(self, messages, repo, run_id):
        self.count += 1
        self.sent.append(json.loads(messages[1]["content"]))
        return self.replies.pop(0)


class FanAgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Repository(Path(self.tmp.name) / "hems.sqlite3")
        self.sequence = 0
        self.root = 0
        self.fans()

    def fans(self, fan1=(False, 2), fan2=(False, 2)):
        self.sequence += 1
        for device_id, (power, speed) in (("fan-1", fan1), ("fan-2", fan2)):
            self.repo.save_device(
                FanState("boot-" + device_id, self.sequence, utcnow(), power=power, speed=speed, device_id=device_id)
            )

    def household(self, text):
        self.root += 1
        root = f"root-{self.root}"
        event = SimpleNamespace(event_id="event-" + root, task_id=None, payload={"text": text, "root_id": root})
        run = asyncio.run(run_household(self.repo, event, MagicMock(), providers=[], finish_event=False))
        return run, self.sent(root)

    def session(self, text, budget=None, **payload):
        self.root += 1
        root = f"root-{self.root}"
        event = SimpleNamespace(event_id="event-" + root, payload={"text": text, **payload})
        result = asyncio.run(fan_session(self.repo, event, budget or _Budget(), None, root))
        return result, self.sent(root)

    def sent(self, root):
        found = {}
        for device_id in ("fan-1", "fan-2"):
            row = self.repo.request(sha256(f"{root}:{device_id}".encode()).hexdigest())
            if row:
                payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
                found[device_id] = {k: payload[k] for k in ("power", "speed", "oscillate") if k in payload}
        return found

    def test_targets_ignore_speed_and_duration_numbers(self):
        for text, expected in (
            ("1號電風扇定時兩個小時", ["fan-1"]),
            ("電風扇開兩個小時", None),
            ("2號電風扇：往右邊吹", ["fan-2"]),
            ("第二台電風扇開 1 檔", ["fan-2"]),
            ("兩個電風扇都開", ["fan-1", "fan-2"]),
            ("右邊的電風扇打開", ["fan-1"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(resolve_fan_targets(text), expected)

    def test_turning_off_a_feature_does_not_turn_off_power(self):
        for text, expected in (
            ("1號電風扇關閉擺頭", {"oscillate": False}),
            ("電風扇關掉擺頭", {"oscillate": False}),
            ("關閉2號電風扇的擺頭", {"oscillate": False}),
            ("1號電風扇關閉定時", {"timer_minutes": 0}),
            ("關閉電風扇並停止擺頭", {"power": False}),
            ("1號電風扇關掉", {"power": False}),
            ("把2號電風扇關掉", {"power": False}),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_fan_command(text, {"power": True}), expected)

    def test_bare_number_reply_resumes_clarified_request(self):
        for reply, expected in (("1號", {"fan-1"}), ("2號吧", {"fan-2"}), ("兩台都要", {"fan-1", "fan-2"}), ("1號電風扇", {"fan-1"})):
            with self.subTest(reply=reply):
                run, sent = self.household("開電風扇 3 檔")
                self.assertEqual((run.status, sent), ("needs_details", {}))
                run, sent = self.household(reply)
                self.assertEqual(run.status, "completed")
                self.assertEqual(sent, {fid: {"power": True, "speed": 3} for fid in expected})

    def test_pending_request_is_not_triggered_by_other_text_or_after_expiry(self):
        self.fans((True, 2), (True, 2))
        self.household("關電風扇")
        self.assertEqual(self.household("2號電風扇好吵")[1], {})
        self.assertEqual(self.household("2號")[1], {})

        self.household("關電風扇")
        later = utcnow() + timedelta(seconds=PENDING_TTL_SECONDS + 1)
        with patch("smart_home_energy.agents.specialists.fan_agent.utcnow", return_value=later):
            self.assertEqual(self.household("2號")[1], {})
        self.repo.set_meta(PENDING_KEY, {"text": "關電風扇", "parsed": {"power": False}})
        self.assertEqual(self.household("2號")[1], {})

    def test_relative_speed_uses_each_fans_own_state(self):
        self.fans((True, 2), (True, 4))
        self.household("電風扇風大一點")
        self.assertEqual(self.household("兩台")[1], {"fan-1": {"speed": 3}, "fan-2": {"speed": 5}})

    def test_negated_open_only_turns_off_running_fans(self):
        for fan1, fan2, expected in ((False, True, {"fan-2"}), (True, False, {"fan-1"}), (False, False, set())):
            with self.subTest(fan1=fan1, fan2=fan2):
                self.fans((fan1, 2), (fan2, 2))
                run, sent = self.household("兩台電風扇都不要開")
                self.assertEqual(run.status, "completed")
                self.assertEqual(sent, {fid: {"power": False} for fid in expected})
                self.assertNotIn("至少需指定", run.message)

    def test_delegated_target_is_used_without_asking_again(self):
        result, sent = self.session("電風扇開 3 檔", target_device_id="fan-2")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(sent, {"fan-2": {"power": True, "speed": 3}})
        budget = _Budget([json.dumps({"finish": "好"})])
        self.session("電風扇開 3 檔", budget, target_device_id="fan-2")
        self.assertEqual(budget.sent[0]["target_device_id"], "fan-2")

    def test_model_controls_both_fans_and_receives_clarified_request(self):
        def call(device_id):
            return json.dumps({"tool": "control_fan", "arguments": {"device_id": device_id, "power": True}, "summary": "開"})

        ask = json.dumps({"ask": "家裡有1號和2號，請問哪一台？"}, ensure_ascii=False)
        self.assertEqual(self.session("有點熱，吹個風扇", _Budget([ask]))[0]["status"], "needs_details")
        budget = _Budget([call("fan-1"), call("fan-2")])
        result, sent = self.session("兩台", budget)
        self.assertEqual(budget.sent[0]["pending_fan_request"], "有點熱，吹個風扇")
        self.assertEqual(set(sent), {"fan-1", "fan-2"})
        self.assertEqual(result["device_id"], "fan-1,fan-2")


if __name__ == "__main__":
    unittest.main()
