"""Fan specialist agent with MCP-first tool execution, durable queueing, and feedback confirmation."""
from __future__ import annotations

from hashlib import sha256
import inspect
import json
import re
from typing import Any
from uuid import uuid4

from smart_home_energy.core.domain import encode, utcnow
from smart_home_energy.devices.fan.domain import FAN_ID, FAN_IDS, FAN_NAMES, MAX_SPEED, MIN_SPEED, VALID_MODES
from smart_home_energy.devices.fan.service import is_fresh_in_repo, parse_fan_command

DISAMBIGUATION_ASK = "家裡目前有『1號電風扇』和『2號電風扇』，請問您要操作哪一台，還是兩台都操作？"


def resolve_fan_targets(text: str) -> list[str] | None:
    """解析使用者指定的電風扇編號；排除後面接「檔/段/速」的風速數字，未指定則回傳 None。"""
    clean = re.sub(r"\s+", "", text)
    no_speed = re.sub(r"[1-5一二兩三四五](?:檔|段|速)", "", clean)
    has_1 = bool(re.search(r"1號|一號|fan-1|右邊|右側|電風扇1(?![檔段速0-9])", no_speed, re.I))
    has_2 = bool(re.search(r"2號|二號|fan-2|窗邊|左邊|左側|電風扇2(?![檔段速0-9])", no_speed, re.I))
    has_all = any(k in no_speed for k in ("兩台", "全部", "所有電風扇", "一起", "都開", "都關", "兩支", "兩個"))
    if has_all or (has_1 and has_2):
        return ["fan-1", "fan-2"]
    if has_1:
        return ["fan-1"]
    if has_2:
        return ["fan-2"]
    return None


class FanTools:
    """Device-scoped tools for Fan Agent (fan-1 and fan-2). Submits to durable queue; never mutates device directly."""

    def __init__(self, repo, root_id: str, original_text: str):
        self.repo = repo
        self.root_id = root_id
        self.original_text = original_text

    def get_fan_context(self, device_id: str | None = None) -> dict[str, object]:
        tid = device_id if device_id in FAN_IDS else FAN_ID
        state, is_fresh = is_fresh_in_repo(self.repo, utcnow(), tid)
        fans: dict[str, dict[str, object]] = {}
        for fid in FAN_IDS:
            st, fr = is_fresh_in_repo(self.repo, utcnow(), fid)
            fans[fid] = {"name": FAN_NAMES[fid], "state": st, "fresh": fr}
        return {
            "device_id": tid,
            "fans": fans,
            "state": state,
            "fresh": is_fresh,
            "speed_range": [MIN_SPEED, MAX_SPEED],
            "supported_modes": sorted(VALID_MODES),
            "timer_range_minutes": [0, 480],
            "scope": "只能依使用者需求提交 1號電風扇（fan-1）與 2號電風扇（fan-2）控制至佇列，並等待設備回報確認",
        }

    def control_fan(
        self,
        device_id: str = FAN_ID,
        power: bool | None = None,
        speed: int | None = None,
        oscillate: bool | None = None,
        mode: str | None = None,
        timer_minutes: int | None = None,
    ) -> dict[str, object]:
        if device_id not in FAN_IDS:
            raise ValueError("Fan Agent 只能控制 fan-1 或 fan-2")
        if all(val is None for val in (power, speed, oscillate, mode, timer_minutes)):
            raise ValueError("control_fan 至少需指定一項電風扇控制參數")
        if power is not None and type(power) is not bool:
            raise ValueError("power 須為布林值")
        if speed is not None:
            if type(speed) is bool or not isinstance(speed, (int, float)) or not MIN_SPEED <= int(speed) <= MAX_SPEED:
                raise ValueError(f"電風扇風速檔位範圍為 {MIN_SPEED}～{MAX_SPEED} 檔")
            speed = int(speed)
        if oscillate is not None and type(oscillate) is not bool:
            raise ValueError("oscillate 須為布林值")
        if mode is not None and mode not in VALID_MODES:
            raise ValueError("模式僅支援 normal、natural、sleep")
        if timer_minutes is not None:
            if type(timer_minutes) is bool or not isinstance(timer_minutes, (int, float)) or not 0 <= int(timer_minutes) <= 480:
                raise ValueError("定時時間範圍為 0～480 分鐘")
            timer_minutes = int(timer_minutes)

        fan_name = FAN_NAMES.get(device_id, device_id)
        current, is_fresh = is_fresh_in_repo(self.repo, utcnow(), device_id)
        if not is_fresh or current is None:
            raise ValueError(f"目前沒有收到新鮮的{fan_name}狀態，尚未送出指令；請確認{fan_name}與 MQTT 連線。")

        effective_power = power
        if effective_power is None and not current.get("power") and (
            speed is not None or oscillate is not None or mode is not None
        ):
            effective_power = True

        payload: dict[str, Any] = {
            "device_id": device_id,
            "source": "Fan Agent",
            "authorization_ref": f"household:{self.root_id}",
        }
        if effective_power is not None:
            payload["power"] = effective_power
        if speed is not None:
            payload["speed"] = speed
        if oscillate is not None:
            payload["oscillate"] = oscillate
        if mode is not None:
            payload["mode"] = mode
        if timer_minutes is not None:
            payload["timer_minutes"] = timer_minutes

        request_id = sha256(f"{self.root_id}:{device_id}".encode()).hexdigest()
        self.repo.submit(request_id, "set_fan", payload)

        return {
            "request_id": request_id,
            "status": "pending",
            "device_id": device_id,
            "target": {k: v for k, v in payload.items() if k in {"power", "speed", "oscillate", "mode", "timer_minutes"}},
            "message": f"{fan_name}設定已排入控制佇列，等待設備回報確認",
        }

    def call(self, name: str, arguments: dict) -> dict[str, object]:
        if not isinstance(arguments, dict):
            raise ValueError("工具參數須為物件")
        if name not in {"get_fan_context", "control_fan"}:
            raise ValueError("Fan Agent 工具不允許控制其他設備")
        method = getattr(self, name)
        inspect.signature(method).bind(**arguments)
        return method(**arguments)


