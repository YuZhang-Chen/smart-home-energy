
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Literal

from smart_home_energy.core.domain import aware, number


ROBOT_VACUUM_ID = "robot-vacuum-1"

RobotVacuumMode = Literal["quiet", "standard", "strong"]
RobotVacuumStatus = Literal[
    "docked", "charging", "cleaning", "paused", "returning"
]

MODES = ("quiet", "standard", "strong")
STATUSES = ("docked", "charging", "cleaning", "paused", "returning")


@dataclass(frozen=True)
class RobotVacuumCommand:
    command_id: str
    action_id: str
    action: str
    expected_boot: str
    expected_state_version: int
    generation: int
    expires_at: datetime
    authorization_ref: str
    operation: str | None = None
    mode: RobotVacuumMode | None = None
    device_id: str = ROBOT_VACUUM_ID
    protocol_version: int = 2

    def __post_init__(self):
        aware(self.expires_at)

        if self.device_id != ROBOT_VACUUM_ID or self.protocol_version != 2:
            raise ValueError("掃地機器人協議識別不符")

        if self.action not in {"set", "query"}:
            raise ValueError("不支援的掃地機器人命令")

        if not all((
            self.command_id,
            self.action_id,
            self.expected_boot,
            self.authorization_ref,
        )):
            raise ValueError("命令缺少必要識別資料")

        if type(self.expected_state_version) is not int or self.expected_state_version < 0:
            raise ValueError("狀態版本不合法")

        if type(self.generation) is not int or self.generation < 0:
            raise ValueError("命令世代不合法")

        if self.action == "set":
            if self.operation not in {"start", "pause", "dock", "mode"}:
                raise ValueError("不支援的操作")

            if self.operation == "mode":
                if self.mode not in MODES:
                    raise ValueError("清掃模式不合法")
            elif self.mode is not None and self.mode not in MODES:
                raise ValueError("清掃模式不合法")

        elif self.operation is not None or self.mode is not None:
            raise ValueError("查詢命令不可包含控制目標")


@dataclass(frozen=True)
class RobotVacuumResult:
    command_id: str
    action_id: str
    accepted: bool
    message: str
    boot_id: str
    state_version: int
    device_id: str = ROBOT_VACUUM_ID
    protocol_version: int = 2

    def __post_init__(self):
        if self.device_id != ROBOT_VACUUM_ID or self.protocol_version != 2:
            raise ValueError("掃地機器人回覆識別不符")

        if type(self.accepted) is not bool:
            raise ValueError("命令回覆狀態不合法")


@dataclass(frozen=True)
class RobotVacuumState:
    boot_id: str
    sequence: int
    observed_at: datetime
    updated_at: datetime

    state_version: int = 0
    generation: int = 0

    power: bool = False
    status: RobotVacuumStatus = "docked"
    mode: RobotVacuumMode = "standard"

    battery: float = 100.0
    progress: float = 0.0
    cleaned_area_m2: float = 0.0
    power_w: float = 0.0
    energy_kwh: float = 0.0

    dock_connected: bool = True

    last_command_id: str | None = None
    action_id: str | None = None
    fault: str | None = None

    device_id: str = ROBOT_VACUUM_ID
    protocol_version: int = 2

    def __post_init__(self):
        aware(self.observed_at)
        aware(self.updated_at)

        if self.device_id != ROBOT_VACUUM_ID or self.protocol_version != 2:
            raise ValueError("掃地機器人狀態識別不符")

        if not self.boot_id:
            raise ValueError("設備 boot_id 不可為空")

        for value in (self.sequence, self.state_version, self.generation):
            if type(value) is not int or value < 0:
                raise ValueError("設備序號或版本不合法")

        if type(self.power) is not bool or type(self.dock_connected) is not bool:
            raise ValueError("設備布林狀態不合法")

        if self.status not in STATUSES or self.mode not in MODES:
            raise ValueError("設備狀態或模式不合法")

        values = (
            self.battery,
            self.progress,
            self.cleaned_area_m2,
            self.power_w,
        )

        if any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            for value in values
        ):
            raise ValueError("設備數值不合法")

        if not 0 <= self.battery <= 100:
            raise ValueError("電池電量須介於 0～100")

        if not 0 <= self.progress <= 100:
            raise ValueError("清掃進度須介於 0～100")

        if self.cleaned_area_m2 < 0 or self.power_w < 0:
            raise ValueError("清掃面積或功率不合法")
        number(self.energy_kwh, "energy_kwh")


def fresh(
    state: RobotVacuumState | None,
    real: datetime,
) -> bool:
    return (
        state is not None
        and -2 <= (real - state.observed_at).total_seconds() <= 10
    )
