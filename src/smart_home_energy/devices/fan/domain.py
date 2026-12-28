"""Validated protocol, power consumption, and domain models for the virtual smart fan."""

from dataclasses import dataclass
from datetime import datetime

from smart_home_energy.core.domain import aware, number


FAN_ID = "fan-1"
FAN_IDS = ("fan-1", "fan-2")
FAN_NAMES: dict[str, str] = {"fan-1": "1號電風扇", "fan-2": "2號電風扇"}
MIN_SPEED = 1
MAX_SPEED = 5
VALID_MODES = {"normal", "natural", "sleep"}

SPEED_WATTS: dict[int, float] = {
    1: 15.0,
    2: 24.0,
    3: 34.0,
    4: 44.0,
    5: 55.0,
}
OSCILLATE_EXTRA_WATTS = 4.0


def calculate_fan_watts(power: bool, speed: int, oscillate: bool) -> float:
    if not power:
        return 0.0
    if type(speed) is not int or not MIN_SPEED <= speed <= MAX_SPEED:
        raise ValueError(f"電風扇風速檔位須介於 {MIN_SPEED}–{MAX_SPEED} 檔")
    base = SPEED_WATTS[speed]
    return round(base + (OSCILLATE_EXTRA_WATTS if oscillate else 0.0), 1)


@dataclass(frozen=True)
class FanCommand:
    command_id: str
    action_id: str
    action: str
    expected_boot: str
    expected_state_version: int
    generation: int
    expires_at: datetime
    authorization_ref: str
    power: bool | None = None
    speed: int | None = None
    oscillate: bool | None = None
    mode: str | None = None
    timer_minutes: int | None = None
    device_id: str = FAN_ID
    protocol_version: int = 2

    def __post_init__(self):
        aware(self.expires_at)
        if self.device_id not in FAN_IDS or self.protocol_version != 2 or self.action not in {"set", "query"}:
            raise ValueError("不支援的電風扇命令")
        if not self.command_id or not self.action_id or not self.expected_boot or not self.authorization_ref:
            raise ValueError("電風扇命令缺少識別碼或授權參照")
        if type(self.expected_state_version) is not int or self.expected_state_version < 0:
            raise ValueError("電風扇狀態版本不合法")
        if type(self.generation) is not int or self.generation < 0:
            raise ValueError("電風扇動作世代不合法")
        if self.power is not None and type(self.power) is not bool:
            raise ValueError("電風扇開關須為布林值")
        if self.speed is not None and (type(self.speed) is not int or not MIN_SPEED <= self.speed <= MAX_SPEED):
            raise ValueError(f"電風扇風速須介於 {MIN_SPEED}–{MAX_SPEED} 檔")
        if self.oscillate is not None and type(self.oscillate) is not bool:
            raise ValueError("電風扇擺頭設定須為布林值")
        if self.mode is not None and self.mode not in VALID_MODES:
            raise ValueError("電風扇模式僅支援 normal、natural、sleep")
        if self.timer_minutes is not None and (
            type(self.timer_minutes) is not int or not 0 <= self.timer_minutes <= 480
        ):
            raise ValueError("電風扇定時器須介於 0–480 分鐘")

        has_target = any(
            v is not None for v in (self.power, self.speed, self.oscillate, self.mode, self.timer_minutes)
        )
        if self.action == "set" and not has_target:
            raise ValueError("電風扇命令缺少目標設定")
        if self.action == "query" and has_target:
            raise ValueError("查詢命令不能修改電風扇狀態")


@dataclass(frozen=True)
class FanResult:
    command_id: str
    action_id: str
    accepted: bool
    message: str
    boot_id: str
    state_version: int
    device_id: str = FAN_ID
    protocol_version: int = 2

    def __post_init__(self):
        if self.device_id not in FAN_IDS or self.protocol_version != 2 or type(self.accepted) is not bool:
            raise ValueError("電風扇回覆不合法")


@dataclass(frozen=True)
class FanState:
    boot_id: str
    sequence: int
    observed_at: datetime
    state_version: int = 0
    generation: int = 0
    power: bool = False
    speed: int = 2
    oscillate: bool = False
    mode: str = "normal"
    timer_minutes: int = 0
    timer_ends_at: datetime | None = None
    power_w: float = 0.0
    energy_kwh: float = 0.0
    last_command_id: str | None = None
    action_id: str | None = None
    fault: str | None = None
    device_id: str = FAN_ID
    protocol_version: int = 2

    def __post_init__(self):
        aware(self.observed_at)
        if self.timer_ends_at is not None:
            aware(self.timer_ends_at)
        if self.device_id not in FAN_IDS or self.protocol_version != 2 or not self.boot_id:
            raise ValueError("電風扇狀態識別不合法")
        if any(type(v) is not int or v < 0 for v in (self.sequence, self.state_version, self.generation)):
            raise ValueError("電風扇序號或版本不合法")
        if type(self.power) is not bool or type(self.oscillate) is not bool:
            raise ValueError("電風扇開關或擺頭型別不合法")
        if type(self.speed) is not int or not MIN_SPEED <= self.speed <= MAX_SPEED:
            raise ValueError(f"電風扇風速須介於 {MIN_SPEED}–{MAX_SPEED} 檔")
        if self.mode not in VALID_MODES:
            raise ValueError("電風扇模式不合法")
        if type(self.timer_minutes) is not int or self.timer_minutes < 0:
            raise ValueError("電風扇定時時間不合法")
        number(self.power_w, "power_w")
        number(self.energy_kwh, "energy_kwh")