FAN_SYSTEM = """你是 Fan Agent，負責控制兩台客廳智慧電風扇：1號電風扇（fan-1）與 2號電風扇（fan-2）。使用繁體中文，每回合只回傳一個 JSON 物件。
系統已將兩台風扇各自的狀態與 fresh 旗標放在使用者訊息的 tool_result.fans 欄位，不需重複呼叫 get_fan_context。
【重複設備消歧規則】
- 如果使用者未指明要操作 1號（fan-1）、2號（fan-2）或兩台（例如只說「開電風扇」「調到 2 檔」），不得猜測，必須回傳：{"ask":"家裡目前有『1號電風扇』和『2號電風扇』，請問您要操作哪一台，還是兩台都操作？"}。
- 注意：「2 檔」「3 檔」是風速檔位，不是風扇編號。
- 若需同時操作兩台電風扇，請分別呼叫兩次 control_fan（一次 device_id="fan-1"，下回合再呼叫 device_id="fan-2"），全部送出後再回傳 {"finish":"..."}。
- 若其中一台 fresh=false，請僅操作在線的那一台並在 finish 回覆中說明另一台離線；若目標設備全離線，以 {"ask":"..."} 告知。

工具呼叫格式：
{"tool":"control_fan","arguments":{"device_id":"fan-1","power":true,"speed":3,"oscillate":true,"mode":"normal","timer_minutes":0},"summary":"簡短摘要"}
（不需要修改的欄位請設為 null 或省略；device_id 僅允許 "fan-1" 或 "fan-2"）
若僅查詢電風扇狀態或全部控制已完成，回傳：{"finish":"<給使用者的狀態或結果回覆>"}
若指令無法理解或資訊不足，回傳：{"ask":"<給使用者的具體問題>"}
不得控制 fan-1 與 fan-2 以外的任何設備，不得回傳 Markdown 或 JSON 以外的文字。"""


