"""Resident controller for smart TV actions with MQTT/Matter feedback confirmation."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import sqlite3
from uuid import uuid4

from smart_home_energy.core.domain import aware, decode, utcnow
from smart_home_energy.devices.tv.domain import TV_ID, TVCommand, TVState, fresh

TV_REQUEST_KINDS = {"tv_control"}


class TVController:
    """Processes durable TV control requests via MQTT/Matter and confirms device feedback."""

    def __init__(self, repo, transport):
        self.repo = repo
        self.transport = transport

    def state(self) -> TVState | None:
        data = self.repo.device(TV_ID)
        if not data:
            return None
        try:
            return decode(TVState, data)
        except (ValueError, TypeError, KeyError):
            return None

    def finish(self, action: dict, status: str, message: str) -> None:
        self.repo.save_device_action(TV_ID, action["request_id"], status, action["data"])
        self.repo.finish_request(action["request_id"], "done" if status == "confirmed" else "error", message)

    def ingest(self, real: datetime) -> None:
        for kind, item in self.transport.drain():
            if item.device_id != TV_ID:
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
                        self.repo.save_device_action(TV_ID, item.action_id, "accepted", action["data"])

    def reconcile(self, real: datetime) -> None:
        action = self.repo.active_device_action(TV_ID)
        if not action:
            return
        target = action["data"]
        state = self.state()
        if state and fresh(state, real) and state.action_id == action["request_id"] and state.last_command_id == target["command_id"]:
            if (
                state.power == target["power"]
                and state.volume == target["volume"]
                and state.muted == target["muted"]
                and state.input == target["input"]
                and state.playback == target["playback"]
            ):
                self.finish(action, "confirmed", target.get("summary") or "電視已達到設定並回報狀態")
                return
        if datetime.fromisoformat(target["confirm_by"]) <= real:
            self.finish(action, "unknown", "電視狀態未確認，請查核設備")

    def process_requests(self, real: datetime) -> None:
        with self.repo.transaction() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT rowid AS sequence,id,kind,payload FROM requests WHERE kind IN ('tv_control','create_household') ORDER BY rowid"
                )
            ]
        roots: dict[str, int] = {}
        for row in rows:
            if row["kind"] == "create_household":
                roots[str(json.loads(row["payload"]).get("root_id") or "")] = row["sequence"]
        ranks: dict[str, int] = {}
        for row in rows:
            if row["kind"] != "tv_control":
                continue
            payload = json.loads(row["payload"])
            ref = str(payload.get("authorization_ref") or "")
            root = ref.removeprefix("household:") if payload.get("source") == "TV Agent" and ref.startswith("household:") else None
            ranks[row["id"]] = roots.get(root, row["sequence"]) if root else row["sequence"]
        newest = max(ranks.values(), default=0)

        for request in self.repo.pending_requests():
            if request["kind"] not in TV_REQUEST_KINDS or self.repo.device_action(request["id"]):
                continue
            if ranks.get(request["id"], 0) < newest:
                self.repo.save_device_action(TV_ID, request["id"], "superseded", {})
                self.repo.finish_request(request["id"], "error", "已被較新的電視指令取代")
                continue
            active = self.repo.active_device_action(TV_ID)
            if active:
                state = self.state()
                if (
                    ranks.get(active["request_id"], 0) < newest
                    and state
                    and fresh(state, real)
                    and state.last_command_id == active["data"].get("command_id")
                ):
                    self.finish(active, "superseded", "已被較新的電視指令取代")
                else:
                    return
            try:
                with self.repo.transaction():
                    payload = json.loads(request["payload"])
                    state = self.state()
                    if not fresh(state, real) or not self.transport.connected:
                        raise ValueError("電視或傳輸尚未提供新鮮狀態")
                    power = payload.get("power")
                    volume = payload.get("volume")
                    muted = payload.get("muted")
                    input_source = payload.get("input")
                    playback = payload.get("playback")
                    if all(val is None for val in (power, volume, muted, input_source, playback)):
                        raise ValueError("tv_control 至少需指定一項電視控制參數")
                    desired_power = state.power if power is None else bool(power)
                    desired_volume = state.volume if volume is None else int(volume)
                    desired_muted = state.muted if muted is None else bool(muted)
                    if volume is not None and muted is None:
                        desired_muted = False
                    desired_input = state.input if input_source is None else str(input_source)
                    desired_playback = state.playback if playback is None else str(playback)
                    if not desired_power:
                        desired_playback = "stopped"

                    command = TVCommand(
                        uuid4().hex,
                        request["id"],
                        "set",
                        state.boot_id,
                        state.state_version,
                        state.generation + 1,
                        real + timedelta(seconds=10),
                        "request:" + request["id"],
                        power=power,
                        volume=int(volume) if volume is not None else None,
                        muted=muted,
                        input=input_source,
                        playback=playback,
                    )
                    changes: list[str] = []
                    if power is True:
                        changes.append("開啟電視")
                    elif power is False:
                        changes.append("關閉電視（進入待機）")
                    if input_source is not None:
                        changes.append(f"切換至 {desired_input}")
                    if volume is not None:
                        changes.append(f"音量調整至 {desired_volume}%")
                    if muted is True:
                        changes.append("開啟靜音")
                    elif muted is False and volume is None:
                        changes.append("解除靜音")
                    if playback is not None and desired_power:
                        labels = {"playing": "開始播放", "paused": "已暫停播放", "stopped": "已停止播放"}
                        changes.append(labels[desired_playback])
                    summary = (
                        "客廳電視已確認：" + "、".join(changes)
                        if changes
                        else f"客廳電視狀態已確認（訊號源 {desired_input}，音量 {desired_volume}%）"
                    )
                    target = {
                        "command_id": command.command_id,
                        "power": desired_power,
                        "volume": desired_volume,
                        "muted": desired_muted,
                        "input": desired_input,
                        "playback": desired_playback,
                        "summary": summary,
                        "confirm_by": (real + timedelta(seconds=6)).isoformat(),
                    }
                    self.repo.save_command(command)
                    self.repo.save_device_action(TV_ID, request["id"], "dispatched", target)
                    self.repo.audit(
                        "tv_control",
                        {
                            "device_id": TV_ID,
                            "request_id": request["id"],
                            "command_id": command.command_id,
                            "source": payload.get("source", "ui"),
                            "target": {
                                "power": desired_power,
                                "volume": desired_volume,
                                "muted": desired_muted,
                                "input": desired_input,
                                "playback": desired_playback,
                            },
                        },
                    )
                    if not self.transport.publish("command", command):
                        raise ValueError("電視命令未能送出")
            except (ValueError, TypeError, KeyError, sqlite3.IntegrityError) as error:
                self.repo.finish_request(request["id"], "error", str(error))
                existing = self.repo.device_action(request["id"])
                if existing:
                    self.repo.save_device_action(TV_ID, request["id"], "unknown", existing["data"])

    def tick(self, real: datetime | None = None) -> None:
        now_real = aware(real or utcnow())
        self.ingest(now_real)
        self.reconcile(now_real)
        self.process_requests(now_real)
