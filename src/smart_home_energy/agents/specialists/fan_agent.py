"""Fan specialist agent with MCP-first tool execution, durable queueing, and feedback confirmation."""
from __future__ import annotations

from hashlib import sha256
import inspect
import json
from typing import Any
from uuid import uuid4

from smart_home_energy.core.domain import encode, utcnow
from smart_home_energy.devices.fan.domain import FAN_ID, FAN_IDS, FAN_NAMES, MAX_SPEED, MIN_SPEED, VALID_MODES
from smart_home_energy.devices.fan.service import is_fresh_in_repo, parse_fan_command



def resolve_fan_targets(text: str) -> list[str] | None:
    """回傳指定的電風扇清單；若沒指明幾號則回傳 None（代表需要反問使用者）。"""
    clean = text.replace(" ", "")
    has_1 = any(k in clean for k in ("1號", "一號", "fan-1", "右邊", "右側", "客廳電風扇1"))
    has_2 = any(k in clean for k in ("2號", "二號", "fan-2", "窗邊", "左邊", "左側", "電風扇2"))
    has_all = any(k in clean for k in ("兩台", "全部", "所有電風扇", "一起", "都開", "都關"))
    if has_all or (has_1 and has_2):
        return ["fan-1", "fan-2"]
    if has_1:
        return ["fan-1"]
    if has_2:
        return ["fan-2"]
    return None


class FanTools:
    """Device-scoped tools for Fan Agent (`fan-1` only). Submits to durable queue; never mutates device directly."""

    def __init__(self, repo, root_id: str, original_text: str):
        self.repo = repo
        self.root_id = root_id
        self.original_text = original_text

    def get_fan_context(self, device_id: str | None = None) -> dict[str, object]:
        tid = device_id if device_id in FAN_IDS else FAN_ID
        state, is_fresh = is_fresh_in_repo(self.repo, utcnow(), tid)
        fans = {}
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
            "scope": "只能依使用者需求提交客廳智慧電風扇 fan-1 控制至佇列，並等待設備回報確認",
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

        current, is_fresh = is_fresh_in_repo(self.repo, utcnow(), device_id)
        if not is_fresh or current is None:
            raise ValueError("目前沒有收到新鮮的電風扇狀態，尚未送出指令；請確認電風扇與 MQTT／Matter 連線。")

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
            "message": f"{FAN_NAMES.get(device_id, device_id)}設定已排入控制佇列，等待設備回報確認",
        }

    def call(self, name: str, arguments: dict) -> dict[str, object]:
        if not isinstance(arguments, dict):
            raise ValueError("工具參數須為物件")
        if name not in {"get_fan_context", "control_fan"}:
            raise ValueError("Fan Agent 工具不允許控制其他設備")
        method = getattr(self, name)
        inspect.signature(method).bind(**arguments)
        return method(**arguments)


