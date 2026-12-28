"""Resident controller for immediate smart fan actions, with feedback-based completion."""

from datetime import datetime, timedelta
import json
import sqlite3
from uuid import uuid4

from smart_home_energy.core.domain import decode, utcnow
from smart_home_energy.devices.fan.domain import FAN_ID, FanCommand, FanState


def fresh(state: FanState | None, real: datetime) -> bool:
    return state is not None and -2 <= (real - state.observed_at).total_seconds() <= 10


class FanController:
    def __init__(self, repo, transport, device_id: str = FAN_ID):
        self.repo, self.transport, self.device_id = repo, transport, device_id

    def state(self) -> FanState | None:
        data = self.repo.device(self.device_id)
        return decode(FanState, data) if data else None

    def finish(self, action: dict, status: str, message: str):
        self.repo.save_device_action(self.device_id, action["request_id"], status, action["data"])
        self.repo.finish_request(action["request_id"], "done" if status == "confirmed" else "error", message)

    def ingest(self, real: datetime):
        for kind, item in self.transport.drain():
            if item.device_id != self.device_id:
                continue
            if kind == "state":
                before = self.state()
                if item.observed_at > real + timedelta(seconds=2):
                    continue
                if before and (
                    (item.boot_id == before.boot_id and item.sequence <= before.sequence)
                    or (item.boot_id != before.boot_id and item.observed_at <= before.observed_at)
                ):
                    continue
                self.repo.save_device(item)
            elif kind == "result":
                self.repo.command_result(item)
                action = self.repo.device_action(item.action_id)
                if action and action["data"]["command_id"] == item.command_id:
                    if not item.accepted and action["status"] in {"dispatched", "accepted"}:
                        self.finish(action, "rejected", item.message)
                    elif action["status"] == "dispatched":
                        self.repo.save_device_action(self.device_id, item.action_id, "accepted", action["data"])

    def reconcile(self, real: datetime):
        action = self.repo.active_device_action(self.device_id)
        if not action:
            return
        target = action["data"]
        state = self.state()
        if state and fresh(state, real) and state.action_id == action["request_id"]:
            if (
                state.power == target["power"]
                and (not target.get("check_speed", True) or state.speed == target["speed"])
                and (not target.get("check_oscillate", True) or state.oscillate == target["oscillate"])
                and (not target.get("check_mode", True) or state.mode == target["mode"])
                and (not target.get("check_timer", True) or state.timer_minutes == target["timer_minutes"])
                and state.last_command_id == target["command_id"]
            ):
                self.finish(action, "confirmed", "電風扇已達到設定並回報狀態")
                return
        if datetime.fromisoformat(target["confirm_by"]) <= real:
            self.finish(action, "unknown", "電風扇狀態未確認，請查核設備")

    def process_requests(self, real: datetime):
        with self.repo.transaction() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT rowid AS sequence,id,kind,payload FROM requests WHERE kind IN ('set_fan','create_household') ORDER BY rowid"
                )
            ]
        roots = {}
        for row in rows:
            if row["kind"] == "create_household":
                roots[json.loads(row["payload"]).get("root_id")] = row["sequence"]
        ranks = {}
        for row in rows:
            if row["kind"] != "set_fan":
                continue
            payload = json.loads(row["payload"])
            if payload.get("device_id", FAN_ID) != self.device_id:
                continue
            ref = payload.get("authorization_ref", "")
            root = (
                ref.removeprefix("household:")
                if payload.get("source") == "Fan Agent" and ref.startswith("household:")
                else None
            )
            ranks[row["id"]] = roots.get(root, row["sequence"])
        newest = max(ranks.values(), default=0)

        for request in self.repo.pending_requests():
            if request["kind"] != "set_fan" or self.repo.device_action(request["id"]):
                continue
            _raw_payload = request["payload"]
            _payload = json.loads(_raw_payload) if isinstance(_raw_payload, str) else _raw_payload
            if not isinstance(_payload, dict) or _payload.get("device_id", FAN_ID) != self.device_id:
                continue
            if request["id"] not in ranks:
                # 計算序號後才寫入的請求，留待下一輪處理，避免誤判為過期
                continue
            if ranks[request["id"]] < newest:
                self.repo.save_device_action(self.device_id, request["id"], "superseded", {})
                self.repo.finish_request(request["id"], "error", "已被較新的電風扇指令取代")
                continue
            active = self.repo.active_device_action(self.device_id)
            if active:
                state = self.state()
                if (
                    ranks.get(active["request_id"], 0) < newest
                    and state
                    and fresh(state, real)
                    and state.last_command_id == active["data"]["command_id"]
                ):
                    self.finish(active, "superseded", "已被較新的電風扇指令取代")
                else:
                    return
            try:
                with self.repo.transaction():
                    payload = json.loads(request["payload"])
                    state = self.state()
                    if not fresh(state, real) or not self.transport.connected:
                        raise ValueError("電風扇或傳輸尚未提供新鮮狀態")

                    power = payload.get("power")
                    speed = payload.get("speed")
                    oscillate = payload.get("oscillate")
                    mode = payload.get("mode")
                    timer_minutes = payload.get("timer_minutes")

                    if speed is not None and mode is None and state.mode == "natural":
                        mode = "normal"

                    if power is None and any(v is not None for v in (speed, oscillate, mode)):
                        power = True

                    desired_power = power if power is not None else state.power
                    desired_speed = (
                        1
                        if (mode == "sleep" and speed is None)
                        else (speed if speed is not None else state.speed)
                    )
                    desired_oscillate = oscillate if oscillate is not None else state.oscillate
                    desired_mode = mode if mode is not None else state.mode
                    desired_timer = (
                        0
                        if not desired_power
                        else (timer_minutes if timer_minutes is not None else state.timer_minutes)
                    )

                    command = FanCommand(
                        uuid4().hex,
                        request["id"],
                        "set",
                        state.boot_id,
                        state.state_version,
                        state.generation + 1,
                        real + timedelta(seconds=10),
                        "request:" + request["id"],
                        device_id=self.device_id,
                        power=power,
                        speed=speed,
                        oscillate=oscillate,
                        mode=mode,
                        timer_minutes=timer_minutes,
                    )
                    target = {
                        "command_id": command.command_id,
                        "power": desired_power,
                        "speed": desired_speed,
                        "oscillate": desired_oscillate,
                        "mode": desired_mode,
                        "timer_minutes": desired_timer,
                        "check_speed": False if desired_mode == "natural" else (speed is not None or mode == "sleep"),
                        "check_oscillate": oscillate is not None,
                        "check_mode": mode is not None,
                        "check_timer": timer_minutes is not None,
                        "confirm_by": (real + timedelta(seconds=6)).isoformat(),
                    }
                    self.repo.save_command(command)
                    self.repo.save_device_action(self.device_id, request["id"], "dispatched", target)
                    if not self.transport.publish("command", command):
                        raise ValueError("電風扇命令未能送出")
            except (ValueError, TypeError, KeyError, sqlite3.IntegrityError) as error:
                self.repo.finish_request(request["id"], "error", str(error))
                if self.repo.device_action(request["id"]):
                    action = self.repo.device_action(request["id"])
                    self.repo.save_device_action(self.device_id, request["id"], "unknown", action["data"])

    def tick(self, real: datetime | None = None):
        real = real or utcnow()
        self.ingest(real)
        self.reconcile(real)
        self.process_requests(real)