"""Validated protocol and Matter WindowCovering unit conversions for the virtual curtain."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math

from smart_home_energy.core.domain import aware, number

CURTAIN_ID = "curtain-1"
STANDBY_POWER_W = 0.5
MOTOR_POWER_W = 30.0


def power_w(state: CurtainState) -> float:
    """Return instantaneous power draw (W) for the given curtain state."""
    return MOTOR_POWER_W if (state.transitioning or state.status == "moving") else STANDBY_POWER_W


def percent_to_lift_100ths(percent: float) -> int:
    """Convert open percent (0=closed, 100=open) to Matter WindowCovering percent100ths (0=open, 10000=closed)."""
    if type(percent) not in (int, float) or not math.isfinite(percent) or not 0 <= percent <= 100:
        raise ValueError("窗簾開度須介於 0 到 100%")
    return max(0, min(10000, round((100.0 - float(percent)) * 100.0)))


def lift_100ths_to_percent(value: int) -> float:
    """Convert Matter WindowCovering percent100ths (0=open, 10000=closed) to open percent (0..100)."""
    if type(value) is not int or not 0 <= value <= 10000:
        raise ValueError("Matter 窗簾位置須介於 0–10000")
    return round(100.0 - value / 100.0, 1)


def fresh(state: CurtainState | None, real: datetime) -> bool:
    return state is not None and -2 <= (real - state.observed_at).total_seconds() <= 10


@dataclass(frozen=True)
class CurtainCommand:
    command_id: str
    action_id: str
    action: str
    expected_boot: str
    expected_state_version: int
    generation: int
    expires_at: datetime
    authorization_ref: str
    target_position: float | None = None
    duration_seconds: float = 2.0
    device_id: str = CURTAIN_ID
    protocol_version: int = 2

    def __post_init__(self):
        aware(self.expires_at)
        if self.device_id != CURTAIN_ID or self.protocol_version != 2 or self.action not in {"set", "stop", "query"}:
            raise ValueError("不支援的窗簾命令")
        if not self.command_id or not self.action_id or not self.expected_boot or not self.authorization_ref:
            raise ValueError("窗簾命令缺少識別碼或授權參照")
        if type(self.expected_state_version) is not int or self.expected_state_version < 0:
            raise ValueError("窗簾狀態版本不合法")
        if type(self.generation) is not int or self.generation < 0:
            raise ValueError("窗簾動作世代不合法")
        if self.target_position is not None:
            if type(self.target_position) not in (int, float) or not math.isfinite(self.target_position) or not 0 <= self.target_position <= 100:
                raise ValueError("窗簾目標位置須介於 0–100%")
        if type(self.duration_seconds) not in (int, float) or not math.isfinite(self.duration_seconds) or not 0 <= self.duration_seconds <= 120:
            raise ValueError("窗簾移動時間須介於 0–120 秒")
        if self.action == "set" and self.target_position is None:
            raise ValueError("窗簾移動命令缺少目標位置")
        if self.action in {"stop", "query"} and self.target_position is not None:
            raise ValueError("停止或查詢命令不能指定目標位置")


@dataclass(frozen=True)
class CurtainResult:
    command_id: str
    action_id: str
    accepted: bool
    message: str
    boot_id: str
    state_version: int
    device_id: str = CURTAIN_ID
    protocol_version: int = 2

    def __post_init__(self):
        if self.device_id != CURTAIN_ID or self.protocol_version != 2 or type(self.accepted) is not bool:
            raise ValueError("窗簾回覆不合法")


@dataclass(frozen=True)
class CurtainState:
    boot_id: str
    sequence: int
    observed_at: datetime
    state_version: int = 0
    generation: int = 0
    position: float = 0.0
    target: float = 0.0
    status: str = "stopped"
    duration_seconds: float = 2.0
    transitioning: bool = False
    last_command_id: str | None = None
    action_id: str | None = None
    fault: str | None = None
    power_w: float = 0.0
    energy_kwh: float = 0.0
    device_id: str = CURTAIN_ID
    protocol_version: int = 2

    def __post_init__(self):
        aware(self.observed_at)
        if self.device_id != CURTAIN_ID or self.protocol_version != 2 or not self.boot_id:
            raise ValueError("窗簾狀態識別不合法")
        if any(type(v) is not int or v < 0 for v in (self.sequence, self.state_version, self.generation)):
            raise ValueError("窗簾序號或版本不合法")
        if self.status not in {"moving", "stopped"} or type(self.transitioning) is not bool:
            raise ValueError("窗簾狀態型別不合法")
        if type(self.position) not in (int, float) or not math.isfinite(self.position) or not 0 <= self.position <= 100:
            raise ValueError("窗簾目前位置不合法")
        if type(self.target) not in (int, float) or not math.isfinite(self.target) or not 0 <= self.target <= 100:
            raise ValueError("窗簾目標位置不合法")
        if type(self.duration_seconds) not in (int, float) or not math.isfinite(self.duration_seconds) or not 0 <= self.duration_seconds <= 120:
            raise ValueError("窗簾移動時間不合法")
        number(self.power_w, "power_w")
        number(self.energy_kwh, "energy_kwh")
