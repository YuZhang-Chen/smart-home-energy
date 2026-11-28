"""Device-scoped tools for AC and Washer sub-agents."""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta

from smart_home_energy.agents.runtime import ProviderUnavailable
from smart_home_energy.agents.tools.washer_tools import AgentTools
from smart_home_energy.devices.ac.domain import ACConstraints, ACPlan, make_ac_plan, validate_ac
from smart_home_energy.core.domain import decode, encode, utcnow, TaskConstraints, find_schedule, number
from smart_home_energy.core.defaults import preferences


class DeviceTools:
    def __init__(self, repo, task_id):
        self.repo, self.task_id = repo, task_id
        self.version = repo.task(task_id).version
        self.washer = AgentTools(repo, task_id)
        self.candidates = {}

    def get_device_context(self):
        task = self.repo.task(self.task_id)
        state = self.repo.device(task.device_id)
        return {"task": encode(task), "device": state, "fresh": bool(state and -2 <= (utcnow() - datetime.fromisoformat(state["observed_at"])).total_seconds() <= 10),
                "logical_now": encode(self.repo.clock().now()), "timezone": "Asia/Taipei", "tariff": encode(task.tariff),
                "preferences": preferences(self.repo)}

    def prepare_default_plan(self, duration_minutes=None, target_c=None):
        prefs = preferences(self.repo)
        duration = prefs["duration_minutes"] if duration_minutes is None else duration_minutes
        target = prefs["target_c"] if target_c is None else target_c
        number(duration, "冷氣運轉分鐘", 1)
        if duration > 1440:
            raise ValueError("冷氣運轉時間不能超過一天")
        now = self.repo.clock().now()
        c = ACConstraints(now, now + timedelta(minutes=duration), target, min(prefs["minimum_c"], target),
                          max(prefs["maximum_c"], target))
        plan = self.find_plan(encode(c))
        plan["start_on_approval"] = True
        self.candidates[plan["plan_id"]] = plan
        return plan

    def find_default_schedule(self, immediate=False):
        if type(immediate) is not bool:
            raise ValueError("立即洗衣須為布林值")
        task, clock, prefs = self.repo.task(self.task_id), self.repo.clock(), preferences(self.repo)
        now = clock.now()
        c = TaskConstraints(now + timedelta(seconds=max(120, 120 * clock.speed)), now + timedelta(hours=prefs["washer_hours"]),
                            prefs["quiet_start"], prefs["quiet_end"])
        plan = find_schedule(c, task.program, task.tariff, now, clock.clock_id, prefer_earliest=immediate)
        return {"constraints": encode(c), "plan": encode(plan)}

    def get_task_state(self):
        return encode(self.repo.task(self.task_id))

    def find_plan(self, constraints):
        task = self.repo.task(self.task_id)
        c = decode(ACConstraints, constraints)
        context = self.get_device_context()
        if not context["fresh"]:
            raise ValueError("需要新鮮冷氣室溫才能產生提案")
        plan = encode(make_ac_plan(c, context["device"]["temperature_c"], task.tariff, self.repo.clock().clock_id))
        self.candidates[plan["plan_id"]] = plan
        return plan

    def validate_plan(self, plan):
        p = decode(ACPlan, plan)
        if p.tariff != self.repo.task(self.task_id).tariff:
            raise ValueError("必須使用任務費率快照")
        validate_ac(p, self.repo.clock().now(), self.repo.clock().clock_id)
        return {"valid": True}

    def propose_plan(self, plan, expected_version):
        if not isinstance(plan, dict) or self.candidates.get(plan.get("plan_id")) != plan:
            raise ValueError("請原樣使用 find_plan 回傳的計畫，不得修改室溫、費用或行程")
        return encode(self.repo.propose_ac(self.task_id, expected_version, decode(ACPlan, plan)))

    def call(self, name, arguments):
        task = self.repo.task(self.task_id)
        if task.version != self.version:
            raise ProviderUnavailable("使用者或控制服務已更新任務；舊子工作停止修改")
        if not isinstance(arguments, dict):
            raise ValueError("工具參數須為物件")
        if name == "get_device_context":
            inspect.signature(self.get_device_context).bind(**arguments)
            return self.get_device_context()
        if task.kind == "washer":
            if name == "find_default_schedule":
                inspect.signature(self.find_default_schedule).bind(**arguments)
                return self.find_default_schedule(**arguments)
            return self.washer.call(name, arguments)
        if name not in {"get_task_state", "find_plan", "prepare_default_plan", "validate_plan", "propose_plan"}:
            raise ValueError("冷氣工具不允許核准、啟動、中止或再次委派")
        if name == "propose_plan" and type(arguments.get("expected_version")) is not int:
            raise ValueError("expected_version 必須為整數")
        method = getattr(self, name)
        inspect.signature(method).bind(**arguments)
        return method(**arguments)
