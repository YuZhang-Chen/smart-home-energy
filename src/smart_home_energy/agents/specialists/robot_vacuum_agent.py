"""Robot Vacuum specialist agent with MCP-first tool execution and durable queueing."""
from __future__ import annotations

from hashlib import sha256
import inspect
import json
import re
from typing import Any
from uuid import uuid4

from smart_home_energy.core.domain import decode, encode, utcnow
from smart_home_energy.devices.robot_vacuum.domain import (
    MODES,
    ROBOT_VACUUM_ID,
    RobotVacuumState,
    fresh,
)

STATUS_LABELS = {
    "docked": "停靠中",
    "charging": "充電中",
    "cleaning": "清掃中",
    "paused": "已暫停",
    "returning": "返回充電座中",
}

MODE_LABELS = {
    "quiet": "安靜模式",
    "standard": "標準模式",
    "strong": "強力模式",
}


def _get_state_and_fresh(repo) -> tuple[dict[str, Any] | None, bool]:
    data = repo.device(ROBOT_VACUUM_ID)
    if not data:
        return None, False
    try:
        state = decode(RobotVacuumState, data)
        return data, fresh(state, utcnow())
    except (ValueError, TypeError, KeyError):
        return data, False


def parse_robot_vacuum_command(text: str, current: dict[str, Any] | None) -> dict[str, Any]:
    t = re.sub(r"掃地機器人|掃地機|吸塵機器人|機器人", "", text.strip())

    has_query = bool(re.search(r"電量|多少|幾%|狀態|進度|面積|好了嗎|充飽|在做什麼|？|\?", t))
    has_request_prefix = bool(re.search(r"幫我|請|讓|把|麻煩|開始|叫", t))
    if has_query and not has_request_prefix:
        return {"query_only": True}

    if re.search(
        r"(?:先不要|不要|別|不用)\s*(?:開始|啟動|開啟|打開|清掃|打掃|掃地|吸地|繼續|回充|回充電座|回去充電|去充電|回家|暫停|停一下|停止|停下|關掉|關閉|start|clean|dock|return|pause|stop)",
        t,
        re.I,
    ):
        return {"no_op": True}

    mode: str | None = None
    if re.search(r"安靜|靜音|小聲|輕柔|quiet", t, re.I):
        mode = "quiet"
    elif re.search(r"強力|強勁|最大|超強|強檔|strong", t, re.I):
        mode = "strong"
    elif re.search(r"標準|一般|普通|正常|standard", t, re.I):
        mode = "standard"

    has_dock = bool(re.search(r"回充|回充電座|回去充電|去充電|回家|dock|return", t, re.I))
    has_pause = bool(re.search(r"暫停|停一下|停止|停下|關掉|關閉|pause|stop", t, re.I))
    has_start = bool(re.search(r"開始|啟動|開啟|打開|清掃|打掃|掃地|吸地|繼續|start|clean", t, re.I))

    if has_start and (has_dock or has_pause):
        return {"conflict": True}

    action: str | None = None
    if has_dock:
        action = "dock"
    elif has_pause:
        action = "pause"
    elif has_start:
        action = "start"

    if action is None and mode is None:
        return {"query_only": True}

    result: dict[str, Any] = {"query_only": False}
    if action is not None:
        result["action"] = action
    if mode is not None:
        result["mode"] = mode
    return result


