"""Persistent virtual smart TV service, NL command parser, and queued compat router."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import logging
import os
import re
import time
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from smart_home_energy.core.config import HemsSettings, Settings
from smart_home_energy.core.domain import TAIPEI, aware, decode, encode, utcnow
from smart_home_energy.core.service_lock import service_lock
from smart_home_energy.devices.tv.domain import (
    INPUT_SOURCES,
    PLAYBACK_STATES,
    TV_ID,
    InputSource,
    PlaybackState,
    TVCommand,
    TVResult,
    TVState,
    fresh,
    power_w,
)
from smart_home_energy.devices.washer.service import WasherTransport
from smart_home_energy.storage.repository import Repository
from smart_home_energy.transport.simulator import integrate_energy

MAX_INTEGRATION_SECONDS = 60.0


class VirtualTV:
    """Persistent virtual smart TV; its MQTT/Matter reported state is the source of truth."""

    def __init__(self, repo: Repository, real: datetime | None = None):
        self.repo = repo
        real = aware(real or utcnow())
        previous = repo.meta("tv_state")
        if previous:
            state = decode(TVState, previous)
            restored = replace(
                state,
                boot_id=uuid4().hex,
                sequence=0,
                observed_at=real,
            )
            self.state = replace(restored, power_w=power_w(restored))
        else:
            initial = TVState(uuid4().hex, 0, real)
            self.state = replace(initial, power_w=power_w(initial))
        with repo.transaction():
            repo.set_meta("tv_state", self.state)

    def tick(self, real: datetime | None = None) -> TVState:
        real = aware(real or utcnow())
        with self.repo.transaction():
            elapsed = (real - self.state.observed_at).total_seconds()
            delta_kwh = integrate_energy(power_w(self.state), elapsed) if 0 < elapsed <= MAX_INTEGRATION_SECONDS else 0.0
            state = replace(
                self.state,
                sequence=self.state.sequence + 1,
                observed_at=real,
                energy_kwh=self.state.energy_kwh + delta_kwh,
            )
            state = replace(state, power_w=power_w(state))
            self.state = state
            self.repo.set_meta("tv_state", state)
            return state

    def handle(self, command: TVCommand, real: datetime | None = None) -> TVResult:
        real = aware(real or utcnow())
        with self.repo.transaction():
            previous = self.repo.meta("tv_command:" + command.command_id)
            if previous:
                if previous["command"] == encode(command):
                    return decode(TVResult, previous["result"])
                return TVResult(
                    command.command_id,
                    command.action_id,
                    False,
                    "命令識別碼已用於其他內容",
                    self.state.boot_id,
                    self.state.state_version,
                )
            self.tick(real)
            try:
                if command.expires_at <= real or command.expected_boot != self.state.boot_id:
                    raise ValueError("命令過期或設備已重新啟動")
                if command.action == "set":
                    if command.expected_state_version != self.state.state_version or command.generation < self.state.generation:
                        raise ValueError("電視設定已更新，舊命令不可覆蓋")
                    power = self.state.power if command.power is None else command.power
                    volume = self.state.volume if command.volume is None else command.volume
                    muted = self.state.muted if command.muted is None else command.muted
                    if command.volume is not None and command.muted is None:
                        muted = False
                    input_source = self.state.input if command.input is None else command.input
                    playback = self.state.playback if command.playback is None else command.playback
                    if not power:
                        playback = "stopped"
                    next_state = replace(
                        self.state,
                        power=power,
                        volume=volume,
                        muted=muted,
                        input=input_source,
                        playback=playback,
                        state_version=self.state.state_version + 1,
                        generation=command.generation,
                        last_command_id=command.command_id,
                        action_id=command.action_id,
                        fault=None,
                    )
                    self.state = replace(next_state, power_w=power_w(next_state))
                    self.repo.set_meta("tv_state", self.state)
                result = TVResult(
                    command.command_id,
                    command.action_id,
                    True,
                    "已受理；請以狀態確認",
                    self.state.boot_id,
                    self.state.state_version,
                )
            except ValueError as error:
                result = TVResult(
                    command.command_id,
                    command.action_id,
                    False,
                    str(error),
                    self.state.boot_id,
                    self.state.state_version,
                )
            self.repo.set_meta("tv_command:" + command.command_id, {"command": encode(command), "result": encode(result)})
            return result


def _logical_now(repo: Any, real: datetime | None = None) -> datetime:
    now_real = aware(real or utcnow())
    if repo is not None:
        return repo.clock().now(now_real).astimezone(TAIPEI)
    return now_real.astimezone(TAIPEI)


def get_status(repo: Any = None) -> dict[str, Any] | None:
    """Return latest reported TV state from SQLite."""
    if repo is None:
        return None
    return repo.device(TV_ID)


def is_fresh_in_repo(repo: Any, real: datetime | None = None) -> tuple[dict[str, Any] | None, bool]:
    data = repo.device(TV_ID) if repo is not None else None
    if not data:
        return None, False
    try:
        state = decode(TVState, data)
    except (ValueError, TypeError, KeyError):
        return data, False
    return data, fresh(state, aware(real or utcnow()))


def parse_tv_command(command: str, current: dict[str, Any] | None = None) -> dict[str, Any]:
    """Parse deterministic TV natural-language command into target fields or status query."""
    text = command.strip()
    if not text:
        raise ValueError("請輸入電視控制指令")
    normalized = text.lower()
    cur_power = bool((current or {}).get("power", False))
    cur_volume = int((current or {}).get("volume", 25))

    if re.search(r"關閉電視|關掉電視|電視關機|關電視|關機|turn\s*off", normalized):
        return {"query_only": False, "power": False}

    target: dict[str, Any] = {"query_only": False}
    if re.search(r"打開電視|開啟電視|電視開機|開電視|開機|turn\s*on", normalized):
        target["power"] = True

    hdmi_match = re.search(r"hdmi\s*[-_#]?\s*([1-4])", normalized, re.I) or re.search(
        r"切換(?:到|至)?\s*(?:訊號源|輸入源|hdmi)?\s*([1-4])", normalized, re.I
    )
    if hdmi_match:
        target["input"] = f"HDMI{hdmi_match.group(1)}"
        if not cur_power:
            target["power"] = True

    volume_text = re.sub(r"hdmi\s*[-_#]?\s*[1-4]", " ", normalized, flags=re.I)
    if re.search(r"音量|聲音|大小聲|調大|調小|調到|調至|設為|設成", volume_text):
        vol_match = re.search(r"(?<!\d)(\d{1,3})(?!\d)", volume_text)
        if vol_match:
            vol = int(vol_match.group(1))
            if not 0 <= vol <= 100:
                raise ValueError("電視音量範圍為 0～100")
            target["volume"] = vol
            target["muted"] = False
            if not cur_power:
                target["power"] = True
        elif re.search(r"大聲一點|調大|增加音量|音量調高", volume_text):
            target["volume"] = min(100, cur_volume + 5)
            target["muted"] = False
            if not cur_power:
                target["power"] = True
        elif re.search(r"小聲一點|調小|降低音量|音量調低", volume_text):
            target["volume"] = max(0, cur_volume - 5)
            target["muted"] = False
            if not cur_power:
                target["power"] = True

    if re.search(r"取消靜音|解除靜音|打開聲音|開啟聲音", normalized):
        target["muted"] = False
    elif re.search(r"靜音|閉嘴|關聲音", normalized):
        target["muted"] = True

    if re.search(r"暫停播放|暫停", normalized):
        if not cur_power and not target.get("power"):
            raise ValueError("請先開啟電視，再控制播放")
        target["playback"] = "paused"
    elif re.search(r"開始播放|繼續播放|播放|繼續", normalized):
        target["playback"] = "playing"
        if not cur_power:
            target["power"] = True
    elif re.search(r"停止播放|停止", normalized):
        if not cur_power and not target.get("power"):
            raise ValueError("請先開啟電視，再控制播放")
        target["playback"] = "stopped"

    if len(target) == 1:
        if re.search(r"狀態|如何|開著嗎|有沒有開", normalized):
            return {"query_only": True}
        raise ValueError("無法辨識電視指令，可嘗試：打開電視、音量調到 30、切換 HDMI 2、靜音")

    return target


class TVUpdateRequest(BaseModel):
    power: bool | None = None
    volume: int | None = Field(default=None, ge=0, le=100)
    muted: bool | None = None
    input: InputSource | None = None
    playback: PlaybackState | None = None


class TVCommandRequest(BaseModel):
    command: str = Field(min_length=1, max_length=200)


def create_tv_router(repo: Any = None) -> APIRouter:
    """Create `/api/tv` router backed by SQLite state and durable request queue."""
    tv_router = APIRouter(prefix="/api/tv", tags=["tv"])

    @tv_router.get("/status")
    def tv_status():
        state, is_fresh = is_fresh_in_repo(repo)
        if state is None:
            return {
                "device_id": TV_ID,
                "power": False,
                "volume": 25,
                "muted": False,
                "input": "HDMI1",
                "playback": "stopped",
                "fresh": False,
            }
        return {**state, "fresh": is_fresh}

    @tv_router.post("/control", status_code=202)
    def tv_control(request: TVUpdateRequest):
        if repo is None:
            raise HTTPException(503, "控制服務資料庫未連接")
        payload = {
            k: v
            for k, v in {
                "power": request.power,
                "volume": request.volume,
                "muted": request.muted,
                "input": request.input,
                "playback": request.playback,
            }.items()
            if v is not None
        }
        if not payload:
            raise HTTPException(400, "至少需指定一項電視控制參數")
        payload.update(
            device_id=TV_ID,
            source="api_compat",
            authorization_ref="api:/api/tv/control",
        )
        req_id = f"compat-tv-{uuid4().hex}"
        repo.submit(req_id, "tv_control", payload)
        return {"request_id": req_id, "status": "pending", "device_id": TV_ID, "target": payload}

    @tv_router.post("/command", status_code=202)
    def tv_command(request: TVCommandRequest):
        if repo is None:
            raise HTTPException(503, "控制服務資料庫未連接")
        current = get_status(repo=repo)
        try:
            parsed = parse_tv_command(request.command, current)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        if parsed.get("query_only"):
            return {"status": current, "message": "已讀取客廳電視狀態。"}
        payload = {k: v for k, v in parsed.items() if k != "query_only"}
        payload.update(
            device_id=TV_ID,
            source="api_compat",
            authorization_ref="api:/api/tv/command",
        )
        req_id = f"compat-tv-{uuid4().hex}"
        repo.submit(req_id, "tv_control", payload)
        return {"request_id": req_id, "status": "pending", "device_id": TV_ID, "target": payload}

    return tv_router


def main():
    logging.basicConfig(level=logging.INFO)
    settings, hems = Settings.from_env(), HemsSettings.from_env()
    path = os.getenv("HEMS_TV_DB", str(hems.device_database) + ".tv")
    other_dbs = {
        os.path.abspath(hems.database),
        os.path.abspath(hems.device_database),
        os.path.abspath(os.getenv("HEMS_AC_DB", str(hems.device_database) + ".ac")),
        os.path.abspath(os.getenv("HEMS_BULB_DB", str(hems.device_database) + ".bulb")),
        os.path.abspath(os.getenv("HEMS_CURTAIN_DB", str(hems.device_database) + ".curtain")),
    }
    if os.path.abspath(path) in other_dbs:
        raise ValueError("電視、窗簾、燈泡、冷氣、洗衣與控制資料庫須分開")
    with service_lock(path + ".lock"):
        tv = VirtualTV(Repository(path))
        transport = WasherTransport(settings, hems.mqtt_root, "device", TV_ID)
        transport.start()
        try:
            while True:
                for _, command in transport.drain():
                    transport.publish("result", tv.handle(command))
                transport.publish("state", tv.tick())
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            transport.stop()


if __name__ == "__main__":
    main()
