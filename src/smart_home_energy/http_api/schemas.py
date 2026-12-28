"""Pydantic request and response schemas for the local HTTP API."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import Body
from pydantic import BaseModel, ConfigDict, Field, model_validator

from smart_home_energy.devices.ac.domain import ACConstraints
from smart_home_energy.core.domain import TaskConstraints

class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ACConditions(Input):
    start: datetime
    end: datetime
    target_c: float = 27
    minimum_c: float = 26
    maximum_c: float = 28
    ambient_c: float = 32
    warming_seconds: float = 1800
    device_id: Literal["ac-1"] = "ac-1"

    @model_validator(mode="after")
    def domain_validation(self):
        ACConstraints(**self.model_dump())
        return self


class WasherConditions(Input):
    earliest: datetime
    deadline: datetime
    quiet_start: int | None = Field(default=1380, strict=True)
    quiet_end: int | None = Field(default=420, strict=True)
    device_id: Literal["washer-1"] = "washer-1"

    @model_validator(mode="after")
    def domain_validation(self):
        TaskConstraints(**self.model_dump())
        return self


class PlanPayload(Input):
    task_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=1, strict=True)


class ACPayload(PlanPayload):
    device_id: Literal["ac-1"] = "ac-1"
    constraints: ACConditions


class WasherPayload(PlanPayload):
    device_id: Literal["washer-1"] = "washer-1"
    constraints: WasherConditions


class RequestInput(Input):
    request_id: str = Field(pattern=r"^[A-Za-z0-9:_-]{1,128}$")


class PlanRequest(RequestInput):
    @model_validator(mode="after")
    def task_context(self):
        editing = self.kind.startswith("schedule_")
        if editing != (self.payload.task_id is not None and self.payload.expected_version is not None):
            raise ValueError("修改計畫需要任務及版本；新計畫不可指定既有任務")
        if not editing and (self.payload.task_id is not None or self.payload.expected_version is not None):
            raise ValueError("新計畫不可指定既有任務")
        return self


class ACRequest(PlanRequest):
    kind: Literal["create_ac_form", "schedule_ac_form"]
    payload: ACPayload


class WasherRequest(PlanRequest):
    kind: Literal["create_form", "schedule_form"]
    payload: WasherPayload


class TaskPayload(Input):
    task_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1, strict=True)


class DetailsPayload(TaskPayload):
    text: str = Field(min_length=1, max_length=4000)


class ApprovalPayload(TaskPayload):
    max_cost: float | None = Field(default=None, ge=0)


class ConfirmedPayload(TaskPayload):
    confirmed: bool = Field(strict=True)

    @model_validator(mode="after")
    def require_confirmation(self):
        if self.confirmed is not True:
            raise ValueError("操作需要使用者再次確認")
        return self


class ApprovalRequest(RequestInput):
    kind: Literal["approve"]
    payload: ApprovalPayload


class TaskRequest(RequestInput):
    kind: Literal["cancel", "query"]
    payload: TaskPayload


class DetailsRequest(RequestInput):
    kind: Literal["details"]
    payload: DetailsPayload


class ConfirmedRequest(RequestInput):
    kind: Literal["abort", "reset"]
    payload: ConfirmedPayload


class BulbPayload(Input):
    device_id: Literal["bulb-1"] = "bulb-1"
    power: bool | None = Field(default=None, strict=True)
    brightness_percent: float | None = Field(default=None, ge=0, le=100)
    kelvin: float | None = Field(default=None, ge=2700, le=6500)
    duration_seconds: float = Field(default=0.5, ge=0, le=10)

    @model_validator(mode="after")
    def light_target(self):
        if self.power is None and self.brightness_percent is None and self.kelvin is None:
            raise ValueError("燈泡請求須指定開關、亮度或色溫")
        if self.power is True and self.brightness_percent == 0:
            raise ValueError("開燈不能同時指定 0% 亮度")
        return self


class BulbRequest(RequestInput):
    kind: Literal["set_bulb"]
    payload: BulbPayload


class PreferencesRequest(RequestInput):
    kind: Literal["assistant_preferences"]
    payload: dict


class TariffRequest(RequestInput):
    kind: Literal["tariff_settings"]
    payload: dict


class ClockPayload(Input):
    speed: float = Field(ge=0.1, le=100, allow_inf_nan=False)


class ClockRequest(RequestInput):
    kind: Literal["clock"]
    payload: ClockPayload


class RefreshTariffRequest(RequestInput):
    kind: Literal["refresh_tariff_source"]
    payload: dict = Field(default_factory=dict)


class LightingRulePayload(Input):
    device_id: Literal["bulb-1"] = "bulb-1"
    expected_version: int = Field(ge=1)
    enabled: bool = Field(strict=True)
    day_start: int = Field(ge=0, le=1439)
    night_start: int = Field(ge=0, le=1439)
    brightness: float = Field(ge=1, le=100)
    kelvin: float = Field(ge=2700, le=6500)
    presence_enabled: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def rule_valid(self):
        if self.day_start == self.night_start:
            raise ValueError("白天與晚間開始時間不能相同")
        if self.presence_enabled:
            raise ValueError("人體感應功能尚未啟用")
        return self


class LightingRuleRequest(RequestInput):
    kind: Literal["lighting_rule"]
    payload: LightingRulePayload


class LightingResumePayload(Input):
    device_id: Literal["bulb-1"] = "bulb-1"


class LightingResumeRequest(RequestInput):
    kind: Literal["lighting_resume"]
    payload: LightingResumePayload = Field(default_factory=LightingResumePayload)


class CurtainPositionPayload(Input):
    device_id: Literal["curtain-1"] = "curtain-1"
    position: float = Field(ge=0, le=100)
    duration_seconds: float = Field(default=3.0, ge=0, le=120)


class CurtainPositionRequest(RequestInput):
    kind: Literal["curtain_position"]
    payload: CurtainPositionPayload


class CurtainStopPayload(Input):
    device_id: Literal["curtain-1"] = "curtain-1"


class CurtainStopRequest(RequestInput):
    kind: Literal["curtain_stop"]
    payload: CurtainStopPayload = Field(default_factory=CurtainStopPayload)


class CurtainScenePayload(Input):
    device_id: Literal["curtain-1"] = "curtain-1"
    scene: Literal["open", "half", "close"]
    duration_seconds: float = Field(default=2.0, ge=0, le=120)


class CurtainSceneRequest(RequestInput):
    kind: Literal["curtain_scene"]
    payload: CurtainScenePayload


class CurtainScheduleCreatePayload(Input):
    device_id: Literal["curtain-1"] = "curtain-1"
    time: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    position: float = Field(ge=0, le=100)
    enabled: bool = Field(default=True, strict=True)


class CurtainScheduleCreateRequest(RequestInput):
    kind: Literal["curtain_schedule_create"]
    payload: CurtainScheduleCreatePayload


class CurtainScheduleTogglePayload(Input):
    device_id: Literal["curtain-1"] = "curtain-1"
    schedule_id: str | None = Field(default=None, min_length=1, max_length=128)
    time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    enabled: bool | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def target_present(self):
        if self.schedule_id is None and self.time is None:
            raise ValueError("請指定排程識別碼或時間")
        return self


class CurtainScheduleToggleRequest(RequestInput):
    kind: Literal["curtain_schedule_toggle"]
    payload: CurtainScheduleTogglePayload


class CurtainScheduleDeletePayload(Input):
    device_id: Literal["curtain-1"] = "curtain-1"
    schedule_id: str | None = Field(default=None, min_length=1, max_length=128)
    time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    delete_all: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def target_present(self):
        if not self.delete_all and self.schedule_id is None and self.time is None:
            raise ValueError("請指定要刪除的排程識別碼、時間或 delete_all")
        return self


class CurtainScheduleDeleteRequest(RequestInput):
    kind: Literal["curtain_schedule_delete"]
    payload: CurtainScheduleDeletePayload


class TVControlPayload(Input):
    device_id: Literal["tv-1"] = "tv-1"
    power: bool | None = Field(default=None, strict=True)
    volume: int | None = Field(default=None, ge=0, le=100, strict=True)
    muted: bool | None = Field(default=None, strict=True)
    input: Literal["HDMI1", "HDMI2", "HDMI3", "HDMI4"] | None = None
    playback: Literal["playing", "paused", "stopped"] | None = None

    @model_validator(mode="after")
    def target_present(self):
        if all(val is None for val in (self.power, self.volume, self.muted, self.input, self.playback)):
            raise ValueError("請至少指定一項電視控制參數")
        return self


class TVControlRequest(RequestInput):
    kind: Literal["tv_control"]
    payload: TVControlPayload

class FanPayload(Input):
    device_id: Literal["fan-1", "fan-2"] = "fan-1"
    power: bool | None = Field(default=None, strict=True)
    speed: int | None = Field(default=None, ge=1, le=5, strict=True)
    oscillate: bool | None = Field(default=None, strict=True)
    mode: Literal["normal", "natural", "sleep"] | None = None
    timer_minutes: int | None = Field(default=None, ge=0, le=480, strict=True)

    @model_validator(mode="after")
    def target_present(self):
        if all(val is None for val in (self.power, self.speed, self.oscillate, self.mode, self.timer_minutes)):
            raise ValueError("請至少指定一項電風扇控制參數")
        return self


class FanRequest(RequestInput):
    kind: Literal["set_fan"]
    payload: FanPayload

WebRequest = Annotated[
    ACRequest | WasherRequest | ApprovalRequest | TaskRequest | DetailsRequest | ConfirmedRequest
    | BulbRequest | PreferencesRequest | TariffRequest | ClockRequest | RefreshTariffRequest
    | LightingRuleRequest | LightingResumeRequest
    | CurtainPositionRequest | CurtainStopRequest | CurtainSceneRequest
    | CurtainScheduleCreateRequest | CurtainScheduleToggleRequest | CurtainScheduleDeleteRequest
    | TVControlRequest | FanRequest,
    Body(discriminator="kind"),
]
