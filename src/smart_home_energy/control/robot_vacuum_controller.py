"""Resident controller for immediate robot vacuum actions, with feedback-based completion."""

from datetime import datetime, timedelta
import json
import sqlite3
from uuid import uuid4

from smart_home_energy.core.domain import decode, utcnow
from smart_home_energy.devices.robot_vacuum.domain import (
    MODES,
    ROBOT_VACUUM_ID,
    RobotVacuumCommand,
    RobotVacuumState,
    fresh,
)


_EXPECTED_STATUSES: dict[str, set[str]] = {
    "start": {"cleaning"},
    "pause": {"paused"},
    "dock": {"returning", "charging", "docked"},
}


class RobotVacuumController:
    def __init__(self, repo, transport):
        self.repo, self.transport = repo, transport

    def state(self) -> RobotVacuumState | None:
        data = self.repo.device(ROBOT_VACUUM_ID)
        return decode(RobotVacuumState, data) if data else None

    def finish(self, action: dict, status: str, message: str):
        self.repo.save_device_action(ROBOT_VACUUM_ID, action["request_id"], status, action["data"])
        self.repo.finish_request(action["request_id"], "done" if status == "confirmed" else "error", message)

    def ingest(self, real: datetime):
        for kind, item in self.transport.drain():
            if item.device_id != ROBOT_VACUUM_ID:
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
                        self.repo.save_device_action(ROBOT_VACUUM_ID, item.action_id, "accepted", action["data"])

    def reconcile(self, real: datetime):
        action = self.repo.active_device_action(ROBOT_VACUUM_ID)
        if not action:
            return
        target = action["data"]
        state = self.state()
        if state and fresh(state, real) and state.action_id == action["request_id"]:
            expected_statuses = target.get("expected_statuses")
            status_ok = not expected_statuses or state.status in expected_statuses
            mode_ok = not target.get("check_mode", False) or state.mode == target.get("mode")
            if status_ok and mode_ok and state.last_command_id == target["command_id"]:
                self.finish(action, "confirmed", "掃地機器人已達到設定並回報狀態")
                return
        if datetime.fromisoformat(target["confirm_by"]) <= real:
            self.finish(action, "unknown", "掃地機器人狀態未確認，請查核設備")

    def process_requests(self, real: datetime):
        with self.repo.transaction() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT rowid AS sequence,id,kind,payload FROM requests "
                    "WHERE kind IN ('set_robot_vacuum','create_household') ORDER BY rowid"
                )
            ]
        roots = {}
        for row in rows:
            if row["kind"] == "create_household":
                roots[json.loads(row["payload"]).get("root_id")] = row["sequence"]
        ranks = {}
        for row in rows:
            if row["kind"] != "set_robot_vacuum":
                continue
            payload = json.loads(row["payload"])
            ref = payload.get("authorization_ref", "")
            root = (
                ref.removeprefix("household:")
                if payload.get("source") == "Robot Vacuum Agent" and ref.startswith("household:")
                else None
            )
            ranks[row["id"]] = roots.get(root, row["sequence"])
        newest = max(ranks.values(), default=0)

        for request in self.repo.pending_requests():
            if request["kind"] != "set_robot_vacuum" or self.repo.device_action(request["id"]):
                continue
            if ranks.get(request["id"], 0) < newest:
                self.repo.save_device_action(ROBOT_VACUUM_ID, request["id"], "superseded", {})
                self.repo.finish_request(request["id"], "error", "已被較新的掃地機器人指令取代")
                continue
            active = self.repo.active_device_action(ROBOT_VACUUM_ID)
            if active:
                state = self.state()
                if (
                    ranks.get(active["request_id"], 0) < newest
                    and state
                    and fresh(state, real)
                    and state.last_command_id == active["data"]["command_id"]
                ):
                    self.finish(active, "superseded", "已被較新的掃地機器人指令取代")
                else:
                    return
            try:
                with self.repo.transaction():
                    payload = json.loads(request["payload"])
                    state = self.state()
                    if not fresh(state, real) or not self.transport.connected:
                        raise ValueError("掃地機器人或傳輸尚未提供新鮮狀態")

                    action_op = payload.get("action")
                    mode = payload.get("mode")
                    if action_op is None and mode is None:
                        raise ValueError("掃地機器人指令缺少 action 或 mode")
                    if action_op is not None and action_op not in {"start", "pause", "dock"}:
                        raise ValueError("不支援的掃地機器人操作")
                    if mode is not None and mode not in MODES:
                        raise ValueError("不支援的清掃模式")

                    operation = action_op or "mode"
                    auth_ref = payload.get("authorization_ref") or f"request:{request['id']}"
                    command = RobotVacuumCommand(
                        command_id=uuid4().hex,
                        action_id=request["id"],
                        action="set",
                        expected_boot=state.boot_id,
                        expected_state_version=state.state_version,
                        generation=state.generation + 1,
                        expires_at=real + timedelta(seconds=10),
                        authorization_ref=auth_ref,
                        operation=operation,
                        mode=mode,
                    )
                    target = {
                        "command_id": command.command_id,
                        "action": action_op,
                        "mode": mode,
                        "check_mode": mode is not None,
                        "expected_statuses": sorted(_EXPECTED_STATUSES[action_op]) if action_op else [],
                        "confirm_by": (real + timedelta(seconds=6)).isoformat(),
                    }
                    self.repo.save_command(command)
                    self.repo.save_device_action(ROBOT_VACUUM_ID, request["id"], "dispatched", target)
                    if not self.transport.publish("command", command):
                        raise ValueError("掃地機器人命令未能送出")
            except (ValueError, TypeError, KeyError, sqlite3.IntegrityError) as error:
                self.repo.finish_request(request["id"], "error", str(error))
                if self.repo.device_action(request["id"]):
                    action = self.repo.device_action(request["id"])
                    self.repo.save_device_action(ROBOT_VACUUM_ID, request["id"], "unknown", action["data"])

    def tick(self, real: datetime | None = None):
        real = real or utcnow()
        self.ingest(real)
        self.reconcile(real)
        self.process_requests(real)