class RobotVacuumTools:
    """Device-scoped tools for Robot Vacuum Agent (`robot-vacuum-1` only)."""

    def __init__(self, repo, root_id: str, original_text: str):
        self.repo = repo
        self.root_id = root_id
        self.original_text = original_text

    def get_robot_vacuum_context(self) -> dict[str, object]:
        state, is_fresh = _get_state_and_fresh(self.repo)
        return {
            "device_id": ROBOT_VACUUM_ID,
            "state": state,
            "fresh": is_fresh,
            "supported_actions": ["start", "pause", "dock"],
            "supported_modes": list(MODES),
            "scope": "只能依使用者需求控制客廳掃地機器人 robot-vacuum-1（開始清掃、暫停、返回充電座、切換吸力模式）",
        }

    def control_robot_vacuum(
        self,
        device_id: str = ROBOT_VACUUM_ID,
        action: str | None = None,
        mode: str | None = None,
    ) -> dict[str, object]:
        if device_id != ROBOT_VACUUM_ID:
            raise ValueError("Robot Vacuum Agent 只能控制 robot-vacuum-1")
        if action is None and mode is None:
            raise ValueError("control_robot_vacuum 至少需指定 action 或 mode")
        if action is not None and action not in {"start", "pause", "dock"}:
            raise ValueError("action 僅支援 start、pause、dock")
        if mode is not None and mode not in MODES:
            raise ValueError("mode 僅支援 quiet、standard、strong")

        current, is_fresh = _get_state_and_fresh(self.repo)
        if not is_fresh or current is None:
            raise ValueError("目前沒有收到新鮮的掃地機器人狀態，請確認設備與 MQTT 連線。")

        payload: dict[str, Any] = {
            "device_id": ROBOT_VACUUM_ID,
            "source": "Robot Vacuum Agent",
            "authorization_ref": f"household:{self.root_id}",
        }
        done_parts: list[str] = []
        if mode is not None:
            payload["mode"] = mode
            done_parts.append(f"切換為{MODE_LABELS[mode]}")
        if action is not None:
            payload["action"] = action
            action_text = {
                "start": "開始清掃",
                "pause": "暫停清掃",
                "dock": "返回充電座",
            }[action]
            done_parts.append(action_text)

        request_id = sha256(f"{self.root_id}:{ROBOT_VACUUM_ID}".encode()).hexdigest()
        self.repo.submit(request_id, "set_robot_vacuum", payload)

        return {
            "request_id": request_id,
            "status": "pending",
            "device_id": ROBOT_VACUUM_ID,
            "target": {k: v for k, v in (("action", action), ("mode", mode)) if v is not None},
            "message": f"掃地機器人指令已排入控制佇列：{'並'.join(done_parts)}，等待設備回報確認",
        }

    def call(self, name: str, arguments: dict) -> dict[str, object]:
        if not isinstance(arguments, dict):
            raise ValueError("工具參數須為物件")
        if name not in {"get_robot_vacuum_context", "control_robot_vacuum"}:
            raise ValueError("Robot Vacuum Agent 工具不允許控制其他設備")
        method = getattr(self, name)
        inspect.signature(method).bind(**arguments)
        return method(**arguments)


ROBOT_VACUUM_SYSTEM = """你是 Robot Vacuum Agent，專門負責控制客廳掃地機器人 robot-vacuum-1。使用繁體中文，每回合只回傳一個 JSON 物件。
系統已將目前掃地機器人狀態與 fresh 旗標放在使用者訊息的 tool_result 欄位，不需重複呼叫 get_robot_vacuum_context。
若設備狀態 fresh=false，請以 {"ask":"目前沒有收到新鮮的掃地機器人狀態，請確認設備與 MQTT 連線"} 告知使用者，不得送出控制。
可根據使用者需求推理目標控制：
- 開始掃地／啟動清掃：action="start"
- 暫停清掃／停一下：action="pause"
- 返回充電座／回充／回家充電：action="dock"
- 切換吸力模式：mode="quiet"（安靜）、"standard"（標準）、"strong"（強力），可單獨切換或與 action 同時指定。

工具呼叫格式：
{"tool":"control_robot_vacuum","arguments":{"device_id":"robot-vacuum-1","action":"start","mode":"strong"},"summary":"簡短摘要"}
（不需要的欄位請設為 null 或省略）
若僅查詢掃地機器人狀態（電量、進度、面積、模式），可直接回傳：{"finish":"<給使用者的狀態回覆，例如：掃地機器人目前停靠中，電量 95%，標準模式>"}
若使用者表達「先不要掃地」等否定語句，請回覆不操作，不得送出控制。
若同一句同時包含開始清掃與暫停／回充等矛盾要求，請以 {"ask":"<給使用者的具體問題，例如：同時收到開始清掃與返回充電座的要求，請問要開始清掃還是回充？>"} 反問使用者，不得送出控制。
若指令無法理解或資訊不足，回傳：{"ask":"<給使用者的具體問題，例如：請問要讓掃地機器人開始清掃、暫停還是返回充電座？>"}
不得控制 robot-vacuum-1 以外的任何設備，不得回傳 Markdown 或 JSON 以外的文字。"""


