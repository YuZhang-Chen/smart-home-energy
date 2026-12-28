"""Tests for NL control feedback: fan/robot cards, specialist LLM providers, and AC range."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from smart_home_energy.agents.orchestrator import run_household
from smart_home_energy.agents.specialists.washer_agent import agent_worker
from smart_home_energy.core.config import HemsSettings
from smart_home_energy.core.domain import utcnow
from smart_home_energy.devices.ac.service import ACState
from smart_home_energy.devices.fan.domain import FAN_ID, FanState
from smart_home_energy.devices.robot_vacuum.domain import ROBOT_VACUUM_ID, RobotVacuumState
from smart_home_energy.http_api.agui import (
    card_descriptor,
    expand_for_storage,
    extract_cards_from_events,
)
from smart_home_energy.storage.repository import AgentEvent, Repository


class _FakeProvider:
    def __init__(self, name: str, reply: str | list[str]):
        self.name = name
        self.replies = [reply] if isinstance(reply, str) else list(reply)
        self.calls: list[list[dict]] = []

    async def complete(self, messages, timeout):
        self.calls.append(messages)
        idx = min(len(self.calls) - 1, len(self.replies) - 1)
        return self.replies[idx]


class NLControlFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.repo = Repository(self.base / "hems.sqlite3")
        self.hems = replace(
            HemsSettings.from_env(),
            database=str(self.base / "hems.sqlite3"),
            device_database=str(self.base / "dev.sqlite3"),
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _seed_devices(self):
        now = utcnow()
        clock = self.repo.clock()
        self.repo.save_device(
            ACState(
                boot_id="ac-boot",
                sequence=1,
                observed_at=now,
                logical_at=clock.now(now),
                clock_id=clock.clock_id,
                status="idle",
                temperature_c=31.0,
                power_w=0.0,
            )
        )
        self.repo.save_device(
            FanState(
                boot_id="fan-boot",
                sequence=1,
                observed_at=now,
                power=False,
                speed=2,
                oscillate=False,
                mode="normal",
                power_w=0.0,
            )
        )
        self.repo.save_device(
            RobotVacuumState(
                boot_id="rv-boot",
                sequence=1,
                observed_at=now,
                updated_at=now,
                power=False,
                status="docked",
                mode="standard",
                battery=95.0,
                progress=0.0,
                cleaned_area_m2=0.0,
                power_w=0.0,
                dock_connected=True,
            )
        )

    def test_ac_out_of_range_rejected_and_valid_temperature_creates_plan(self):
        self._seed_devices()

        evt_bad = AgentEvent("evt-ac-100", "household:root-ac-100", None, {"text": "冷氣調到 100 度", "root_id": "root-ac-100"})
        run_bad = asyncio.run(run_household(self.repo, evt_bad, self.hems, providers=[]))
        self.assertEqual(run_bad.status, "needs_details")
        self.assertIn("16–30°C", run_bad.message)
        self.assertIn("100°C", run_bad.message)
        self.assertIsNone(self.repo.active_task("ac-1"))

        evt_ok = AgentEvent("evt-ac-26", "household:root-ac-26", None, {"text": "冷氣調到 26 度一小時", "root_id": "root-ac-26"})
        run_ok = asyncio.run(run_household(self.repo, evt_ok, self.hems, providers=[]))
        self.assertEqual(run_ok.status, "completed")
        task = self.repo.active_task("ac-1")
        self.assertIsNotNone(task)
        self.assertIsNotNone(task.ac_plan)
        self.assertEqual(task.ac_plan.constraints.target_c, 26.0)

    def test_single_device_fan_and_robot_use_providers(self):
        self._seed_devices()

        fan_reply = json.dumps(
            {
                "tool": "control_fan",
                "arguments": {"device_id": FAN_ID, "power": True, "speed": 3},
                "summary": "開啟電風扇 3 檔",
            },
            ensure_ascii=False,
        )
        fan_provider = _FakeProvider("fake-vllm", fan_reply)
        evt_fan = AgentEvent("evt-fan-llm", "household:root-fan-llm", None, {"text": "幫我打開電風扇 3 檔", "root_id": "root-fan-llm"})
        run_fan = asyncio.run(run_household(self.repo, evt_fan, self.hems, providers=[fan_provider]))
        self.assertEqual(run_fan.status, "completed")
        self.assertEqual(len(fan_provider.calls), 1)
        req_fan = self.repo.request(sha256(b"root-fan-llm:fan-1").hexdigest())
        self.assertIsNotNone(req_fan)

        rv_reply = json.dumps(
            {
                "tool": "control_robot_vacuum",
                "arguments": {"device_id": ROBOT_VACUUM_ID, "action": "start", "mode": "strong"},
                "summary": "強力模式開始掃地",
            },
            ensure_ascii=False,
        )
        rv_provider = _FakeProvider("fake-vllm", rv_reply)
        evt_rv = AgentEvent("evt-rv-llm", "household:root-rv-llm", None, {"text": "用強力模式開始掃地", "root_id": "root-rv-llm"})
        run_rv = asyncio.run(run_household(self.repo, evt_rv, self.hems, providers=[rv_provider]))
        self.assertEqual(run_rv.status, "completed")
        self.assertEqual(len(rv_provider.calls), 1)
        req_rv = self.repo.request(sha256(b"root-rv-llm:robot-vacuum-1").hexdigest())
        self.assertIsNotNone(req_rv)

    def test_assistant_events_emit_fan_and_robot_vacuum_cards(self):
        self._seed_devices()

        for root_id, run_id, text, expected_tool, expected_prefix in [
            ("root-card-fan", "arun-fan", "1號電風扇調到 2 檔", "render_fan_card", "fan:root-card-fan"),
            ("root-card-rv", "arun-rv", "用強力模式開始掃地", "render_robot_vacuum_card", "robot-vacuum:root-card-rv"),
        ]:
            with self.subTest(root_id=root_id):
                self.repo.create_assistant_run(run_id, "home", f"msg-{run_id}", root_id, text)
                self.repo.event(f"household:{root_id}", None, {"text": text, "root_id": root_id})

                stopped = threading.Event()
                with mock.patch(
                    "smart_home_energy.agents.orchestrator.configured_providers",
                    return_value=[],
                ):
                    worker = threading.Thread(
                        target=agent_worker,
                        args=(self.repo, self.hems, stopped),
                        daemon=True,
                    )
                    worker.start()
                    deadline = datetime.now(UTC) + timedelta(seconds=5)
                    while datetime.now(UTC) < deadline:
                        row = self.repo.assistant_run_by_root(root_id)
                        if row and row["status"] in {"completed", "needs_details", "failed"}:
                            break
                        threading.Event().wait(0.05)
                    stopped.set()
                    worker.join(timeout=2)

                events = self.repo.assistant_events(run_id, 0)
                cards = extract_cards_from_events(events)
                self.assertTrue(
                    any(c["tool_name"] == expected_tool and c["tool_call_id"] == expected_prefix for c in cards),
                    f"Expected {expected_tool} card in {cards}",
                )

    def test_agui_fan_and_robot_vacuum_card_descriptor_and_roundtrip(self):
        fan_payload = {
            "kind": "fan_card",
            "tool_call_id": "fan:r1",
            "device_id": "fan-1",
            "summary": "已調至 2 檔",
            "request_id": "req-fan-1",
        }
        rv_payload = {
            "kind": "robot_vacuum_card",
            "tool_call_id": "robot-vacuum:r1",
            "device_id": "robot-vacuum-1",
            "summary": "已開始清掃",
            "request_id": "req-rv-1",
        }

        fan_desc = card_descriptor(fan_payload)
        self.assertEqual(fan_desc["tool_name"], "render_fan_card")
        self.assertEqual(json.loads(fan_desc["arguments"]), {"device_id": "fan-1", "summary": "已調至 2 檔", "request_id": "req-fan-1"})

        rv_desc = card_descriptor(rv_payload)
        self.assertEqual(rv_desc["tool_name"], "render_robot_vacuum_card")
        self.assertEqual(json.loads(rv_desc["arguments"]), {"device_id": "robot-vacuum-1", "summary": "已開始清掃", "request_id": "req-rv-1"})

        stored_rows = [{"payload": p} for p in expand_for_storage(fan_payload) + expand_for_storage(rv_payload)]
        extracted = extract_cards_from_events(stored_rows)
        self.assertEqual(len(extracted), 2)
        self.assertEqual(extracted[0]["tool_name"], "render_fan_card")
        self.assertEqual(extracted[1]["tool_name"], "render_robot_vacuum_card")

    def test_placeholder_ask_triggers_retry_until_concrete_question(self):
        self._seed_devices()
        provider = _FakeProvider(
            "fake-vllm",
            [
                json.dumps({"ask": "具體問題"}, ensure_ascii=False),
                json.dumps(
                    {"ask": "同時收到開啟和關閉電風扇的要求，請問要開還是關？"},
                    ensure_ascii=False,
                ),
            ],
        )
        evt = AgentEvent(
            "evt-fan-placeholder",
            "household:root-fan-placeholder",
            None,
            {"text": "風扇開大一點／fan off", "root_id": "root-fan-placeholder"},
        )
        run = asyncio.run(run_household(self.repo, evt, self.hems, providers=[provider]))
        self.assertEqual(run.status, "needs_details")
        self.assertEqual(len(provider.calls), 2)
        self.assertNotEqual(run.message.strip(), "具體問題")
        self.assertIn("請問要開還是關", run.message)


if __name__ == "__main__":
    unittest.main()
