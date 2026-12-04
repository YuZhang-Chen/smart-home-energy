"""Validated protocol and Matter BasicVideoPlayer conversions for the virtual smart TV."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from smart_home_energy.core.domain import aware, number

TV_ID = "tv-1"
INPUT_SOURCES = ("HDMI1", "HDMI2", "HDMI3", "HDMI4")
PLAYBACK_STATES = ("playing", "paused", "stopped")
InputSource = Literal["HDMI1", "HDMI2", "HDMI3", "HDMI4"]
PlaybackState = Literal["playing", "paused", "stopped"]

INPUT_TO_MATTER_INDEX = {name: idx for idx, name in enumerate(INPUT_SOURCES)}
PLAYBACK_TO_MATTER_STATE = {"playing": 0, "paused": 1, "stopped": 2}

STANDBY_POWER_W = 0.5
IDLE_ACTIVE_POWER_W = 55.0
PLAYING_POWER_W = 80.0
VOLUME_POWER_PER_UNIT_W = 0.05


def power_w(state: TVState) -> float:
    """Return instantaneous power draw (W) for the given TV state."""
    if not state.power:
        return STANDBY_POWER_W
    base = PLAYING_POWER_W if state.playback == "playing" else IDLE_ACTIVE_POWER_W
    audio = 0.0 if state.muted else VOLUME_POWER_PER_UNIT_W * state.volume
    return base + audio


def volume_to_level(volume: int) -> int:
    """Convert TV volume (0..100) to Matter LevelControl value (0..254)."""
    if type(volume) is not int or not 0 <= volume <= 100:
        raise ValueError("電視音量須介於 0–100")
    return max(0, min(254, round(volume * 254 / 100)))


def level_to_volume(level: int) -> int:
    """Convert Matter LevelControl value (0..254) to TV volume (0..100)."""
    if type(level) is not int or not 0 <= level <= 254:
        raise ValueError("Matter 音量等級須介於 0–254")
    return max(0, min(100, round(level * 100 / 254)))


def fresh(state: TVState | None, real: datetime) -> bool:
    return state is not None and -2 <= (real - state.observed_at).total_seconds() <= 10


@dataclass(frozen=True)
class TVCommand:
    command_id: str
    action_id: str
    action: str
    expected_boot: str
    expected_state_version: int
    generation: int
    expires_at: datetime
    authorization_ref: str
    power: bool | None = None
    volume: int | None = None
    muted: bool | None = None
    input: str | None = None
    playback: str | None = None
    device_id: str = TV_ID
    protocol_version: int = 2

    def __post_init__(self):
        aware(self.expires_at)
        if self.device_id != TV_ID or self.protocol_version != 2 or self.action not in {"set", "query"}:
            raise ValueError("不支援的電視命令")
        if not self.command_id or not self.action_id or not self.expected_boot or not self.authorization_ref:
            raise ValueError("電視命令缺少識別碼或授權參照")
        if type(self.expected_state_version) is not int or self.expected_state_version < 0:
            raise ValueError("電視狀態版本不合法")
        if type(self.generation) is not int or self.generation < 0:
            raise ValueError("電視動作世代不合法")
        if self.power is not None and type(self.power) is not bool:
            raise ValueError("電視電源須為布林值")
        if self.muted is not None and type(self.muted) is not bool:
            raise ValueError("電視靜音須為布林值")
        if self.volume is not None and (type(self.volume) is not int or not 0 <= self.volume <= 100):
            raise ValueError("電視音量須介於 0–100")
        if self.input is not None and self.input not in INPUT_SOURCES:
            raise ValueError("訊號來源僅支援 HDMI1 至 HDMI4")
        if self.playback is not None and self.playback not in PLAYBACK_STATES:
            raise ValueError("播放狀態僅支援 playing、paused、stopped")
        if self.action == "set" and all(v is None for v in (self.power, self.volume, self.muted, self.input, self.playback)):
            raise ValueError("電視命令缺少控制目標")
        if self.action == "query" and any(v is not None for v in (self.power, self.volume, self.muted, self.input, self.playback)):
            raise ValueError("查詢命令不能修改電視")


@dataclass(frozen=True)
class TVResult:
    command_id: str
    action_id: str
    accepted: bool
    message: str
    boot_id: str
    state_version: int
    device_id: str = TV_ID
    protocol_version: int = 2

    def __post_init__(self):
        if self.device_id != TV_ID or self.protocol_version != 2 or type(self.accepted) is not bool:
            raise ValueError("電視回覆不合法")


@dataclass(frozen=True)
class TVState:
    boot_id: str
    sequence: int
    observed_at: datetime
    state_version: int = 0
    generation: int = 0
    power: bool = False
    volume: int = 25
    muted: bool = False
    input: str = "HDMI1"
    playback: str = "stopped"
    last_command_id: str | None = None
    action_id: str | None = None
    fault: str | None = None
    power_w: float = 0.0
    energy_kwh: float = 0.0
    device_id: str = TV_ID
    protocol_version: int = 2

    def __post_init__(self):
        aware(self.observed_at)
        if self.device_id != TV_ID or self.protocol_version != 2 or not self.boot_id:
            raise ValueError("電視狀態識別不合法")
        if any(type(v) is not int or v < 0 for v in (self.sequence, self.state_version, self.generation)):
            raise ValueError("電視序號或版本不合法")
        if type(self.power) is not bool or type(self.muted) is not bool:
            raise ValueError("電視布林狀態不合法")
        if type(self.volume) is not int or not 0 <= self.volume <= 100:
            raise ValueError("電視音量範圍不合法")
        if self.input not in INPUT_SOURCES:
            raise ValueError("電視訊號源不合法")
        if self.playback not in PLAYBACK_STATES:
            raise ValueError("電視播放狀態不合法")
        number(self.power_w, "power_w")
        number(self.energy_kwh, "energy_kwh")