async def robot_vacuum_session(repo, event, budget, parent_id, root_id, progress=None):
    """Run Robot Vacuum Agent with LLM provider and deterministic fallback."""
    from smart_home_energy.agents.mcp.server import MCPToolExecutionError, SmartHomeMCPServer
    from smart_home_energy.agents.runtime import (
        ProviderConfigurationError,
        ProviderUnavailable,
        validate_agent_reply_text,
    )
    from smart_home_energy.storage.repository import AgentRun

    started = budget.monotonic()
    before = budget.count
    run_id = uuid4().hex
    original_text = event.payload.get("text", "")
    tools = RobotVacuumTools(repo, root_id, original_text)
    mcp = SmartHomeMCPServer(repo)
    status = "failed"
    message = "掃地機器人指令未完成"
    provider_name = "none"

    if progress:
        progress("Robot Vacuum Agent 正在分析掃地機器人控制需求")

    def _run_deterministic(provider_label: str, summary_label: str, context: dict[str, Any]) -> tuple[str, str]:
        current = context.get("state") if isinstance(context.get("state"), dict) else None
        parsed = parse_robot_vacuum_command(original_text, current)
        if parsed.get("no_op"):
            return "completed", "好的，不會操作掃地機器人。"
        if parsed.get("conflict"):
            return "needs_details", "同時收到開始清掃與暫停／回充的要求，請問要開始清掃、暫停還是返回充電座？"
        if parsed.get("query_only"):
            if not current:
                return "needs_details", "目前沒有收到掃地機器人狀態，請確認設備與連線。"
            st = STATUS_LABELS.get(str(current.get("status", "")), str(current.get("status", "未知")))
            md = MODE_LABELS.get(str(current.get("mode", "")), str(current.get("mode", "標準模式")))
            bat = round(float(current.get("battery", 0)))
            prog = round(float(current.get("progress", 0)))
            area = float(current.get("cleaned_area_m2", 0))
            return (
                "completed",
                f"掃地機器人目前為{st}，模式為{md}，電量 {bat}%，清掃進度 {prog}%，累計清掃面積 {area:.1f} m²。",
            )
        if not context.get("fresh"):
            return "needs_details", "目前沒有收到新鮮的掃地機器人狀態，請確認設備與 MQTT 連線。"
        args = {k: v for k, v in parsed.items() if k != "query_only"}
        args["device_id"] = ROBOT_VACUUM_ID
        result = mcp.call_tool_value(
            "Robot Vacuum Agent",
            "control_robot_vacuum",
            args,
            tool_instance=tools,
            run_id=run_id,
            provider=provider_label,
            device_id=ROBOT_VACUUM_ID,
            summary=summary_label,
        )
        return "completed", str(result["message"])

    context: dict[str, Any] = {}
    try:
        context = mcp.call_tool_value("Robot Vacuum Agent", "get_robot_vacuum_context", {}, tool_instance=tools)
        if not budget.providers:
            provider_name = "deterministic-robot-vacuum-agent"
            status, message = _run_deterministic(provider_name, "無模型環境確定性掃地機器人控制", context)
        else:
            messages = [
                {"role": "system", "content": ROBOT_VACUUM_SYSTEM},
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
                    if "tool" in action and "arguments" not in action:
                        action["arguments"] = {}
                    if "tool" in action and "summary" not in action:
                        action["summary"] = f"執行 {action['tool']}"
                    if set(action) in ({"ask"}, {"finish"}):
                        text_out = validate_agent_reply_text(action.get("ask", action.get("finish")))
                        status = "needs_details" if "ask" in action else "completed"
                        message = text_out
                        break
                    if set(action) != {"tool", "arguments", "summary"} or not isinstance(action["summary"], str):
                        raise ValueError("工具動作格式不符")
                    result = mcp.call_tool_value(
                        "Robot Vacuum Agent",
                        action["tool"],
                        action["arguments"],
                        tool_instance=tools,
                        run_id=run_id,
                        provider=provider_name,
                        device_id=ROBOT_VACUUM_ID,
                        summary=action["summary"],
                    )
                    messages.extend(
                        [
                            {"role": "assistant", "content": reply},
                            {"role": "user", "content": json.dumps({"tool_result": result}, ensure_ascii=False)},
                        ]
                    )
                    if action["tool"] == "control_robot_vacuum":
                        status = "completed"
                        message = str(result["message"])
                        break
                except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
                    if not isinstance(error, MCPToolExecutionError):
                        repo.log_tool(run_id, {"protocol": "MCP", "role": "Robot Vacuum Agent", "device_id": ROBOT_VACUUM_ID, "error": str(error)})
                    messages.append({"role": "user", "content": json.dumps({"error": str(error)}, ensure_ascii=False)})
    except (ProviderUnavailable, ProviderConfigurationError):
        try:
            provider_name = "deterministic-robot-vacuum-fallback"
            status, message = _run_deterministic(provider_name, "模型不可用降級確定性掃地機器人控制", context)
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
        ROBOT_VACUUM_ID,
        "Robot Vacuum Agent",
    )
    repo.record_run(run)
    return encode(run)
