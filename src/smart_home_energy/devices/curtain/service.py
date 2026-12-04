"""Persistent virtual curtain service, logical-clock schedule helpers, and queued compat router."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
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
from smart_home_energy.devices.curtain.domain import (
    CURTAIN_ID,
    CurtainCommand,
    CurtainResult,
    CurtainState,
    fresh,
    power_w,
)
from smart_home_energy.devices.washer.service import WasherTransport
from smart_home_energy.storage.repository import Repository
from smart_home_energy.transport.simulator import integrate_energy

SCHEDULES_META_KEY = "curtain_schedules"
SCHEDULER_STATE_KEY = "curtain_scheduler_state"
MAX_INTEGRATION_SECONDS = 60.0


@dataclass(frozen=True)
class CurtainTransition:
    start: datetime
    end: datetime
    from_position: float
    to_position: float


class VirtualCurtain:
    """Persistent virtual curtain; its MQTT/Matter reported state is the source of truth."""

    def __init__(self, repo: Repository, real: datetime | None = None):
        self.repo = repo
        real = aware(real or utcnow())
        previous = repo.meta("curtain_state")
        unfinished = repo.meta("curtain_transition")
        if previous:
            state = decode(CurtainState, previous)
            restored = replace(
                state,
                boot_id=uuid4().hex,
                sequence=0,
                observed_at=real,
                target=state.position if unfinished else state.target,
                status="stopped",
                transitioning=False,
                fault="移動因設備重啟中斷" if unfinished else state.fault,
            )
            self.state = replace(restored, power_w=power_w(restored))
        else:
            initial = CurtainState(uuid4().hex, 0, real)
            self.state = replace(initial, power_w=power_w(initial))
        self.transition: CurtainTransition | None = None
        with repo.transaction():
            repo.set_meta("curtain_state", self.state)
            repo.set_meta("curtain_transition", None)

    def tick(self, real: datetime | None = None) -> CurtainState:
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
            t = self.transition
            if t:
                span = (t.end - t.start).total_seconds()
                fraction = 1.0 if span <= 0 else max(0.0, min(1.0, (real - t.start).total_seconds() / span))
                pos = round(t.from_position + (t.to_position - t.from_position) * fraction, 1)
                done = fraction >= 1.0
                state = replace(
                    state,
                    position=round(t.to_position, 1) if done else pos,
                    target=round(t.to_position, 1),
                    status="stopped" if done else "moving",
                    transitioning=not done,
                )
                if done:
                    self.transition = None
                    self.repo.set_meta("curtain_transition", None)
            state = replace(state, power_w=power_w(state))
            self.state = state
            self.repo.set_meta("curtain_state", state)
            return state

    def handle(self, command: CurtainCommand, real: datetime | None = None) -> CurtainResult:
        real = aware(real or utcnow())
        with self.repo.transaction():
            previous = self.repo.meta("curtain_command:" + command.command_id)
            if previous:
                if previous["command"] == encode(command):
                    return decode(CurtainResult, previous["result"])
                return CurtainResult(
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
                if command.action in {"set", "stop"}:
                    if command.expected_state_version != self.state.state_version or command.generation < self.state.generation:
                        raise ValueError("窗簾設定已更新，舊命令不可覆蓋")
                    if command.action == "stop":
                        self.transition = None
                        self.repo.set_meta("curtain_transition", None)
                        self.state = replace(
                            self.state,
                            target=self.state.position,
                            status="stopped",
                            transitioning=False,
                            state_version=self.state.state_version + 1,
                            generation=command.generation,
                            last_command_id=command.command_id,
                            action_id=command.action_id,
                            fault=None,
                        )
                    else:
                        target = round(float(command.target_position), 1)
                        duration = float(command.duration_seconds)
                        if duration > 0 and abs(self.state.position - target) > 0.05:
                            self.transition = CurtainTransition(
                                real,
                                real + timedelta(seconds=duration),
                                self.state.position,
                                target,
                            )
                            self.repo.set_meta("curtain_transition", self.transition)
                            self.state = replace(
                                self.state,
                                target=target,
                                status="moving",
                                duration_seconds=duration,
                                transitioning=True,
                                state_version=self.state.state_version + 1,
                                generation=command.generation,
                                last_command_id=command.command_id,
                                action_id=command.action_id,
                                fault=None,
                            )
                        else:
                            self.transition = None
                            self.repo.set_meta("curtain_transition", None)
                            self.state = replace(
                                self.state,
                                position=target,
                                target=target,
                                status="stopped",
                                duration_seconds=duration,
                                transitioning=False,
                                state_version=self.state.state_version + 1,
                                generation=command.generation,
                                last_command_id=command.command_id,
                                action_id=command.action_id,
                                fault=None,
                            )
                    self.state = replace(self.state, power_w=power_w(self.state))
                    self.repo.set_meta("curtain_state", self.state)
                result = CurtainResult(
                    command.command_id,
                    command.action_id,
                    True,
                    "已受理；請以狀態確認",
                    self.state.boot_id,
                    self.state.state_version,
                )
            except ValueError as error:
                result = CurtainResult(
                    command.command_id,
                    command.action_id,
                    False,
                    str(error),
                    self.state.boot_id,
                    self.state.state_version,
                )
            self.repo.set_meta("curtain_command:" + command.command_id, {"command": encode(command), "result": encode(result)})
            return result


# ---------------------------------------------------------------------------
# Controller-side state read & logical-clock schedule helpers (stored in hems.sqlite3)
# ---------------------------------------------------------------------------

def _logical_now(repo: Any, real: datetime | None = None) -> datetime:
    now_real = aware(real or utcnow())
    if repo is not None:
        return repo.clock().now(now_real).astimezone(TAIPEI)
    return now_real.astimezone(TAIPEI)


def get_status(repo: Any = None) -> dict[str, Any] | None:
    """Return latest reported curtain state from SQLite."""
    if repo is None:
        return None
    return repo.device(CURTAIN_ID)


def is_fresh_in_repo(repo: Any, real: datetime | None = None) -> tuple[dict[str, Any] | None, bool]:
    data = repo.device(CURTAIN_ID) if repo is not None else None
    if not data:
        return None, False
    try:
        state = decode(CurtainState, data)
    except (ValueError, TypeError, KeyError):
        return data, False
    return data, fresh(state, aware(real or utcnow()))


def _normalize_schedule_list(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("排程資料格式錯誤")
    normalized: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        schedule_id = item.get("id")
        schedule_time = item.get("time")
        position = item.get("position")
        if not isinstance(schedule_id, str) or not isinstance(schedule_time, str):
            continue
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", schedule_time):
            continue
        if isinstance(position, bool) or not isinstance(position, (int, float)) or not 0 <= position <= 100:
            continue
        normalized.append(
            {
                "id": schedule_id,
                "time": schedule_time,
                "position": float(position),
                "enabled": bool(item.get("enabled", True)),
                "last_run_date": item.get("last_run_date"),
            }
        )
    return normalized


def list_schedules_data(repo: Any) -> list[dict[str, Any]]:
    if repo is None:
        return []
    return _normalize_schedule_list(repo.meta(SCHEDULES_META_KEY))


def create_schedule_entry(
    time_str: str,
    position: float,
    enabled: bool = True,
    *,
    repo: Any,
    source: str = "rest_api",
    authorization_ref: str = "direct",
    real: datetime | None = None,
) -> dict[str, Any]:
    if repo is None:
        raise RuntimeError("缺少資料庫連線，無法儲存排程")
    if not isinstance(time_str, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time_str):
        raise ValueError("時間格式錯誤，請使用 HH:MM（24 小時制）")
    if isinstance(position, bool) or not isinstance(position, (int, float)) or not 0 <= float(position) <= 100:
        raise ValueError("排程窗簾位置須為 0～100")
    with repo.transaction():
        items = list_schedules_data(repo)
        item = {
            "id": uuid4().hex,
            "time": time_str,
            "position": float(position),
            "enabled": bool(enabled),
            "last_run_date": None,
        }
        items.append(item)
        repo.set_meta(SCHEDULES_META_KEY, items)
        repo.audit(
            "curtain_schedule_created",
            {
                "device_id": CURTAIN_ID,
                "schedule": dict(item),
                "source": source,
                "authorization_ref": authorization_ref,
                "logical_at": _logical_now(repo, real).isoformat(),
            },
        )
        return dict(item)


def set_schedule_enabled_entry(
    *,
    schedule_id: str | None = None,
    time_str: str | None = None,
    enabled: bool | None = None,
    repo: Any,
    source: str = "rest_api",
    authorization_ref: str = "direct",
    real: datetime | None = None,
) -> list[dict[str, Any]]:
    if repo is None:
        raise RuntimeError("缺少資料庫連線，無法更新排程")
    if schedule_id is None and time_str is None:
        raise ValueError("請指定要啟用或停用的排程 ID 或時間（HH:MM）")
    if time_str is not None and (not isinstance(time_str, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time_str)):
        raise ValueError("排程時間格式須為 HH:MM（24 小時制）")
    if enabled is not None and type(enabled) is not bool:
        raise ValueError("enabled 須為布林值")
    with repo.transaction():
        items = list_schedules_data(repo)
        targets: list[dict[str, Any]] = []
        if schedule_id is not None:
            targets = [item for item in items if item["id"] == schedule_id]
            if not targets:
                raise KeyError("找不到排程")
        else:
            targets = [item for item in items if item["time"] == time_str]
            if not targets:
                available = "、".join(sorted({item["time"] for item in items})) or "目前無排程"
                raise KeyError(f"找不到 {time_str} 的窗簾排程（現有排程：{available}）")
        for item in targets:
            item["enabled"] = (not item["enabled"]) if enabled is None else bool(enabled)
        repo.set_meta(SCHEDULES_META_KEY, items)
        updated = [dict(item) for item in targets]
        repo.audit(
            "curtain_schedule_toggled",
            {
                "device_id": CURTAIN_ID,
                "schedules": updated,
                "source": source,
                "authorization_ref": authorization_ref,
                "logical_at": _logical_now(repo, real).isoformat(),
            },
        )
        return updated


def delete_schedule_entry(
    *,
    schedule_id: str | None = None,
    time_str: str | None = None,
    delete_all: bool = False,
    repo: Any,
    source: str = "rest_api",
    authorization_ref: str = "direct",
    real: datetime | None = None,
) -> list[dict[str, Any]]:
    if repo is None:
        raise RuntimeError("缺少資料庫連線，無法刪除排程")
    if not delete_all and schedule_id is None and time_str is None:
        raise ValueError("請指定要刪除的排程 ID、時間（HH:MM），或指定 delete_all=true")
    if time_str is not None and (not isinstance(time_str, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time_str)):
        raise ValueError("排程時間格式須為 HH:MM（24 小時制）")
    with repo.transaction():
        items = list_schedules_data(repo)
        if delete_all:
            if not items:
                raise KeyError("目前沒有任何窗簾排程可刪除")
            removed = [dict(item) for item in items]
            remaining: list[dict[str, Any]] = []
        elif schedule_id is not None:
            removed = [dict(item) for item in items if item["id"] == schedule_id]
            if not removed:
                raise KeyError("找不到排程")
            remaining = [item for item in items if item["id"] != schedule_id]
        else:
            removed = [dict(item) for item in items if item["time"] == time_str]
            if not removed:
                available = "、".join(sorted({item["time"] for item in items})) or "目前無排程"
                raise KeyError(f"找不到 {time_str} 的窗簾排程（現有排程：{available}）")
            remaining = [item for item in items if item["time"] != time_str]
        repo.set_meta(SCHEDULES_META_KEY, remaining)
        repo.audit(
            "curtain_schedule_deleted",
            {
                "device_id": CURTAIN_ID,
                "deleted": removed,
                "source": source,
                "authorization_ref": authorization_ref,
                "logical_at": _logical_now(repo, real).isoformat(),
            },
        )
        return removed


def evaluate_due_schedules(repo: Any, real: datetime | None = None) -> list[dict[str, Any]]:
    """Evaluate enabled curtain schedules against `repo.clock()` and enqueue durable requests."""
    if repo is None:
        return []
    now_real = aware(real or utcnow())
    clock = repo.clock()
    logical_now = clock.now(now_real).astimezone(TAIPEI)
    triggered: list[dict[str, Any]] = []

    with repo.transaction():
        items = list_schedules_data(repo)
        meta = repo.meta(SCHEDULER_STATE_KEY)
        if not isinstance(meta, dict) or meta.get("clock_id") != clock.clock_id:
            if isinstance(meta, dict) and meta.get("clock_id") != clock.clock_id:
                repo.audit(
                    "curtain_scheduler_clock_reset",
                    {
                        "device_id": CURTAIN_ID,
                        "previous_clock_id": meta.get("clock_id"),
                        "new_clock_id": clock.clock_id,
                        "logical_now": logical_now.isoformat(),
                    },
                )
            repo.set_meta(
                SCHEDULER_STATE_KEY,
                {"clock_id": clock.clock_id, "last_logical_at": logical_now.isoformat()},
            )
            return []

        try:
            last_logical = datetime.fromisoformat(str(meta["last_logical_at"])).astimezone(TAIPEI)
        except (KeyError, ValueError, TypeError):
            repo.set_meta(
                SCHEDULER_STATE_KEY,
                {"clock_id": clock.clock_id, "last_logical_at": logical_now.isoformat()},
            )
            return []

        if logical_now <= last_logical:
            return []

        start_day = last_logical.date()
        end_day = logical_now.date()
        candidate_days: list[datetime] = []
        day_cursor = start_day
        while day_cursor <= end_day and len(candidate_days) <= 7:
            candidate_days.append(datetime(day_cursor.year, day_cursor.month, day_cursor.day, tzinfo=TAIPEI))
            day_cursor += timedelta(days=1)

        due_events: list[tuple[datetime, str, dict[str, Any]]] = []
        for item in items:
            if not item.get("enabled"):
                continue
            hh_str, mm_str = item["time"].split(":")
            hh, mm = int(hh_str), int(mm_str)
            for day_dt in candidate_days:
                scheduled_dt = day_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
                day_iso = day_dt.date().isoformat()
                if last_logical < scheduled_dt <= logical_now and item.get("last_run_date") != day_iso:
                    due_events.append((scheduled_dt, day_iso, item))

        due_events.sort(key=lambda entry: entry[0])
        for scheduled_dt, day_iso, item in due_events:
            item["last_run_date"] = day_iso
            req_id = sha256(f"curtain-schedule:{item['id']}:{day_iso}:{clock.clock_id}".encode()).hexdigest()
            repo.submit(
                req_id,
                "curtain_position",
                {
                    "device_id": CURTAIN_ID,
                    "position": float(item["position"]),
                    "duration_seconds": 2.0,
                    "source": "curtain_scheduler",
                    "authorization_ref": f"schedule:{item['id']}@{day_iso}",
                },
            )
            repo.audit(
                "curtain_schedule_triggered",
                {
                    "device_id": CURTAIN_ID,
                    "schedule_id": item["id"],
                    "request_id": req_id,
                    "time": item["time"],
                    "position": item["position"],
                    "scheduled_for": scheduled_dt.isoformat(),
                    "logical_now": logical_now.isoformat(),
                    "clock_id": clock.clock_id,
                    "clock_speed": clock.speed,
                },
            )
            triggered.append(dict(item))

        if triggered:
            repo.set_meta(SCHEDULES_META_KEY, items)
        repo.set_meta(
            SCHEDULER_STATE_KEY,
            {"clock_id": clock.clock_id, "last_logical_at": logical_now.isoformat()},
        )
    return triggered


# ---------------------------------------------------------------------------
# Deterministic NL parser (used by offline fallback & compat command endpoint)
# ---------------------------------------------------------------------------

def _extract_time_hhmm(text: str) -> str | None:
    m = re.search(r"(?<!\d)([01]?\d|2[0-3])\s*[:：]\s*([0-5]\d)(?!\d)", text)
    if m:
        return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
    m = re.search(r"(早上|上午|清晨|凌晨|中午|下午|傍晚|晚上|晚間)?\s*(\d{1,2})\s*(?:點|时|時)(?:\s*(半|(\d{1,2})\s*分?))?", text)
    if m:
        period, hour_s, half_or_min, min_s = m.groups()
        hour = int(hour_s)
        minute = 30 if half_or_min == "半" else int(min_s) if min_s else 0
        if period in {"下午", "傍晚", "晚上", "晚間"} and 1 <= hour < 12:
            hour += 12
        elif period == "中午" and 1 <= hour <= 5:
            hour += 12
        elif period == "凌晨" and hour == 12:
            hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
    return None


def parse_curtain_command(text: str) -> dict[str, Any]:
    """Parse deterministic curtain command into a structured action dict."""
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("請輸入窗簾指令")
    normalized = cleaned.lower()

    # Schedule deletion
    if re.search(r"刪除|移除|取消|清除", normalized) and re.search(r"排程|定時|鬧鐘|schedule", normalized):
        if re.search(r"全部|所有|all", normalized):
            return {"kind": "curtain_schedule_delete", "delete_all": True}
        hhmm = _extract_time_hhmm(cleaned)
        if hhmm:
            return {"kind": "curtain_schedule_delete", "time": hhmm}
        raise ValueError("請指定要刪除的排程時間（例如 07:00）或說明刪除全部排程")

    # Schedule toggle
    if re.search(r"停用|關閉|暫停|啟用|開啟|打開", normalized) and re.search(r"排程|定時|schedule", normalized):
        enable = bool(re.search(r"啟用|開啟|打開", normalized)) and not bool(re.search(r"停用|暫停", normalized))
        hhmm = _extract_time_hhmm(cleaned)
        if hhmm:
            return {"kind": "curtain_schedule_toggle", "time": hhmm, "enabled": enable}
        raise ValueError("請指定要啟用或停用的排程時間（例如 07:00）")

    # Schedule creation
    if re.search(r"排程|定時|每天|每日|schedule", normalized):
        hhmm = _extract_time_hhmm(cleaned)
        if not hhmm:
            raise ValueError("新增窗簾排程需要明確時間，例如 07:00 或晚上 8 點")
        pct_match = re.search(r"(\d{1,3})\s*%", cleaned)
        if pct_match:
            pos = float(pct_match.group(1))
        elif re.search(r"半開|一半|half", normalized):
            pos = 50.0
        elif re.search(r"關|拉上|遮光|close", normalized):
            pos = 0.0
        else:
            pos = 100.0
        if not 0 <= pos <= 100:
            raise ValueError("排程窗簾位置須為 0～100")
        return {"kind": "curtain_schedule_create", "time": hhmm, "position": pos, "enabled": True}

    # Immediate stop
    if re.search(r"停止|停住|停下|stop", normalized):
        return {"kind": "curtain_stop"}

    # Explicit percentage
    pct_match = re.search(r"(\d{1,3})\s*%", cleaned)
    if pct_match:
        pos = float(pct_match.group(1))
        if not 0 <= pos <= 100:
            raise ValueError("窗簾位置須為 0～100")
        return {"kind": "curtain_position", "position": pos, "duration_seconds": 2.0}

    if re.search(r"半開|一半|half", normalized):
        return {"kind": "curtain_position", "position": 50.0, "duration_seconds": 2.0}
    if re.search(r"微開|開一點|透一點", normalized):
        return {"kind": "curtain_position", "position": 30.0, "duration_seconds": 2.0}
    if re.search(r"全關|關窗簾|關掉窗簾|拉上|遮光|刺眼|close", normalized):
        return {"kind": "curtain_position", "position": 0.0, "duration_seconds": 2.0}
    if re.search(r"全開|開窗簾|打開窗簾|拉開|透光|open", normalized):
        return {"kind": "curtain_position", "position": 100.0, "duration_seconds": 2.0}

    raise ValueError("無法辨識窗簾指令，可嘗試：全開、半開、關窗簾、調到 60%、停止，或設定 07:00 開窗簾排程")


# ---------------------------------------------------------------------------
# Same-origin compat router (all mutations go through durable `requests` or repo)
# ---------------------------------------------------------------------------

class PositionRequest(BaseModel):
    position: float = Field(ge=0, le=100)
    duration_seconds: float = Field(default=2.0, ge=0, le=120)


class SceneRequest(BaseModel):
    scene: str


class CommandRequest(BaseModel):
    command: str = Field(min_length=1, max_length=200)


class ScheduleRequest(BaseModel):
    time: str
    position: float = Field(ge=0, le=100)
    enabled: bool = True


def create_curtain_router(repo: Any = None) -> APIRouter:
    """Create `/api/curtain` router backed by SQLite state and durable request queue."""
    api_router = APIRouter(prefix="/api/curtain", tags=["curtain"])

    @api_router.get("/health")
    def health():
        state, is_fresh = is_fresh_in_repo(repo)
        return {"service": "Virtual Curtain", "status": "online" if is_fresh else "stale", "fresh": is_fresh, "state": state}

    @api_router.get("/status")
    def curtain_status():
        state, is_fresh = is_fresh_in_repo(repo)
        if state is None:
            return {"device_id": CURTAIN_ID, "position": 0.0, "target": 0.0, "status": "stopped", "fresh": False}
        return {**state, "fresh": is_fresh}

    @api_router.post("/position", status_code=202)
    def curtain_position(request: PositionRequest):
        if repo is None:
            raise HTTPException(503, "控制服務資料庫未連接")
        req_id = f"compat-curtain-{uuid4().hex}"
        repo.submit(
            req_id,
            "curtain_position",
            {
                "device_id": CURTAIN_ID,
                "position": float(request.position),
                "duration_seconds": float(request.duration_seconds),
                "source": "api_compat",
                "authorization_ref": "rest:/api/curtain/position",
            },
        )
        return {"request_id": req_id, "status": "pending", "device_id": CURTAIN_ID, "target": float(request.position)}

    @api_router.post("/stop", status_code=202)
    def curtain_stop():
        if repo is None:
            raise HTTPException(503, "控制服務資料庫未連接")
        req_id = f"compat-curtain-{uuid4().hex}"
        repo.submit(
            req_id,
            "curtain_stop",
            {
                "device_id": CURTAIN_ID,
                "source": "api_compat",
                "authorization_ref": "rest:/api/curtain/stop",
            },
        )
        return {"request_id": req_id, "status": "pending", "device_id": CURTAIN_ID}

    @api_router.post("/scene", status_code=202)
    def curtain_scene(request: SceneRequest):
        if repo is None:
            raise HTTPException(503, "控制服務資料庫未連接")
        scenes = {"open": 100.0, "half": 50.0, "close": 0.0}
        if request.scene not in scenes:
            raise HTTPException(400, "場景僅支援 open、half、close")
        req_id = f"compat-curtain-{uuid4().hex}"
        repo.submit(
            req_id,
            "curtain_scene",
            {
                "device_id": CURTAIN_ID,
                "scene": request.scene,
                "duration_seconds": 2.0,
                "source": "api_compat",
                "authorization_ref": f"rest:/api/curtain/scene:{request.scene}",
            },
        )
        return {"request_id": req_id, "status": "pending", "device_id": CURTAIN_ID, "target": scenes[request.scene]}

    @api_router.post("/command", status_code=202)
    def curtain_command(request: CommandRequest):
        if repo is None:
            raise HTTPException(503, "控制服務資料庫未連接")
        try:
            parsed = parse_curtain_command(request.command)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        kind = parsed["kind"]
        payload = {k: v for k, v in parsed.items() if k != "kind"}
        payload.update(
            device_id=CURTAIN_ID,
            source="api_compat",
            authorization_ref="rest:/api/curtain/command",
        )
        req_id = f"compat-curtain-{uuid4().hex}"
        repo.submit(req_id, kind, payload)
        resp: dict[str, Any] = {"request_id": req_id, "kind": kind, "status": "pending", "device_id": CURTAIN_ID}
        if "position" in payload:
            resp["target"] = payload["position"]
        return resp

    @api_router.get("/schedules")
    def list_schedules():
        return list_schedules_data(repo)

    @api_router.post("/schedules")
    def create_schedule(request: ScheduleRequest):
        try:
            return create_schedule_entry(
                request.time,
                request.position,
                enabled=request.enabled,
                repo=repo,
                source="rest_api",
                authorization_ref="rest:/api/curtain/schedules",
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(500, str(error)) from error

    @api_router.delete("/schedules/{schedule_id}")
    def delete_schedule(schedule_id: str):
        try:
            delete_schedule_entry(
                schedule_id=schedule_id,
                repo=repo,
                source="rest_api",
                authorization_ref=f"rest:/api/curtain/schedules/{schedule_id}",
            )
            return {"success": True, "message": "排程已刪除"}
        except KeyError as error:
            raise HTTPException(404, str(error).strip("'\"")) from error
        except RuntimeError as error:
            raise HTTPException(500, str(error)) from error

    @api_router.post("/schedules/{schedule_id}/toggle")
    def toggle_schedule(schedule_id: str):
        try:
            updated = set_schedule_enabled_entry(
                schedule_id=schedule_id,
                enabled=None,
                repo=repo,
                source="rest_api",
                authorization_ref=f"rest:/api/curtain/schedules/{schedule_id}/toggle",
            )
            return updated[0]
        except KeyError as error:
            raise HTTPException(404, str(error).strip("'\"")) from error
        except RuntimeError as error:
            raise HTTPException(500, str(error)) from error

    return api_router


def main():
    logging.basicConfig(level=logging.INFO)
    settings, hems = Settings.from_env(), HemsSettings.from_env()
    path = os.getenv("HEMS_CURTAIN_DB", str(hems.device_database) + ".curtain")
    other_dbs = {
        os.path.abspath(hems.database),
        os.path.abspath(hems.device_database),
        os.path.abspath(os.getenv("HEMS_AC_DB", str(hems.device_database) + ".ac")),
        os.path.abspath(os.getenv("HEMS_BULB_DB", str(hems.device_database) + ".bulb")),
        os.path.abspath(os.getenv("HEMS_TV_DB", str(hems.device_database) + ".tv")),
    }
    if os.path.abspath(path) in other_dbs:
        raise ValueError("窗簾、電視、燈泡、冷氣、洗衣與控制資料庫須分開")
    with service_lock(path + ".lock"):
        curtain = VirtualCurtain(Repository(path))
        transport = WasherTransport(settings, hems.mqtt_root, "device", CURTAIN_ID)
        transport.start()
        try:
            while True:
                for _, command in transport.drain():
                    transport.publish("result", curtain.handle(command))
                transport.publish("state", curtain.tick())
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            transport.stop()


if __name__ == "__main__":
    main()