FAN_SYSTEM = """你是 Fan Agent，負責控制兩台智慧電風扇：1號電風扇（fan-1）與 2號電風扇（fan-2）。
【重複設備消歧規則】如果使用者只說「開電風扇」「關電風扇」而沒有指明 1號／2號（或兩台），絕對不要猜測，必須回傳：{"ask":"家裡目前有『1號電風扇』和『2號電風扇』，請問您要操作哪一台，還是兩台都操作？"}使用繁體中文，每回合只回傳一個 JSON 物件。
系統已將目前電風扇狀態與 fresh 旗標放在使用者訊息的 tool_result 欄位，不需重複呼叫 get_fan_context。
若設備狀態 fresh=false，請以 {"ask":"目前沒有收到新鮮的電風扇狀態，請確認設備與 MQTT／Matter 連線"} 告知使用者，不得送出控制。
可根據使用者情境需求推理目標狀態：
- 例如「打開電風扇」、「吹風」：power=true。
- 例如「風速調到 3 檔」、「風大一點」：speed=3（支援 1～5 檔）。
- 例如「開啟擺頭」、「左右轉」：oscillate=true；「固定方向」、「不要轉」：oscillate=false。
- 例如「切到自然風 / 睡眠風」：mode="natural" 或 "sleep"（正常風為 "normal"）。
- 例如「定時 2 小時關機」：timer_minutes=120（範圍 0～480 分鐘）。
- 例如「關閉電風扇」：power=false。
- 「不要開／先不要開」代表目標是關閉（若目前已開啟設 power=false；若已關閉直接回覆維持關閉）。
- 若同一句同時包含開啟／調大風速與關閉電風扇的矛盾要求，請以 {"ask":"<給使用者的具體問題，例如：同時收到開啟和關閉電風扇的要求，請問要開還是關？>"} 反問使用者，不得送出控制。

工具呼叫格式：
{"tool":"control_fan","arguments":{"device_id":"fan-1","power":true,"speed":3,"oscillate":true,"mode":"normal","timer_minutes":0},"summary":"簡短摘要"}
（不需要修改的欄位請設為 null 或省略）
若僅查詢電風扇狀態，可直接回傳：{"finish":"<給使用者的狀態回覆，例如：客廳電風扇目前開啟中，風速 2 檔，固定方向，功率 24W>"}
若指令完全無法理解或資訊不足，回傳：{"ask":"<給使用者的具體問題，例如：請問要把電風扇開到幾檔，或是要關閉電風扇？>"}
提交命令不代表設備已完成，必須等待設備回報確認狀態。不得控制 fan-1 以外的任何設備，不得回傳 Markdown 或 JSON 以外的文字。"""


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
    tools = FanTools(repo, root_id, original_text)
    mcp = SmartHomeMCPServer(repo)
    status = "failed"
    message = "電風扇指令未完成"
    provider_name = "none"

    if progress:
        progress("Fan Agent 正在分析電風扇控制需求")

    def _run_deterministic(provider_label: str, summary_label: str, context: dict[str, Any]) -> tuple[str, str]:
        current = context.get("state") if isinstance(context.get("state"), dict) else None
        parsed = parse_fan_command(original_text, current)
        if parsed.get("no_op"):
            return "completed", "電風扇目前是關閉的，會維持關閉。"
        if parsed.get("conflict"):
            return "needs_details", "同時收到開啟和關閉電風扇的要求，請問要開還是關？"
        if parsed.get("unknown"):
            return "needs_details", "我不確定要怎麼調整電風扇，可以說：開／關、1–5 檔、擺頭、自然風。"
        if parsed.get("query_only"):
            if not current:
                return "needs_details", "目前沒有收到電風扇狀態，請確認設備與連線。"
            power_label = "開啟（運作中）" if current.get("power") else "關閉（待機中）"
            osc_label = "擺頭中" if current.get("oscillate") else "固定方向"
            return (
                "completed",
                f"客廳電風扇目前為{power_label}，風速 {current.get('speed', 2)} 檔，{osc_label}，模式 {current.get('mode', 'normal')}，即時功率 {current.get('power_w', 0)}W。",
            )
        if not context.get("fresh"):
            return "needs_details", "目前沒有收到新鮮的電風扇狀態，尚未送出指令；請確認電風扇與 MQTT／Matter 連線。"
        args = {k: v for k, v in parsed.items() if k != "query_only"}
        targets = resolve_fan_targets(original_text)
        if targets is None:
            return "needs_details", "家裡目前有『1號電風扇』和『2號電風扇』，請問您要操作哪一台，還是兩台都操作？"
        msgs = []
        for tid in targets:
            t_args = dict(args, device_id=tid)
            result = mcp.call_tool_value("Fan Agent", "control_fan", t_args, tool_instance=tools, run_id=run_id, provider=provider_label, device_id=tid, summary=summary_label)
            msgs.append(str(result["message"]))
        return "completed", "；".join(msgs)

    context: dict[str, Any] = {}
    try:
        context = mcp.call_tool_value("Fan Agent", "get_fan_context", {}, tool_instance=tools)
        if not budget.providers:
            provider_name = "deterministic-fan-agent"
            status, message = _run_deterministic(provider_name, "無模型環境確定性電風扇控制", context)
        else:
            messages = [
                {"role": "system", "content": FAN_SYSTEM},
                {"role": "user", "content": json.dumps({"text": original_text, "tool_result": context}, ensure_ascii=False)},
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
                        status = "needs_details" if "ask" in action else "completed"
                        message = text_out
                        break
                    if set(action) != {"tool", "arguments", "summary"} or not isinstance(action["summary"], str):
                        raise ValueError("工具動作格式不符")
                    result = mcp.call_tool_value(
                        "Fan Agent",
                        action["tool"],
                        action["arguments"],
                        tool_instance=tools,
                        run_id=run_id,
                        provider=provider_name,
                        device_id=FAN_ID,
                        summary=action["summary"],
                    )
                    messages.extend(
                        [
                            {"role": "assistant", "content": reply},
                            {"role": "user", "content": json.dumps({"tool_result": result}, ensure_ascii=False)},
                        ]
                    )
                    if action["tool"] == "control_fan":
                        status = "completed"
                        message = str(result["message"])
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
            status = "needs_details"
            message = str(fallback_error)
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = str(error)
        status = "needs_details"

    run = AgentRun(
        run_id,
        event.event_id,
        status,
        provider_name,
        budget.count - before,
        budget.monotonic() - started,
        message,
        parent_id,
        FAN_ID,
        "Fan Agent",
    )
    repo.record_run(run)
    return encode(run)