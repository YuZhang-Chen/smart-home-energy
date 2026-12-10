
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import logging
import os
import time
from threading import Lock
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from smart_home_energy.core.config import HemsSettings, Settings
from smart_home_energy.core.domain import aware, decode, encode, utcnow
from smart_home_energy.core.service_lock import service_lock

from smart_home_energy.devices.robot_vacuum.domain import (
    ROBOT_VACUUM_ID,
    RobotVacuumCommand,
    RobotVacuumResult,
    RobotVacuumState,
    RobotVacuumMode,
    fresh,
)

from smart_home_energy.devices.washer.service import WasherTransport
from smart_home_energy.storage.repository import Repository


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
                fault=(
                    "設備重新啟動，清掃已暫停"
                    if interrupted else old.fault
                ),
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

    def tick(
        self,
        real: datetime | None = None,
    ) -> RobotVacuumState:

        real = aware(real or utcnow())

        with self.repo.transaction():

            elapsed = max(
                0.0,
                min(
                    5.0,
                    (real - self._last_tick).total_seconds(),
                ),
            )

            self._last_tick = real

            state = replace(
                self.state,
                sequence=self.state.sequence + 1,
                observed_at=real,
                updated_at=real,
            )

            # Cleaning
            if state.status == "cleaning":

                drain_rates = {
                    "quiet": 0.025,
                    "standard": 0.04,
                    "strong": 0.065,
                }

                power_rates = {
                    "quiet": 18.0,
                    "standard": 28.0,
                    "strong": 42.0,
                }

                battery = max(
                    0.0,
                    state.battery - elapsed * drain_rates[state.mode],
                )

                progress = min(
                    100.0,
                    state.progress + elapsed * 0.35,
                )

                area = (
                    state.cleaned_area_m2
                    + elapsed * 0.035
                )

                if battery <= 5 or progress >= 100:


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
                        power_w=power_rates[state.mode],
                        dock_connected=False,
                    )

            # Returning to dock
            elif state.status == "returning":
                # 尚未收到實際停靠訊號，持續保持回充狀態
                state = replace(
                    state,
                    power=True,
                    power_w=8.0,
                    dock_connected=False,
                )

            # Charging
            elif state.status == "charging":

                battery = min(
                    100.0,
                    state.battery + elapsed * 0.14,
                )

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

            self.repo.set_meta(
                "robot_vacuum_state",
                state,
            )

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
                    return decode(
                        RobotVacuumResult,
                        previous["result"],
                    )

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
                        command.expected_state_version
                        != self.state.state_version
                        or command.generation < self.state.generation
                    ):
                        raise ValueError("設備狀態已更新，請重新操作")

                    state = self.state
                    changes = {}

                    if command.operation == "start":

                        if state.battery < 10:
                            raise ValueError("電量不足，無法開始清掃")

                        # 使用者明確要求開始清掃時，允許中止卡住的回充狀態。
                        # 不得將 returning 永久視為不可開始的狀態。
                        self._return_at = None

                        changes.update(
                            status="cleaning",
                            power=True,
                            progress=(
                                0.0 if state.progress >= 100
                                else state.progress
                            ),
                            power_w=28.0,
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

                            changes.update(
                                status="returning",
                                power=True,
                                power_w=8.0,
                                dock_connected=False,
                            )


                    elif command.operation == "arrived":

                        if state.status != "returning":
                            raise ValueError("設備目前不在返回充電座狀態")

                        changes.update(
                            status="charging",
                            power=True,
                            power_w=3.0,
                            dock_connected=True,
                        )
                        self._return_at = None

                    elif command.operation == "mode":

                        if command.mode not in {"quiet", "standard", "strong"}:
                            raise ValueError("清掃模式不合法")

                        changes["mode"] = command.mode

                    
                    changes.update(
                        state_version=state.state_version + 1,
                        generation=command.generation,
                        last_command_id=command.command_id,
                        action_id=command.action_id,
                        updated_at=real,
                        fault=None,
                    )

                    self.state = replace(
                        state,
                        **changes,
                    )


                    self.repo.set_meta(
                        "robot_vacuum_state",
                        self.state,
                    )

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
    action: Literal["start", "pause", "dock", "mode", "arrived"]
    value: RobotVacuumMode | None = None


def create_robot_vacuum_router(
    repo: Repository,
    hems: HemsSettings,
) -> APIRouter:

    router = APIRouter(
        prefix="/api/robot-vacuum",
        tags=["robot-vacuum"],
    )

    settings = Settings.from_env()

    # 控制端 MQTT 長連線：避免每次按按鈕都重新建立連線。
    transport = WasherTransport(
        settings,
        hems.mqtt_root,
        "control",
        ROBOT_VACUUM_ID,
    )
    transport.start()
    control_lock = Lock()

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

        data = repo.device(ROBOT_VACUUM_ID)

        if not data:
            raise HTTPException(
                503,
                "掃地機器人尚未回報狀態",
            )

        try:
            state = decode(RobotVacuumState, data)
        except (ValueError, TypeError, KeyError) as error:
            raise HTTPException(
                503,
                "掃地機器人狀態資料不合法",
            ) from error

        if not fresh(state, utcnow()):
            raise HTTPException(
                503,
                "掃地機器人尚未連線，請確認設備服務",
            )

        if request.action == "mode" and request.value is None:
            raise HTTPException(400, "請選擇清掃模式")

        if request.action != "mode" and request.value is not None:
            raise HTTPException(400, "此操作不需要清掃模式")

        if request.action == "start" and state.battery < 10:
            raise HTTPException(409, "電量不足，無法開始清掃")

        with control_lock:

            try:
                connect_deadline = time.monotonic() + 2.5

                while (
                    not transport.connected
                    and time.monotonic() < connect_deadline
                ):
                    time.sleep(0.02)

                if not transport.connected:
                    raise HTTPException(
                        503,
                        "無法連接 MQTT Broker",
                    )

                command = RobotVacuumCommand(
                    command_id=uuid4().hex,
                    action_id=uuid4().hex,
                    action="set",
                    expected_boot=state.boot_id,
                    expected_state_version=state.state_version,
                    generation=state.generation + 1,
                    expires_at=utcnow() + timedelta(seconds=15),
                    authorization_ref="api:/api/robot-vacuum/control",
                    operation=request.action,
                    mode=request.value,
                )

                if not transport.publish("command", command):
                    raise HTTPException(
                        503,
                        "MQTT 指令發送失敗",
                    )

                # 等待設備確認；MQTT 連線保持常駐，不再每次重新握手。
                result = None
                deadline = time.monotonic() + 2.0

                while time.monotonic() < deadline:
                    for kind, item in transport.drain():
                        if (
                            kind == "result"
                            and item.command_id == command.command_id
                        ):
                            result = item
                            break

                    if result is not None:
                        break

                    time.sleep(0.02)

                if result is None:
                    raise HTTPException(
                        504,
                        "設備沒有在期限內回覆，請檢查 MQTT 設備服務",
                    )

                if not result.accepted:
                    raise HTTPException(409, result.message)

                return {
                    "request_id": command.action_id,
                    "status": "accepted",
                    "device_id": ROBOT_VACUUM_ID,
                    "message": result.message,
                }

            except HTTPException:
                raise
            except Exception as error:
                logging.exception("Robot vacuum control failed")
                raise HTTPException(
                    503,
                    "掃地機器人控制服務暫時無法使用",
                ) from error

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
    }

    if os.path.abspath(path) in other_dbs:
        raise ValueError("掃地機器人必須使用獨立資料庫")

    with service_lock(path + ".lock"):

        shared = Repository(hems.database)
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

                # 接收控制命令
                for _, command in transport.drain():

                    result = vacuum.handle(command)

                    transport.publish("result", result)

                # 更新設備狀態
                state = vacuum.tick()

                # 寫回主要家庭資料庫
                shared.save_device(state)

                # MQTT 狀態回報
                transport.publish("state", state)

                time.sleep(1)

        except KeyboardInterrupt:
            pass

        finally:
            transport.stop()


if __name__ == "__main__":
    main()
