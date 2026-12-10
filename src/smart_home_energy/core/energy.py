"""Whole-home 7-device power normalization, telemetry integration, and tariff pricing."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Any

from smart_home_energy.core.domain import TAIPEI, utcnow
from smart_home_energy.core.tariffs import (
    PLANS,
    estimate_incremental_cost,
    household_estimate,
    selected_tariff,
)

DEVICE_META: list[tuple[str, str, str]] = [
    ("ac-1", "冷氣", "scheduled"),
    ("washer-1", "洗衣機", "scheduled"),
    ("bulb-1", "智慧燈泡", "realtime"),
    ("tv-1", "智慧電視", "realtime"),
    ("curtain-1", "智慧窗簾", "realtime"),
    ("fan-1", "電風扇", "realtime"),
    ("robot-vacuum-1", "掃地機器人", "realtime"),
]


def extract_power_w(device_id: str, state: dict[str, Any] | None) -> tuple[float, str]:
    """Return (power_w, source) where source is 'measured' or 'estimated'."""
    if not isinstance(state, dict):
        return 0.0, "estimated"

    if "power_w" in state and isinstance(state["power_w"], (int, float)):
        return max(0.0, float(state["power_w"])), "measured"

    if "power_watts" in state and isinstance(state["power_watts"], (int, float)):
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
        return "移動中" if state.get("status") == "moving" or state.get("transitioning") else f"靜止 ({round(float(state.get('position', 0)))}%)"
    if device_id == "fan-1":
        return f"運轉中 · {state.get('speed', 1)} 檔" if state.get("power") else "待機"
    if device_id == "robot-vacuum-1":
        st = str(state.get("status", "docked"))
        return {"docked": "已停靠", "charging": "充電中", "cleaning": "清掃中", "paused": "已暫停", "returning": "回充中"}.get(st, st)
    return "線上"


def _parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _price_segments(tariff, segments: list[tuple[datetime, float, float]]) -> tuple[float, str | None]:
    if not segments:
        return 0.0, None
    if not tariff.official:
        return round(float(tariff.segment_cost(segments)), 4), None

    snapshot = {**tariff.official, "reserved_segments": [], "reserved_kwh": {}}
    valid_segments: list[tuple[datetime, float, float]] = []
    missing_months: set[str] = set()
    for start, seconds, power in segments:
        end = start + timedelta(seconds=seconds)
        cursor = start
        while cursor < end:
            local = cursor.astimezone(TAIPEI)
            next_month = (
                local.replace(day=28, hour=0, minute=0, second=0, microsecond=0)
                + timedelta(days=4)
            ).replace(day=1)
            stop = min(end, next_month)
            month = local.strftime("%Y-%m")
            if month in snapshot.get("baseline_kwh", {}):
                valid_segments.append((cursor, (stop - cursor).total_seconds(), power))
            else:
                missing_months.add(month)
            cursor = stop

    warning = None
    if missing_months:
        warning = f"正式電價缺少 {', '.join(sorted(missing_months))} 的基準用電，未填月份暫不計入正式電費"

    if not valid_segments:
        return 0.0, warning
    try:
        return round(float(estimate_incremental_cost(snapshot, valid_segments)), 4), warning
    except ValueError as err:
        return 0.0, str(err)


def build_energy_overview(repo, hems) -> dict[str, Any]:
    real = utcnow()
    tariff = selected_tariff(repo, hems.tariff())
    tariff_cfg = repo.meta("tariff_settings", {"plan": "simulated", "baseline_kwh": {}})
    plan_key = tariff_cfg.get("plan", "simulated")
    plan_label = "模擬費率" if plan_key == "simulated" else PLANS.get(plan_key, plan_key)

    with repo.transaction() as db:
        raw_samples = [
            (row[0], json.loads(row[1]))
            for row in db.execute("SELECT device_id, data FROM samples ORDER BY id ASC")
        ]
        raw_segments = [
            (row[0], row[1], row[2], float(row[3] or 0.0))
            for row in db.execute(
                "SELECT device_id, start, end, power_w FROM energy_segments ORDER BY start ASC"
            )
        ]

    # Group samples per device and build normalized sample list for backward compatibility
    samples_by_device: dict[str, list[dict[str, Any]]] = {d[0]: [] for d in DEVICE_META}
    normalized_samples: list[dict[str, Any]] = []
    bucket_power: dict[str, dict[str, float]] = {}

    for dev_id, payload in raw_samples:
        pw, _ = extract_power_w(dev_id, payload)
        if dev_id in samples_by_device:
            samples_by_device[dev_id].append(payload)
        obs = payload.get("observed_at")
        if isinstance(obs, str) and len(obs) >= 19:
            sec_key = obs[:19]
            bucket_power.setdefault(sec_key, {})[dev_id] = pw
        normalized_samples.append({"device_id": dev_id, **payload, "power_w": pw})

    # Build whole-home aggregated power series (last 180 seconds)
    power_series = [
        {"at": sec, "power_w": round(sum(vals.values()), 1)}
        for sec, vals in sorted(bucket_power.items())[-180:]
    ]

    # Group permanent energy_segments for scheduled devices
    persisted_segments: dict[str, list[tuple[datetime, float, float]]] = {}
    for dev_id, start_s, end_s, pw in raw_segments:
        s_dt, e_dt = _parse_dt(start_s), _parse_dt(end_s)
        if s_dt and e_dt and e_dt > s_dt:
            persisted_segments.setdefault(dev_id, []).append(
                (s_dt, (e_dt - s_dt).total_seconds(), max(0.0, pw))
            )

    warnings: list[str] = []
    device_rows: list[dict[str, Any]] = []
    all_telemetry_segments: list[tuple[datetime, float, float]] = []

    for dev_id, name, category in DEVICE_META:
        state = repo.device(dev_id)
        obs_dt = _parse_dt(state.get("observed_at")) if isinstance(state, dict) else None
        is_fresh = obs_dt is not None and -2 <= (real - obs_dt).total_seconds() <= 10
        live_power, power_source = extract_power_w(dev_id, state)
        if not is_fresh:
            live_power = 0.0

        # Build telemetry segments for this device
        if dev_id in persisted_segments and persisted_segments[dev_id]:
            dev_segments = persisted_segments[dev_id]
        else:
            dev_segments = []
            prev_dt: datetime | None = None
            prev_boot: str | None = None
            prev_pw = 0.0
            for item in samples_by_device.get(dev_id, []):
                cur_dt = _parse_dt(item.get("observed_at"))
                if cur_dt is None:
                    continue
                cur_boot = item.get("boot_id")
                cur_pw, _ = extract_power_w(dev_id, item)
                if prev_dt is not None and (prev_boot == cur_boot or prev_boot is None):
                    dt_sec = (cur_dt - prev_dt).total_seconds()
                    if 0 < dt_sec <= 10.0 and prev_pw > 0:
                        dev_segments.append((prev_dt, dt_sec, prev_pw))
                prev_dt, prev_boot, prev_pw = cur_dt, cur_boot, cur_pw

        dev_kwh = sum(sec * pw / 3_600_000.0 for _, sec, pw in dev_segments)
        dev_cost, dev_warn = _price_segments(tariff, dev_segments)
        if dev_warn and dev_warn not in warnings:
            warnings.append(dev_warn)
        all_telemetry_segments.extend(dev_segments)

        device_rows.append(
            {
                "device_id": dev_id,
                "name": name,
                "category": category,
                "fresh": is_fresh,
                "status_text": _status_text(dev_id, state, is_fresh),
                "power_w": round(live_power, 1),
                "power_source": power_source,
                "energy_kwh": round(dev_kwh, 5),
                "cost": round(dev_cost, 3),
                "share_percent": 0.0,
            }
        )

    total_power_w = round(sum(row["power_w"] for row in device_rows), 1)
    active_devices = sum(1 for row in device_rows if row["power_w"] > 0)
    telemetry_kwh = round(sum(row["energy_kwh"] for row in device_rows), 5)
    telemetry_cost, total_warn = _price_segments(tariff, all_telemetry_segments)
    if total_warn and total_warn not in warnings:
        warnings.append(total_warn)

    # Calculate share percent (prefer kWh share; fallback to live power share)
    if telemetry_kwh > 0:
        for row in device_rows:
            row["share_percent"] = round(row["energy_kwh"] / telemetry_kwh * 100.0, 1)
    elif total_power_w > 0:
        for row in device_rows:
            row["share_percent"] = round(row["power_w"] / total_power_w * 100.0, 1)

    try:
        incremental_cost = round(float(household_estimate(repo, hems.tariff())), 2)
    except ValueError as err:
        incremental_cost = 0.0
        if str(err) not in warnings:
            warnings.append(str(err))

    return {
        "incremental_cost": incremental_cost,
        "tasks": repo.recent_tasks(),
        "samples": normalized_samples[-900:],
        "tariff_info": {
            "plan": plan_key,
            "plan_label": plan_label,
            "official": bool(tariff.official),
        },
        "summary": {
            "total_power_w": total_power_w,
            "active_devices": active_devices,
            "total_devices": len(DEVICE_META),
            "telemetry_kwh": telemetry_kwh,
            "telemetry_cost": round(telemetry_cost, 2),
            "warning": "；".join(warnings) if warnings else None,
        },
        "devices": device_rows,
        "power_series": power_series,
    }
