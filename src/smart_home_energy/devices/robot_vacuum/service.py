"""Persistent virtual robot vacuum device service and HTTP compatibility router."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import logging
import os
import time
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from smart_home_energy.core.config import HemsSettings, Settings
from smart_home_energy.core.domain import aware, decode, encode, utcnow
from smart_home_energy.core.service_lock import service_lock
from smart_home_energy.devices.robot_vacuum.domain import (
    MODES,
    ROBOT_VACUUM_ID,
    RobotVacuumCommand,
    RobotVacuumMode,
    RobotVacuumResult,
    RobotVacuumState,
    fresh,
)
from smart_home_energy.devices.washer.service import WasherTransport
from smart_home_energy.storage.repository import Repository
from smart_home_energy.transport.simulator import integrate_energy


RETURN_SECONDS = 12.0
MAX_INTEGRATION_SECONDS = 60.0

DRAIN_RATES: dict[str, float] = {
    "quiet": 0.025,
    "standard": 0.04,
    "strong": 0.065,
}

POWER_RATES: dict[str, float] = {
    "quiet": 18.0,
    "standard": 28.0,
    "strong": 42.0,
}


class VirtualRobotVacuum:
    """Persistent virtual robot vacuum."""

    def __init__(
        self,
        repo: Repository,
        real: datetime | None = None,
    ):
        self.repo = repo
        real = aware(real or utcnow())

        previous = repo.meta("robot_vacuum_state")

        if previous:
            old = decode(RobotVacuumState, previous)
            interrupted = old.status in {"cleaning", "returning"}
            self.state = replace(
                old,
                boot_id=uuid4().hex,
                sequence=0,
                observed_at=real,
                updated_at=real,
                status="paused" if interrupted else old.status,
                power=False if interrupted else old.power,
                dock_connected=False if interrupted else old.dock_connected,
                power_w=2.0 if interrupted else old.power_w,
                fault="設備重新啟動，清掃已暫停" if interrupted else old.fault,
            )
        else:
            self.state = RobotVacuumState(
                boot_id=uuid4().hex,
                sequence=0,
                observed_at=real,
                updated_at=real,
                battery=100.0,
                status="docked",
                mode="standard",
                dock_connected=True,
            )

        self._last_tick = real
        self._return_at: datetime | None = None

        with repo.transaction():
            repo.set_meta("robot_vacuum_state", self.state)

    def tick(self, real: datetime | None = None) -> RobotVacuumState:
        real = aware(real or utcnow())

        with self.repo.transaction():
            raw_elapsed = (real - self._last_tick).total_seconds()
            elapsed = max(0.0, min(5.0, raw_elapsed))
            energy_elapsed = (real - self.state.observed_at).total_seconds()
            delta_kwh = (
                integrate_energy(self.state.power_w, energy_elapsed)
                if 0 < energy_elapsed <= MAX_INTEGRATION_SECONDS
                else 0.0
            )
            self._last_tick = real

            state = replace(
                self.state,
                sequence=self.state.sequence + 1,
                observed_at=real,
                updated_at=real,
                energy_kwh=self.state.energy_kwh + delta_kwh,
            )

            # Cleaning
            if state.status == "cleaning":
                battery = max(
                    0.0,
                    state.battery - elapsed * DRAIN_RATES[state.mode],
                )
                progress = min(100.0, state.progress + elapsed * 0.35)
                area = state.cleaned_area_m2 + elapsed * 0.035

                if battery <= 5 or progress >= 100:
                    self._return_at = real + timedelta(seconds=RETURN_SECONDS)
                    state = replace(
                        state,
                        battery=battery,
                        progress=progress,
                        cleaned_area_m2=area,
                        status="returning",
                        power=True,
                        power_w=8.0,
                        dock_connected=False,
                    )
                else:
                    state = replace(
                        state,
                        battery=battery,
                        progress=progress,
                        cleaned_area_m2=area,
                        power=True,
                        power_w=POWER_RATES[state.mode],
                        dock_connected=False,
                    )

            # Returning to dock
            elif state.status == "returning":
                if self._return_at is None:
                    self._return_at = real + timedelta(seconds=RETURN_SECONDS)
                if real >= self._return_at:
                    self._return_at = None
                    state = replace(
                        state,
                        status="charging",
                        power=True,
                        power_w=3.0,
                        dock_connected=True,
                    )
                else:
                    state = replace(
                        state,
                        power=True,
                        power_w=8.0,
                        dock_connected=False,
                    )

            # Charging
            elif state.status == "charging":
                battery = min(100.0, state.battery + elapsed * 0.14)
                if battery >= 100:
                    state = replace(
                        state,
                        battery=100.0,
                        status="docked",
                        power=False,
                        power_w=0.0,
                        dock_connected=True,
                    )
                else:
                    state = replace(
                        state,
                        battery=battery,
                        power=True,
                        power_w=3.0,
                        dock_connected=True,
                    )

            # Paused
            elif state.status == "paused":
                state = replace(
                    state,
                    power=False,
                    power_w=2.0,
                    dock_connected=False,
                )

            # Docked
            else:
                state = replace(
                    state,
                    power=False,
                    power_w=0.0,
                    dock_connected=True,
                )

            self.state = state
            self.repo.set_meta("robot_vacuum_state", state)
            return state

    def handle(
        self,
        command: RobotVacuumCommand,
        real: datetime | None = None,
    ) -> RobotVacuumResult:
        real = aware(real or utcnow())

        with self.repo.transaction():
            key = "robot_vacuum_command:" + command.command_id
            previous = self.repo.meta(key)

            if previous:
                if previous["command"] == encode(command):
                    return decode(RobotVacuumResult, previous["result"])
                return RobotVacuumResult(
                    command.command_id,
                    command.action_id,
                    False,
                    "命令識別碼已被使用",
                    self.state.boot_id,
                    self.state.state_version,
                )

            self.tick(real)

            try:
                if command.expires_at <= real:
                    raise ValueError("命令已過期")

                if command.expected_boot != self.state.boot_id:
                    raise ValueError("設備已重新啟動，請重新操作")

                if command.action == "set":
                    if (
                        command.expected_state_version != self.state.state_version
                        or command.generation < self.state.generation
                    ):
                        raise ValueError("設備狀態已更新，請重新操作")

                    state = self.state
                    changes: dict = {}

                    effective_mode = state.mode
                    if command.mode is not None:
                        if command.mode not in MODES:
                            raise ValueError("清掃模式不合法")
                        effective_mode = command.mode
                        changes["mode"] = command.mode

                    if command.operation == "start":
                        if state.battery < 10:
                            raise ValueError("電量不足，無法開始清掃")
                        self._return_at = None
                        changes.update(
                            status="cleaning",
                            power=True,
                            progress=0.0 if state.progress >= 100 else state.progress,
                            power_w=POWER_RATES[effective_mode],
                            dock_connected=False,
                            fault=None,
                        )
                    elif command.operation == "pause":
                        if state.status != "cleaning":
                            raise ValueError("目前沒有正在執行的清掃任務")
                        changes.update(
                            status="paused",
                            power=False,
                            power_w=2.0,
                            dock_connected=False,
                        )
                    elif command.operation == "dock":
                        if state.status not in {"docked", "charging"}:
                            self._return_at = real + timedelta(seconds=RETURN_SECONDS)
                            changes.update(
                                status="returning",
                                power=True,
                                power_w=8.0,
                                dock_connected=False,
                            )
                    elif command.operation == "mode":
                        if state.status == "cleaning":
                            changes["power_w"] = POWER_RATES[effective_mode]

                    changes.update(
                        state_version=state.state_version + 1,
                        generation=command.generation,
                        last_command_id=command.command_id,
                        action_id=command.action_id,
                        updated_at=real,
                        fault=None,
                    )

                    self.state = replace(state, **changes)
                    self.repo.set_meta("robot_vacuum_state", self.state)

                result = RobotVacuumResult(
                    command.command_id,
                    command.action_id,
                    True,
                    "掃地機器人已接受指令",
                    self.state.boot_id,
                    self.state.state_version,
                )

            except ValueError as error:
                result = RobotVacuumResult(
                    command.command_id,
                    command.action_id,
                    False,
                    str(error),
                    self.state.boot_id,
                    self.state.state_version,
                )

            self.repo.set_meta(
                key,
                {
                    "command": encode(command),
                    "result": encode(result),
                },
            )
            return result


# ==========================================
# HTTP API
# ==========================================


class RobotVacuumControlRequest(BaseModel):
    action: Literal["start", "pause", "dock", "mode"]
    value: RobotVacuumMode | None = None


def create_robot_vacuum_router(repo: Repository) -> APIRouter:
    """Create `/api/robot-vacuum` router backed by SQLite state and durable request queue."""
    router = APIRouter(
        prefix="/api/robot-vacuum",
        tags=["robot-vacuum"],
    )

    @router.get("/status")
    def status():
        data = repo.device(ROBOT_VACUUM_ID)
        if not data:
            return {
                "device_id": ROBOT_VACUUM_ID,
                "status": "docked",
                "fresh": False,
            }
        try:
            state = decode(RobotVacuumState, data)
            is_fresh = fresh(state, utcnow())
        except (ValueError, TypeError, KeyError):
            is_fresh = False
        return {
            **data,
            "fresh": is_fresh,
        }

    @router.post("/control", status_code=202)
    def control(request: RobotVacuumControlRequest):
        if request.action == "mode" and request.value is None:
            raise HTTPException(400, "請選擇清掃模式")

        payload: dict[str, object] = {
            "device_id": ROBOT_VACUUM_ID,
            "source": "api_compat",
            "authorization_ref": "api:/api/robot-vacuum/control",
        }
        if request.action != "mode":
            payload["action"] = request.action
        if request.value is not None:
            payload["mode"] = request.value

        request_id = f"compat-robot-vacuum-{uuid4().hex}"
        repo.submit(request_id, "set_robot_vacuum", payload)
        return {
            "request_id": request_id,
            "status": "queued",
            "device_id": ROBOT_VACUUM_ID,
            "target": payload,
        }

    return router


# ==========================================
# MQTT Virtual Device Service
# ==========================================


def main():
    logging.basicConfig(level=logging.INFO)

    settings = Settings.from_env()
    hems = HemsSettings.from_env()

    path = os.getenv(
        "HEMS_ROBOT_VACUUM_DB",
        str(hems.device_database) + ".robot-vacuum",
    )

    other_dbs = {
        os.path.abspath(hems.database),
        os.path.abspath(hems.device_database),
        os.path.abspath(
            os.getenv("HEMS_AC_DB", str(hems.device_database) + ".ac")
        ),
        os.path.abspath(
            os.getenv("HEMS_BULB_DB", str(hems.device_database) + ".bulb")
        ),
        os.path.abspath(
            os.getenv("HEMS_CURTAIN_DB", str(hems.device_database) + ".curtain")
        ),
        os.path.abspath(
            os.getenv("HEMS_TV_DB", str(hems.device_database) + ".tv")
        ),
        os.path.abspath(
            os.getenv("HEMS_FAN_DB", str(hems.device_database) + ".fan")
        ),
    }

    if os.path.abspath(path) in other_dbs:
        raise ValueError("掃地機器人必須使用獨立資料庫")

    with service_lock(path + ".lock"):
        device = Repository(path)
        vacuum = VirtualRobotVacuum(device)
        transport = WasherTransport(
            settings,
            hems.mqtt_root,
            "device",
            ROBOT_VACUUM_ID,
        )
        transport.start()
        try:
            while True:
                for _, command in transport.drain():
                    transport.publish("result", vacuum.handle(command))
                transport.publish("state", vacuum.tick())
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            transport.stop()


if __name__ == "__main__":
    main()
