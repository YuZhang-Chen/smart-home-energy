"""Constrained tool boundary for the Washer Agent."""
from __future__ import annotations

import inspect

from smart_home_energy.core.domain import (
    Plan, TaskConstraints, decode, encode, find_schedule, validate_plan, utcnow, number,
)
from smart_home_energy.storage.repository import Repository
from smart_home_energy.devices.washer.service import DeviceState
from smart_home_energy.control.washer_controller import fresh

TOOL_CONTRACTS = {
    "get_home_state": {},
    "get_device_state": {},
    "get_task_state": {},
    "get_tariff": {},
    "find_schedule": {"constraints": "TaskConstraints|null", "max_cost": "number|null"},
    "validate_plan": {"plan": "Plan", "constraints": "TaskConstraints|null"},
    "propose_plan": {"plan": "Plan", "constraints": "TaskConstraints", "expected_version": "integer", "reason": "string"},
    "reschedule_task": {"plan": "Plan", "constraints": "TaskConstraints", "expected_version": "integer", "reason": "string"},
    "verify_execution": {},
}


class AgentTools:
    def __init__(self, repo: Repository, task_id: str):
        self.repo, self.task_id = repo, task_id

    def task(self):
        return self.repo.task(self.task_id)

    def get_home_state(self):
        return {"clock": encode(self.repo.clock()), "logical_now": encode(self.repo.clock().now()),
                "real_now": encode(utcnow()), "timezone": "Asia/Taipei",
                "controller_heartbeat": self.repo.meta("controller_heartbeat"),
                "task": encode(self.task())}

    def get_device_state(self):
        value = self.repo.device()
        state = decode(DeviceState, value) if value else None
        return {"state": value, "fresh": fresh(state, utcnow())}

    def get_task_state(self):
        return encode(self.task())

    def get_tariff(self):
        return {"simulated": self.task().tariff.official is None, "unit": "NT$/kWh", "timezone": "Asia/Taipei", "tariff": encode(self.task().tariff)}

    def find_schedule(self, constraints: dict | None = None, max_cost: float | None = None):
        task = self.task()
        c = decode(TaskConstraints, constraints) if constraints is not None else task.constraints
        if c is None:
            raise ValueError("缺少最早開始、最晚完成與安靜時段，請補問使用者")
        if max_cost is not None:
            number(max_cost, "費用上限")
        clock = self.repo.clock()
        return encode(find_schedule(c, task.program, task.tariff, clock.now(), clock.clock_id, max_cost))

    def validate_plan(self, plan: dict, constraints: dict | None = None):
        task = self.task()
        c = decode(TaskConstraints, constraints) if constraints is not None else task.constraints
        if c is None:
            raise ValueError("缺少任務限制")
        p = decode(Plan, plan)
        if p.program != task.program or p.tariff != task.tariff:
            raise ValueError("必須使用任務行程與費率快照")
        clock = self.repo.clock()
        validate_plan(p, c, clock.now(), clock.clock_id)
        within = False
        if task.approval:
            try:
                validate_plan(p, c, clock.now(), clock.clock_id, task.approval)
                within = True
            except ValueError:
                pass
        return {"valid": True, "within_approval": within}

    def propose_plan(self, plan: dict, constraints: dict, expected_version: int, reason: str = ""):
        return encode(self.repo.propose(self.task_id, expected_version, decode(TaskConstraints, constraints),
                                        decode(Plan, plan), False, reason))

    def reschedule_task(self, plan: dict, constraints: dict, expected_version: int, reason: str = ""):
        return encode(self.repo.propose(self.task_id, expected_version, decode(TaskConstraints, constraints),
                                        decode(Plan, plan), True, reason))

    def verify_execution(self):
        task = self.task()
        device = self.get_device_state()
        value = device["state"]
        return {"task_status": task.status, **device,
                "same_run": bool(value and task.run_id and value["run_id"] == task.run_id and value["task_id"] == task.task_id),
                "confirmed_completed": bool(value and device["fresh"] and task.run_id and
                    value["run_id"] == task.run_id and value["task_id"] == task.task_id and value["status"] == "completed")}

    def call(self, name: str, arguments: dict):
        if name not in TOOL_CONTRACTS or not isinstance(arguments, dict):
            raise ValueError("未知工具或參數格式；Agent 不可核准、取消、中止或執行 shell")
        method = getattr(self, name)
        try:
            inspect.signature(method).bind(**arguments)
        except TypeError as error:
            raise ValueError("工具參數不符合契約") from error
        if "expected_version" in arguments and type(arguments["expected_version"]) is not int:
            raise ValueError("expected_version 必須為整數")
        if "reason" in arguments and not isinstance(arguments["reason"], str):
            raise ValueError("reason 必須為文字")
        # Every mutation is scoped to this event's task and an explicit version.
        return method(**arguments)
