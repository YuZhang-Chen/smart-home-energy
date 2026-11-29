"""Resident controller for curtain actions (feedback-confirmed via MQTT/Matter) and logical-clock schedules."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import sqlite3
from uuid import uuid4

from smart_home_energy.core.domain import aware, decode, utcnow
from smart_home_energy.devices.curtain import service as curtain_service
from smart_home_energy.devices.curtain.domain import (
    CURTAIN_ID,
    CurtainCommand,
    CurtainState,
    fresh,
)

CURTAIN_ACTION_KINDS = {"curtain_position", "curtain_stop", "curtain_scene"}
CURTAIN_SCHEDULE_KINDS = {
    "curtain_schedule_create",
    "curtain_schedule_toggle",
    "curtain_schedule_delete",
}
CURTAIN_REQUEST_KINDS = CURTAIN_ACTION_KINDS | CURTAIN_SCHEDULE_KINDS

_SCENES = {"open": 100.0, "half": 50.0, "close": 0.0}
_SCENE_LABELS = {"open": "全開 (100%)", "half": "半開 (50%)", "close": "全關 (0%)"}


class CurtainController:
    """Processes durable curtain requests with MQTT/Matter feedback confirmation and logical-clock schedules."""

    def __init__(self, repo, transport):
        self.repo = repo
        self.transport = transport

    def state(self) -> CurtainState | None:
        data = self.repo.device(CURTAIN_ID)
        if not data:
            return None
        try:
            return decode(CurtainState, data)
        except (ValueError, TypeError, KeyError):
            return None

    def finish(self, action: dict, status: str, message: str) -> None:
        self.repo.save_device_action(CURTAIN_ID, action["request_id"], status, action["data"])
        self.repo.finish_request(action["request_id"], "done" if status == "confirmed" else "error", message)

    def ingest(self, real: datetime) -> None:
        for kind, item in self.transport.drain():
            if item.device_id != CURTAIN_ID:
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
                if action and action["data"].get("command_id") == item.command_id:
                    if not item.accepted and action["status"] in {"dispatched", "accepted"}:
                        self.finish(action, "rejected", item.message)
                    elif action["status"] == "dispatched":
                        self.repo.save_device_action(CURTAIN_ID, item.action_id, "accepted", action["data"])

    def reconcile(self, real: datetime) -> None:
        action = self.repo.active_device_action(CURTAIN_ID)
        if not action:
            return
        target = action["data"]
        state = self.state()
        if state and fresh(state, real) and state.action_id == action["request_id"] and not state.transitioning:
            if state.last_command_id == target["command_id"]:
                if target["action"] == "stop" and state.status == "stopped":
                    self.finish(action, "confirmed", f"窗簾已停止，目前位置 {round(state.position)}%")
                    return
                if target["action"] == "set" and state.status == "stopped" and abs(state.position - float(target["target_position"])) <= 0.1:
                    self.finish(action, "confirmed", f"窗簾已到達 {round(state.position)}% 並回報狀態")
                    return
        if datetime.fromisoformat(target["confirm_by"]) <= real:
            self.finish(action, "unknown", "窗簾狀態未確認，請查核設備")

    def _handle_schedule_request(self, request_id: str, kind: str, payload: dict, real: datetime) -> str:
        auth_ref = str(payload.get("authorization_ref") or f"request:{request_id}")
        source = str(payload.get("source") or "ui")
        if kind == "curtain_schedule_create":
            created = curtain_service.create_schedule_entry(
                str(payload["time"]),
                float(payload["position"]),
                enabled=bool(payload.get("enabled", True)),
                repo=self.repo,
                source=source,
                authorization_ref=auth_ref,
                real=real,
            )
            return f"已新增排程：{created['time']} → {round(float(created['position']))}%"
        if kind == "curtain_schedule_toggle":
            try:
                updated_list = curtain_service.set_schedule_enabled_entry(
                    schedule_id=payload.get("schedule_id"),
                    time_str=payload.get("time"),
                    enabled=payload.get("enabled"),
                    repo=self.repo,
                    source=source,
                    authorization_ref=auth_ref,
                    real=real,
                )
            except KeyError as err:
                raise ValueError(str(err).strip("'\"")) from err
            item = updated_list[0]
            label = "啟用" if item["enabled"] else "停用"
            return f"已{label}排程：{item['time']}"
        if kind == "curtain_schedule_delete":
            try:
                removed = curtain_service.delete_schedule_entry(
                    schedule_id=payload.get("schedule_id"),
                    time_str=payload.get("time"),
                    delete_all=bool(payload.get("delete_all", False)),
                    repo=self.repo,
                    source=source,
                    authorization_ref=auth_ref,
                    real=real,
                )
            except KeyError as err:
                raise ValueError(str(err).strip("'\"")) from err
            times = "、".join(item["time"] for item in removed)
            return f"排程已刪除：{times}"
        raise ValueError(f"未知的窗簾排程請求類型：{kind}")

    def process_requests(self, real: datetime) -> None:
        # 1. Process schedule CRUD requests immediately (control-plane metadata)
        for request in self.repo.pending_requests():
            if request["kind"] not in CURTAIN_SCHEDULE_KINDS:
                continue
            try:
                with self.repo.transaction():
                    payload = json.loads(request["payload"])
                    message = self._handle_schedule_request(request["id"], request["kind"], payload, real)
                    self.repo.finish_request(request["id"], "done", message)
            except (ValueError, TypeError, KeyError, RuntimeError, sqlite3.IntegrityError) as error:
                self.repo.finish_request(request["id"], "error", str(error))

        # 2. Rank physical curtain actions by original user request order (newer supersedes older)
        with self.repo.transaction() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT rowid AS sequence,id,kind,payload FROM requests "
                    "WHERE kind IN ('curtain_position','curtain_stop','curtain_scene','create_household') ORDER BY rowid"
                )
            ]
        roots: dict[str, int] = {}
        for row in rows:
            if row["kind"] == "create_household":
                roots[str(json.loads(row["payload"]).get("root_id") or "")] = row["sequence"]
        ranks: dict[str, int] = {}
        for row in rows:
            if row["kind"] not in CURTAIN_ACTION_KINDS:
                continue
            payload = json.loads(row["payload"])
            ref = str(payload.get("authorization_ref") or "")
            root = ref.removeprefix("household:") if payload.get("source") == "Curtain Agent" and ref.startswith("household:") else None
            ranks[row["id"]] = roots.get(root, row["sequence"]) if root else row["sequence"]
        newest = max(ranks.values(), default=0)

        for request in self.repo.pending_requests():
            if request["kind"] not in CURTAIN_ACTION_KINDS or self.repo.device_action(request["id"]):
                continue
            if ranks.get(request["id"], 0) < newest:
                self.repo.save_device_action(CURTAIN_ID, request["id"], "superseded", {})
                self.repo.finish_request(request["id"], "error", "已被較新的窗簾指令取代")
                continue
            active = self.repo.active_device_action(CURTAIN_ID)
            if active:
                state = self.state()
                if (
                    ranks.get(active["request_id"], 0) < newest
                    and state
                    and fresh(state, real)
                    and state.last_command_id == active["data"].get("command_id")
                ):
                    self.finish(active, "superseded", "已被較新的窗簾指令取代")
                else:
                    return
            try:
                with self.repo.transaction():
                    payload = json.loads(request["payload"])
                    state = self.state()
                    if not fresh(state, real) or not self.transport.connected:
                        raise ValueError("窗簾或傳輸尚未提供新鮮狀態")
                    kind = request["kind"]
                    if kind == "curtain_stop":
                        cmd_action = "stop"
                        target_pos = None
                        duration = 0.0
                    elif kind == "curtain_scene":
                        scene = str(payload["scene"])
                        if scene not in _SCENES:
                            raise ValueError("場景僅支援 open、half、close")
                        cmd_action = "set"
                        target_pos = _SCENES[scene]
                        duration = float(payload.get("duration_seconds", 2.0))
                    else:
                        cmd_action = "set"
                        target_pos = float(payload["position"])
                        duration = float(payload.get("duration_seconds", 2.0))
                    command = CurtainCommand(
                        uuid4().hex,
                        request["id"],
                        cmd_action,
                        state.boot_id,
                        state.state_version,
                        state.generation + 1,
                        real + timedelta(seconds=10),
                        "request:" + request["id"],
                        target_position=target_pos,
                        duration_seconds=duration,
                    )
                    target = {
                        "command_id": command.command_id,
                        "action": cmd_action,
                        "target_position": target_pos,
                        "duration_seconds": duration,
                        "confirm_by": (real + timedelta(seconds=duration + 6)).isoformat(),
                    }
                    self.repo.save_command(command)
                    self.repo.save_device_action(CURTAIN_ID, request["id"], "dispatched", target)
                    self.repo.audit(
                        "curtain_command_dispatched",
                        {
                            "device_id": CURTAIN_ID,
                            "request_id": request["id"],
                            "command_id": command.command_id,
                            "action": cmd_action,
                            "target_position": target_pos,
                            "source": payload.get("source", "ui"),
                        },
                    )
                    if not self.transport.publish("command", command):
                        raise ValueError("窗簾命令未能送出")
            except (ValueError, TypeError, KeyError, sqlite3.IntegrityError) as error:
                self.repo.finish_request(request["id"], "error", str(error))
                existing = self.repo.device_action(request["id"])
                if existing:
                    self.repo.save_device_action(CURTAIN_ID, request["id"], "unknown", existing["data"])

    def tick(self, real: datetime | None = None) -> None:
        now_real = aware(real or utcnow())
        self.ingest(now_real)
        self.reconcile(now_real)
        curtain_service.evaluate_due_schedules(self.repo, real=now_real)
        self.process_requests(now_real)