async def fan_session(repo, event, budget, parent_id, root_id, progress=None):
    """Run Fan Agent using the configured LLM provider with deterministic fallback when no model is configured."""
    from smart_home_energy.agents.runtime import (
        ProviderConfigurationError,
        ProviderUnavailable,
        validate_agent_reply_text,
    )
    from smart_home_energy.agents.mcp.server import MCPToolExecutionError, SmartHomeMCPServer
    from smart_home_energy.storage.repository import AgentRun

    started = budget.monotonic()
    before = budget.count
    run_id = uuid4().hex
    original_text = event.payload.get("text", "")
    target_hint = event.payload.get("target_device_id")
    tools = FanTools(repo, root_id, original_text)
    mcp = SmartHomeMCPServer(repo)
    status = "failed"
    message = "電風扇指令未完成"
    provider_name = "none"
    controlled_devices: list[str] = []
    controlled_messages: list[str] = []

    if progress:
        progress("Fan Agent 正在分析電風扇控制需求")

    def _run_deterministic(provider_label: str, summary_label: str, context: dict[str, Any]) -> tuple[str, str]:
        fans_map = context.get("fans") if isinstance(context.get("fans"), dict) else {}
        targets = resolve_fan_targets(original_text)
        # 若 Main Agent 明確委派 fan-2 且文字未含編號，仍優先以文字消歧；若文字明確指定則用文字
        effective_text = original_text
        sample_state = (fans_map.get(targets[0] if targets else FAN_ID) or {}).get("state")
        parsed = parse_fan_command(effective_text, sample_state if isinstance(sample_state, dict) else None)

        # 反問後續接：使用者只回「1號」「2號」「兩台」時，帶回上一輪待確認指令
        pending = repo.meta("fan_pending_command")
        if targets is not None and parsed.get("unknown") and isinstance(pending, dict) and pending.get("parsed"):
            parsed = dict(pending["parsed"])
            with repo.transaction():
                repo.set_meta("fan_pending_command", None)

        if parsed.get("conflict"):
            return "needs_details", "同時收到開啟和關閉電風扇的要求，請問要開還是關？"
        if parsed.get("unknown"):
            return "needs_details", "我不確定要怎麼調整電風扇，可以說：1號／2號電風扇開／關、1–5 檔、擺頭、自然風。"

        if parsed.get("query_only"):
            q_targets = targets or list(FAN_IDS)
            parts = []
            for fid in q_targets:
                info = fans_map.get(fid) or {}
                st = info.get("state")
                fname = FAN_NAMES[fid]
                if not isinstance(st, dict):
                    parts.append(f"{fname}目前沒有收到狀態")
                else:
                    p_lbl = "開啟（運作中）" if st.get("power") else "關閉（待機中）"
                    o_lbl = "擺頭中" if st.get("oscillate") else "固定方向"
                    parts.append(f"{fname}目前為{p_lbl}，風速 {st.get('speed', 2)} 檔，{o_lbl}，功率 {st.get('power_w', 0)}W")
            return "completed", "；".join(parts) + "。"

        if targets is None:
            # 記住待確認指令，等使用者回覆「1號／2號／兩台」時自動執行
            with repo.transaction():
                repo.set_meta("fan_pending_command", {"text": original_text, "parsed": parsed})
            return "needs_details", DISAMBIGUATION_ASK

        if parsed.get("no_op"):
            return "completed", "電風扇目前是關閉的，會維持關閉。"

        with repo.transaction():
            repo.set_meta("fan_pending_command", None)

        ok_msgs: list[str] = []
        err_msgs: list[str] = []
        for tid in targets:
            info = fans_map.get(tid) or {}
            st = info.get("state") if isinstance(info.get("state"), dict) else None
            per_parsed = parse_fan_command(effective_text, st)
            if per_parsed.get("unknown") and not parsed.get("unknown"):
                per_parsed = dict(parsed)
            if not info.get("fresh") or st is None:
                err_msgs.append(f"{FAN_NAMES[tid]}目前離線，尚未送出指令")
                continue
            args = {k: v for k, v in per_parsed.items() if k not in {"query_only", "no_op", "unknown", "conflict"}}
            args["device_id"] = tid
            try:
                result = mcp.call_tool_value(
                    "Fan Agent",
                    "control_fan",
                    args,
                    tool_instance=tools,
                    run_id=run_id,
                    provider=provider_label,
                    device_id=tid,
                    summary=summary_label,
                )
                controlled_devices.append(tid)
                ok_msgs.append(str(result["message"]))
            except (ValueError, MCPToolExecutionError) as err:
                err_msgs.append(str(err))

        if ok_msgs and err_msgs:
            return "completed", "；".join(ok_msgs + err_msgs)
        if ok_msgs:
            return "completed", "；".join(ok_msgs)
        return "needs_details", "；".join(err_msgs) if err_msgs else "無法送出電風扇控制指令"

    context: dict[str, Any] = {}
    try:
        ctx_id = target_hint if target_hint in FAN_IDS else FAN_ID
        context = mcp.call_tool_value("Fan Agent", "get_fan_context", {"device_id": ctx_id}, tool_instance=tools)
        if not budget.providers:
            provider_name = "deterministic-fan-agent"
            status, message = _run_deterministic(provider_name, "無模型環境確定性電風扇控制", context)
        else:
            pending = repo.meta("fan_pending_command")
            user_payload: dict[str, Any] = {"text": original_text, "tool_result": context}
            if isinstance(pending, dict) and pending.get("text"):
                user_payload["pending_fan_request"] = pending["text"]
            messages = [
                {"role": "system", "content": FAN_SYSTEM},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ]
            while True:
                reply = await budget.complete(messages, repo, run_id)
                provider_name = budget.providers[budget.index].name if budget.providers else "none"
                try:
                    if len(reply) > 65536:
                        raise ValueError("模型回覆過大")
                    action = json.loads(reply)
                    if not isinstance(action, dict):
                        raise ValueError("回覆須為 JSON 物件")
                    if set(action) in ({"ask"}, {"finish"}):
                        text_out = validate_agent_reply_text(action.get("ask", action.get("finish")))
                        if "ask" in action:
                            # 若模型反問是哪一台，記錄原指令方便下輪續接
                            if "1號" in text_out and "2號" in text_out:
                                parsed_hint = parse_fan_command(original_text, None)
                                if not parsed_hint.get("unknown"):
                                    with repo.transaction():
                                        repo.set_meta("fan_pending_command", {"text": original_text, "parsed": parsed_hint})
                            status = "completed" if controlled_devices else "needs_details"
                        else:
                            with repo.transaction():
                                repo.set_meta("fan_pending_command", None)
                            status = "completed"
                        message = text_out
                        break
                    if set(action) != {"tool", "arguments", "summary"} or not isinstance(action["summary"], str):
                        raise ValueError("工具動作格式不符")
                    call_dev = action["arguments"].get("device_id") if isinstance(action["arguments"], dict) else FAN_ID
                    call_dev = call_dev if call_dev in FAN_IDS else FAN_ID
                    result = mcp.call_tool_value(
                        "Fan Agent",
                        action["tool"],
                        action["arguments"],
                        tool_instance=tools,
                        run_id=run_id,
                        provider=provider_name,
                        device_id=call_dev,
                        summary=action["summary"],
                    )
                    messages.extend(
                        [
                            {"role": "assistant", "content": reply},
                            {"role": "user", "content": json.dumps({"tool_result": result}, ensure_ascii=False)},
                        ]
                    )
                    if action["tool"] == "control_fan":
                        if call_dev not in controlled_devices:
                            controlled_devices.append(call_dev)
                        controlled_messages.append(str(result["message"]))
                        with repo.transaction():
                            repo.set_meta("fan_pending_command", None)
                        # 若需同時操作兩台，繼續下一輪直到兩台完成；單台或未指定多台則直接完成
                        inferred = resolve_fan_targets(original_text)
                        if not (inferred is not None and len(inferred) > 1 and len(controlled_devices) < len(inferred)):
                            status = "completed"
                            message = "；".join(controlled_messages)
                            break
                except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
                    if not isinstance(error, MCPToolExecutionError):
                        repo.log_tool(run_id, {"protocol": "MCP", "role": "Fan Agent", "device_id": FAN_ID, "error": str(error)})
                    messages.append({"role": "user", "content": json.dumps({"error": str(error)}, ensure_ascii=False)})
    except (ProviderUnavailable, ProviderConfigurationError):
        try:
            provider_name = "deterministic-fan-fallback"
            status, message = _run_deterministic(provider_name, "模型不可用降級確定性電風扇控制", context)
        except ValueError as fallback_error:
            if controlled_devices:
                status = "completed"
                message = "；".join(controlled_messages + [str(fallback_error)])
            else:
                status = "needs_details"
                message = str(fallback_error)
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        if controlled_devices:
            status = "completed"
            message = "；".join(controlled_messages + [str(error)])
        else:
            message = str(error)
            status = "needs_details"

    recorded_device = ",".join(controlled_devices) if controlled_devices else (target_hint if target_hint in FAN_IDS else FAN_ID)
    run = AgentRun(
        run_id,
        event.event_id,
        status,
        provider_name,
        budget.count - before,
        budget.monotonic() - started,
        message,
        parent_id,
        recorded_device,
        "Fan Agent",
    )
    repo.record_run(run)
    return encode(run)
