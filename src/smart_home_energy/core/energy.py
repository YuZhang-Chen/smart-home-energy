"""Whole-home 7-device energy overview built on v1.7.2 device_energy metering."""
from __future__ import annotations

from datetime import datetime
import json
from typing import Any

from smart_home_energy.core import tariffs
from smart_home_energy.core.domain import utcnow

DEVICE_META: list[tuple[str, str, str]] = [
    ("ac-1", "冷氣", "scheduled"),
    ("washer-1", "洗衣機", "scheduled"),
    ("bulb-1", "智慧燈泡", "realtime"),
    ("tv-1", "智慧電視", "realtime"),
    ("curtain-1", "智慧窗簾", "realtime"),
    ("fan-1", "1號電風扇", "realtime"),
    ("fan-2", "2號電風扇", "realtime"),
    ("robot-vacuum-1", "掃地機器人", "realtime"),
]

DEVICE_META_MAP: dict[str, tuple[str, str]] = {
    dev_id: (name, category) for dev_id, name, category in DEVICE_META
}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def extract_power_w(device_id: str, state: dict[str, Any] | None) -> tuple[float, str]:
    """Return (power_w, source) where source is 'measured' or 'estimated'."""
    if not isinstance(state, dict):
        return 0.0, "estimated"

    if "power_w" in state and _is_number(state["power_w"]):
        return max(0.0, float(state["power_w"])), "measured"

    if "power_watts" in state and _is_number(state["power_watts"]):
        return max(0.0, float(state["power_watts"])), "measured"

    if device_id == "bulb-1":
        if not state.get("power"):
            return 0.0, "estimated"
        level = float(state.get("level", 254))
        ratio = max(0.0, min(1.0, level / 254.0))
        return round(2.0 + ratio * 10.0, 1), "estimated"

    if device_id == "tv-1":
        if not state.get("power"):
            return 0.0, "estimated"
        return (95.0 if state.get("playback") == "playing" else 75.0), "estimated"

    if device_id == "curtain-1":
        moving = state.get("status") == "moving" or bool(state.get("transitioning"))
        return (45.0 if moving else 0.0), "estimated"

    return 0.0, "estimated"


def _status_text(device_id: str, state: dict[str, Any] | None, fresh: bool) -> str:
    if not state:
        return "等待連線"
    if not fresh:
        return "回報過期"
    if device_id in {"ac-1", "washer-1"}:
        st = str(state.get("status", "idle"))
        return {"idle": "待機", "running": "運轉中", "scheduled": "已排程", "fault": "故障"}.get(st, st)
    if device_id == "bulb-1":
        return "開啟" if state.get("power") else "關閉"
    if device_id == "tv-1":
        return f"運作中 ({state.get('input', 'HDMI1')})" if state.get("power") else "待機"
    if device_id == "curtain-1":
        return (
            "移動中"
            if state.get("status") == "moving" or state.get("transitioning")
            else f"靜止 ({round(float(state.get('position', 0)))}%)"
        )
    if device_id in {"fan-1", "fan-2"}:
        return f"運轉中 · {state.get('speed', 1)} 檔" if state.get("power") else "待機"
    if device_id == "robot-vacuum-1":
        st = str(state.get("status", "docked"))
        return {
            "docked": "已停靠",
            "charging": "充電中",
            "cleaning": "清掃中",
            "paused": "已暫停",
            "returning": "回充中",
        }.get(st, st)
    return "線上"


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def build_energy_overview(repo, hems) -> dict[str, Any]:
    real = utcnow()
    tariff = tariffs.selected_tariff(repo, hems.tariff())
    tariff_cfg = repo.meta("tariff_settings", {"plan": "simulated", "baseline_kwh": {}})
    plan_key = tariff_cfg.get("plan", "simulated")
    plan_label = "模擬費率" if plan_key == "simulated" else tariffs.PLANS.get(plan_key, plan_key)

    with repo.transaction() as db:
        raw_samples = [
            (row[0], json.loads(row[1]))
            for row in db.execute(
                "SELECT device_id, data FROM samples ORDER BY id DESC LIMIT 900"
            )
        ]
    raw_samples.reverse()

    normalized_samples: list[dict[str, Any]] = []
    latest_by_device: dict[str, float] = {}
    bucket_totals: dict[str, float] = {}

    for dev_id, payload in raw_samples:
        pw, _ = extract_power_w(dev_id, payload)
        normalized_samples.append({"device_id": dev_id, **payload, "power_w": pw})
        obs = payload.get("observed_at")
        if isinstance(obs, str) and len(obs) >= 19:
            latest_by_device[dev_id] = pw
            bucket_totals[obs[:19]] = round(sum(latest_by_device.values()), 1)

    power_series = [
        {"at": sec, "power_w": total}
        for sec, total in sorted(bucket_totals.items())[-180:]
    ]

    usage_rows = tariffs.device_usage_summary(repo, tariff)
    device_rows: list[dict[str, Any]] = []
    for item in usage_rows:
        dev_id = item["device_id"]
        name, category = DEVICE_META_MAP.get(dev_id, (dev_id, "realtime"))
        state = repo.device(dev_id)
        obs_dt = _parse_dt(state.get("observed_at")) if isinstance(state, dict) else None
        is_fresh = obs_dt is not None and -2 <= (real - obs_dt).total_seconds() <= 10
        _, power_source = extract_power_w(dev_id, state)
        device_rows.append(
            {
                **item,
                "name": name,
                "category": category,
                "fresh": is_fresh,
                "status_text": _status_text(dev_id, state, is_fresh),
                "power_source": power_source,
                "share_percent": 0.0,
            }
        )

    total_power_w = round(sum(float(row["power_w"]) for row in device_rows), 1)
    active_devices = sum(1 for row in device_rows if float(row["power_w"]) > 0)
    telemetry_kwh = round(sum(float(row.get("month_kwh", 0.0)) for row in device_rows), 5)

    if telemetry_kwh > 0:
        for row in device_rows:
            row["share_percent"] = round(float(row.get("month_kwh", 0.0)) / telemetry_kwh * 100.0, 1)
    elif total_power_w > 0:
        for row in device_rows:
            row["share_percent"] = round(float(row["power_w"]) / total_power_w * 100.0, 1)

    warning: str | None = None
    if any(row.get("month_cost") is None for row in device_rows):
        incremental_cost: float | None = None
        if tariff.official:
            warning = "正式電價缺少本月基準用電或費率資料，暫無法估算電費"
    else:
        try:
            incremental_cost = float(tariffs.household_estimate(repo, hems.tariff()))
        except (ValueError, KeyError) as err:
            incremental_cost = None
            warning = str(err)

    return {
        "incremental_cost": incremental_cost,
        "total_power_w": total_power_w,
        "devices": device_rows,
        "tasks": repo.recent_tasks(),
        "samples": normalized_samples,
        "tariff_info": {
            "plan": plan_key,
            "plan_label": plan_label,
            "official": bool(tariff.official),
        },
        "summary": {
            "total_power_w": total_power_w,
            "active_devices": active_devices,
            "total_devices": len(device_rows),
            "telemetry_kwh": telemetry_kwh,
            "telemetry_cost": round(incremental_cost, 2) if incremental_cost is not None else None,
            "warning": warning,
        },
        "power_series": power_series,
    }
