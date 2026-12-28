"""Persistent virtual smart fan; its reported state is the source of truth."""

from dataclasses import replace
from datetime import datetime, timedelta
import logging
import math
import os
import time
from uuid import uuid4

from smart_home_energy.core.config import HemsSettings, Settings
from smart_home_energy.core.domain import decode, encode, utcnow
from smart_home_energy.core.service_lock import service_lock
from smart_home_energy.devices.fan.domain import (
    FAN_ID,
    FAN_IDS,
    FanCommand,
    FanResult,
    FanState,
    calculate_fan_watts,
)
from smart_home_energy.devices.washer.service import WasherTransport
from smart_home_energy.storage.repository import Repository
from smart_home_energy.transport.simulator import integrate_energy

MAX_INTEGRATION_SECONDS = 60.0


class VirtualFan:
    def __init__(self, repo: Repository, real: datetime | None = None, device_id: str = FAN_ID):
        self.repo = repo
        self.device_id = device_id
        real = real or utcnow()
        previous = repo.meta("fan_state")
        if previous:
            if isinstance(previous, dict) and "power_watts" in previous and "power_w" not in previous:
                previous = {k: v for k, v in previous.items() if k != "power_watts"}
                previous["power_w"] = float(repo.meta("fan_state").get("power_watts", 0.0))
            state = decode(FanState, previous)
            watts = calculate_fan_watts(state.power, state.speed, state.oscillate)
            self.state = replace(
                state,
                device_id=self.device_id,
                boot_id=uuid4().hex,
                sequence=0,
                observed_at=real,
                power_w=watts,
            )
        else:
            self.state = FanState(uuid4().hex, 0, real, device_id=self.device_id)
        with repo.transaction():
            repo.set_meta("fan_state", self.state)

    def tick(self, real: datetime | None = None) -> FanState:
        real = real or utcnow()
        with self.repo.transaction():
            seq = self.state.sequence + 1
            elapsed = (real - self.state.observed_at).total_seconds()
            delta_kwh = integrate_energy(self.state.power_w, elapsed) if 0 < elapsed <= MAX_INTEGRATION_SECONDS else 0.0
            state = replace(
                self.state,
                sequence=seq,
                observed_at=real,
                energy_kwh=self.state.energy_kwh + delta_kwh,
            )

            if state.power and state.timer_ends_at is not None:
                remaining_sec = (state.timer_ends_at - real).total_seconds()
                if remaining_sec <= 0:
                    state = replace(
                        state,
                        power=False,
                        timer_minutes=0,
                        timer_ends_at=None,
                        power_w=0.0,
                        state_version=state.state_version + 1,
                    )
                else:
                    rem_min = max(1, math.ceil(remaining_sec / 60))
                    state = replace(state, timer_minutes=rem_min)

            if state.power and state.mode == "natural":
                breeze_cycle = [1, 2, 3, 2]
                dynamic_speed = breeze_cycle[(seq // 4) % len(breeze_cycle)]
                state = replace(
                    state,
                    speed=dynamic_speed,
                    power_w=calculate_fan_watts(True, dynamic_speed, state.oscillate),
                )
            else:
                state = replace(
                    state,
                    power_w=calculate_fan_watts(state.power, state.speed, state.oscillate),
                )

            self.state = state
            self.repo.set_meta("fan_state", state)
            return state

    def handle(self, command: FanCommand, real: datetime | None = None) -> FanResult:
        real = real or utcnow()
        with self.repo.transaction():
            previous = self.repo.meta("fan_command:" + command.command_id)
            if previous:
                if previous["command"] == encode(command):
                    return decode(FanResult, previous["result"])
                return FanResult(
                    command.command_id,
                    command.action_id,
                    False,
                    "命令識別碼已用於其他內容",
                    self.state.boot_id,
                    self.state.state_version,
                    device_id=self.device_id,
                )

            self.tick(real)
            try:
                if command.expires_at <= real or command.expected_boot != self.state.boot_id:
                    raise ValueError("命令過期或設備已重新啟動")

                if command.action == "set":
                    if (
                        command.expected_state_version != self.state.state_version
                        or command.generation < self.state.generation
                    ):
                        raise ValueError("電風扇設定已更新，舊命令不可覆蓋")

                    target_speed = command.speed if command.speed is not None else self.state.speed
                    target_oscillate = (
                        command.oscillate if command.oscillate is not None else self.state.oscillate
                    )
                    target_mode = command.mode if command.mode is not None else self.state.mode

                    auto_turn_on = any(
                        v is not None for v in (command.speed, command.oscillate, command.mode)
                    )
                    target_power = (
                        command.power
                        if command.power is not None
                        else (True if auto_turn_on else self.state.power)
                    )

                    if command.mode == "sleep" and command.speed is None:
                        target_speed = 1

                    target_timer_min = self.state.timer_minutes
                    target_timer_end = self.state.timer_ends_at
                    if not target_power:
                        target_timer_min = 0
                        target_timer_end = None
                    elif command.timer_minutes is not None:
                        target_timer_min = command.timer_minutes
                        target_timer_end = (
                            real + timedelta(minutes=command.timer_minutes)
                            if command.timer_minutes > 0
                            else None
                        )

                    watts = calculate_fan_watts(target_power, target_speed, target_oscillate)
                    self.state = replace(
                        self.state,
                        power=target_power,
                        speed=target_speed,
                        oscillate=target_oscillate,
                        mode=target_mode,
                        timer_minutes=target_timer_min,
                        timer_ends_at=target_timer_end,
                        power_w=watts,
                        state_version=self.state.state_version + 1,
                        generation=command.generation,
                        last_command_id=command.command_id,
                        action_id=command.action_id,
                        fault=None,
                    )
                    self.repo.set_meta("fan_state", self.state)

                result = FanResult(
                    command.command_id,
                    command.action_id,
                    True,
                    "已受理；請以狀態確認",
                    self.state.boot_id,
                    self.state.state_version,
                    device_id=self.device_id,
                )
            except ValueError as error:
                result = FanResult(
                    command.command_id,
                    command.action_id,
                    False,
                    str(error),
                    self.state.boot_id,
                    self.state.state_version,
                    device_id=self.device_id,
                )

            self.repo.set_meta(
                "fan_command:" + command.command_id,
                {"command": encode(command), "result": encode(result)},
            )
            return result


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--device-id", default=FAN_ID, choices=FAN_IDS)
    parser.add_argument("--db", default=None)
    args = parser.parse_args()
    device_id = args.device_id
    logging.basicConfig(level=logging.INFO)
    settings, hems = Settings.from_env(), HemsSettings.from_env()
    default_db = os.getenv("HEMS_FAN_DB", str(hems.device_database) + ".fan") if device_id == FAN_ID else os.getenv("HEMS_FAN2_DB", str(hems.device_database) + ".fan2")
    path = args.db or default_db
    if os.path.abspath(path) in {
        os.path.abspath(hems.database),
        os.path.abspath(hems.device_database),
        os.path.abspath(os.getenv("HEMS_BULB_DB", str(hems.device_database) + ".bulb")),
        os.path.abspath(os.getenv("HEMS_AC_DB", str(hems.device_database) + ".ac")),
        os.path.abspath(os.getenv("HEMS_CURTAIN_DB", str(hems.device_database) + ".curtain")),
        os.path.abspath(os.getenv("HEMS_TV_DB", str(hems.device_database) + ".tv")),
        os.path.abspath(os.getenv("HEMS_ROBOT_VACUUM_DB", str(hems.device_database) + ".robot-vacuum")),
    }:
        raise ValueError("電風扇、燈泡、冷氣、窗簾、電視、掃地機器人、洗衣與控制資料庫須分開")
    with service_lock(path + ".lock"):
        fan = VirtualFan(Repository(path), device_id=device_id)
        transport = WasherTransport(settings, hems.mqtt_root, "device", device_id)
        transport.start()
        try:
            while True:
                for _, command in transport.drain():
                    transport.publish("result", fan.handle(command))
                transport.publish("state", fan.tick())
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            transport.stop()

def is_fresh_in_repo(repo: Repository, real: datetime, device_id: str = FAN_ID) -> tuple[dict | None, bool]:
    state = repo.device(device_id)
    if not state or not state.get("observed_at"):
        return state, False
    try:
        age = (real - datetime.fromisoformat(state["observed_at"])).total_seconds()
        return state, -2 <= age <= 10
    except (TypeError, ValueError):
        return state, False


def parse_fan_command(text: str, current: dict | None = None) -> dict:
    import re
    clean = text.strip()
    if any(k in clean for k in ("狀態", "幾檔", "開著嗎", "有開嗎", "多少瓦", "功耗")):
        return {"query_only": True}

    neg_on = bool(re.search(r"(?:先不要|不要|別|不用)\s*(?:開|打開|開啟)", clean))
    clean_no_neg = re.sub(r"(?:先不要|不要|別|不用)\s*(?:開|打開|開啟)", "", clean)

    norm_target = re.sub(r"(?:[12一二]\s*號|兩台|全部|所有|fan-[12]|右邊|右側|左邊|左側|窗邊|客廳)", "", clean, flags=re.I)
    norm_target_no_neg = re.sub(r"(?:[12一二]\s*號|兩台|全部|所有|fan-[12]|右邊|右側|左邊|左側|窗邊|客廳)", "", clean_no_neg, flags=re.I)

    # 「關閉擺頭」「關閉定時」只針對該功能，不可視為關閉電源
    noun = r"\s*(?:電風扇|風扇)?\s*的?\s*"
    osc_off_re = rf"(?:停止|取消|不要|關掉|關閉|關){noun}(?:左右)?(?:擺頭|搖頭|旋轉|轉動)|不要(?:左右)?轉|固定方向"
    timer_off_re = rf"(?:取消|關掉|關閉){noun}定時"
    norm_power = re.sub(rf"{osc_off_re}|{timer_off_re}", "", norm_target)

    want_off = (
        any(
            k in norm_power
            for k in ("關電風扇", "關閉電風扇", "關風扇", "關閉風扇", "把電風扇關", "把風扇關", "關掉電風扇", "關掉風扇")
        )
        or bool(re.search(r"(?:電風扇|風扇)\s*(?:都)?(?:關掉|關閉|關機|都關)", norm_power))
        or bool(re.search(r"\b(?:fan\s+off|turn\s+off(?:\s+(?:the\s+)?fan)?)\b", clean, re.I))
    )

    want_on = (
        any(
            k in norm_target_no_neg
            for k in ("開電風扇", "打開電風扇", "開風扇", "打開風扇", "開啟電風扇", "開啟風扇")
        )
        or bool(re.search(r"(?:電風扇|風扇)\s*(?:都)?(?:打開|開啟|開機|都開)", norm_target_no_neg))
        or bool(re.search(r"\b(?:fan\s+on|turn\s+on(?:\s+(?:the\s+)?fan)?)\b", clean, re.I))
    )

    result: dict = {}

    if re.search(osc_off_re, norm_target):
        result["oscillate"] = False
    elif any(k in clean for k in ("擺頭", "左右轉", "旋轉", "搖頭", "轉動")):
        result["oscillate"] = True

    zh_num = {"一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5}
    m = re.search(r"([1-5一二兩三四五])\s*(?:檔|段|速)", clean)
    if m:
        raw = m.group(1)
        result["speed"] = int(raw) if raw.isdigit() else zh_num[raw]
    elif any(k in clean for k in ("最大風", "最強風", "開最強", "風大一點", "開大一點", "大一點", "強一點", "調大")):
        cur_speed = (current or {}).get("speed", 2)
        result["speed"] = 5 if "最" in clean else min(5, cur_speed + 1)
    elif any(k in clean for k in ("最小風", "最弱風", "開最弱", "風小一點", "小一點", "弱一點", "調小")):
        cur_speed = (current or {}).get("speed", 2)
        result["speed"] = 1 if "最" in clean else max(1, cur_speed - 1)

    if "自然風" in clean:
        result["mode"] = "natural"
    elif "睡眠" in clean or "睡覺" in clean:
        result["mode"] = "sleep"
    elif "正常風" in clean or "一般風" in clean:
        result["mode"] = "normal"

    m_hr = re.search(r"定時\s*(\d+)\s*(?:小時|個小時)", clean)
    m_min = re.search(r"定時\s*(\d+)\s*(?:分|分鐘)", clean)
    if m_hr:
        result["timer_minutes"] = min(480, int(m_hr.group(1)) * 60)
    elif m_min:
        result["timer_minutes"] = min(480, int(m_min.group(1)))
    elif re.search(timer_off_re, norm_target):
        result["timer_minutes"] = 0

    has_positive_intent = want_on or "speed" in result or result.get("oscillate") is True or "mode" in result
    if (want_off or neg_on) and has_positive_intent:
        return {"conflict": True}

    if neg_on:
        if bool((current or {}).get("power")):
            return {"power": False}
        return {"no_op": True}

    if want_off:
        return {"power": False}

    if want_on:
        result["power"] = True

    if not result:
        return {"unknown": True}
    return result

if __name__ == "__main__":
    main()