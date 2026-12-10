"""TV specialist agent with MCP-first tool execution, durable queueing, and feedback confirmation."""
from __future__ import annotations

from hashlib import sha256
import inspect
import json
from typing import Any
from uuid import uuid4

from smart_home_energy.core.domain import encode, utcnow
from smart_home_energy.devices.tv.domain import INPUT_SOURCES, PLAYBACK_STATES, InputSource, PlaybackState, TV_ID
from smart_home_energy.devices.tv.service import is_fresh_in_repo, parse_tv_command


class TVTools:
    """Device-scoped tools for TV Agent (`tv-1` only). Submits to durable queue; never mutates device directly."""

    def __init__(self, repo, root_id: str, original_text: str):
        self.repo = repo
        self.root_id = root_id
        self.original_text = original_text

    def get_tv_context(self) -> dict[str, object]:
        state, is_fresh = is_fresh_in_repo(self.repo, utcnow())
        return {
            "device_id": TV_ID,
            "state": state,
            "fresh": is_fresh,
            "supported_inputs": list(INPUT_SOURCES),
            "supported_playback": list(PLAYBACK_STATES),
            "volume_range": [0, 100],
            "scope": "只能依使用者需求提交客廳智慧電視 tv-1 控制至佇列，並等待設備回報確認",
        }

    def control_tv(
        self,
        device_id: str = TV_ID,
        power: bool | None = None,
        volume: int | None = None,
        muted: bool | None = None,
        input: InputSource | None = None,
        playback: PlaybackState | None = None,
    ) -> dict[str, object]:
        if device_id != TV_ID:
            raise ValueError("TV Agent 只能控制 tv-1")
        if all(val is None for val in (power, volume, muted, input, playback)):
            raise ValueError("control_tv 至少需指定一項電視控制參數")
        if power is not None and type(power) is not bool:
            raise ValueError("power 須為布林值")
        if muted is not None and type(muted) is not bool:
            raise ValueError("muted 須為布林值")
        if volume is not None:
            if type(volume) is bool or not isinstance(volume, (int, float)) or not 0 <= int(volume) <= 100:
                raise ValueError("電視音量範圍為 0～100")
            volume = int(volume)
        if input is not None and input not in INPUT_SOURCES:
            raise ValueError("訊號來源僅支援 HDMI1 至 HDMI4")
        if playback is not None and playback not in PLAYBACK_STATES:
            raise ValueError("播放狀態僅支援 playing、paused、stopped")

        current, is_fresh = is_fresh_in_repo(self.repo, utcnow())
        if not is_fresh or current is None:
            raise ValueError("目前沒有收到新鮮的電視狀態，尚未送出指令；請確認電視與 MQTT／Matter 連線。")

        effective_power = power
        if effective_power is None and not current.get("power") and (
            input is not None or volume is not None or playback == "playing"
        ):
            effective_power = True

        payload: dict[str, Any] = {
            "device_id": TV_ID,
            "source": "TV Agent",
            "authorization_ref": f"household:{self.root_id}",
        }
        if effective_power is not None:
            payload["power"] = effective_power
        if volume is not None:
            payload["volume"] = volume
        if muted is not None:
            payload["muted"] = muted
        if input is not None:
            payload["input"] = input
        if playback is not None:
            payload["playback"] = playback

        request_id = sha256(f"{self.root_id}:{TV_ID}".encode()).hexdigest()
        self.repo.submit(request_id, "tv_control", payload)

        return {
            "request_id": request_id,
            "status": "pending",
            "device_id": TV_ID,
            "target": {k: v for k, v in payload.items() if k in {"power", "volume", "muted", "input", "playback"}},
            "message": "客廳電視設定已排入控制佇列，等待設備回報確認",
        }

    def call(self, name: str, arguments: dict) -> dict[str, object]:
        if not isinstance(arguments, dict):
            raise ValueError("工具參數須為物件")
        if name not in {"get_tv_context", "control_tv"}:
            raise ValueError("TV Agent 工具不允許控制其他設備")
        method = getattr(self, name)
        inspect.signature(method).bind(**arguments)
        return method(**arguments)


TV_SYSTEM = """你是 TV Agent，專門負責控制客廳智慧電視 tv-1。使用繁體中文，每回合只回傳一個 JSON 物件。
系統已將目前電視狀態與 fresh 旗標放在使用者訊息的 tool_result 欄位，不需重複呼叫 get_tv_context。
若設備狀態 fresh=false，請以 {"ask":"目前沒有收到新鮮的電視狀態，請確認設備與 MQTT／Matter 連線"} 告知使用者，不得送出控制。
可根據使用者情境需求推理目標狀態：
- 例如「打開電視」、「想看電影／節目」：power=true（若提到開始看／播放則 playback="playing"）。
- 例如「太吵了」、「聲音小一點」：依目前狀態的 volume 往下降 15～20（最低 0）；「大聲一點」則往上升 15～20（最高 100）。
- 例如「切到遊戲機／第二個 HDMI」：input="HDMI2"（支援 HDMI1、HDMI2、HDMI3、HDMI4）。
- 例如「關閉電視」、「不看了」：power=false。

工具呼叫格式：
{"tool":"control_tv","arguments":{"device_id":"tv-1","power":true,"volume":30,"muted":false,"input":"HDMI2","playback":"playing"},"summary":"簡短摘要"}
（不需要修改的欄位請設為 null 或省略）
若僅查詢電視狀態，可直接回傳：{"finish":"<給使用者的狀態回覆，例如：客廳電視目前開啟中，訊號源 HDMI1，音量 30%>"}
若指令完全無法理解或資訊不足，回傳：{"ask":"<給使用者的具體問題，例如：請問要開啟／關閉電視、調整音量還是切換 HDMI？>"}
提交命令不代表設備已完成，必須等待設備回報確認狀態。不得控制 tv-1 以外的任何設備，不得回傳 Markdown 或 JSON 以外的文字。"""


async def tv_session(repo, event, budget, parent_id, root_id, progress=None):
    """Run TV Agent using the configured LLM provider with deterministic fallback when no model is configured."""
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
    tools = TVTools(repo, root_id, original_text)
    mcp = SmartHomeMCPServer(repo)
    status = "failed"
    message = "電視指令未完成"
    provider_name = "none"

    if progress:
        progress("TV Agent 正在分析電視控制需求")

    def _run_deterministic(provider_label: str, summary_label: str, context: dict[str, Any]) -> tuple[str, str]:
        current = context.get("state") if isinstance(context.get("state"), dict) else None
        parsed = parse_tv_command(original_text, current)
        if parsed.get("query_only"):
            if not current:
                return "needs_details", "目前沒有收到電視狀態，請確認設備與連線。"
            power_label = "開啟（運作中）" if current.get("power") else "關閉（待機中）"
            vol_label = "靜音" if current.get("muted") else f"{current.get('volume', 25)}%"
            return "completed", f"客廳電視目前為{power_label}，訊號源 {current.get('input', 'HDMI1')}，音量 {vol_label}。"
        if not context.get("fresh"):
            return "needs_details", "目前沒有收到新鮮的電視狀態，尚未送出指令；請確認電視與 MQTT／Matter 連線。"
        args = {k: v for k, v in parsed.items() if k != "query_only"}
        args["device_id"] = TV_ID
        result = mcp.call_tool_value(
            "TV Agent",
            "control_tv",
            args,
            tool_instance=tools,
            run_id=run_id,
            provider=provider_label,
            device_id=TV_ID,
            summary=summary_label,
        )
        return "completed", str(result["message"])

    context: dict[str, Any] = {}
    try:
        context = mcp.call_tool_value("TV Agent", "get_tv_context", {}, tool_instance=tools)
        if not budget.providers:
            provider_name = "deterministic-tv-agent"
            status, message = _run_deterministic(provider_name, "無模型環境確定性電視控制", context)
        else:
            messages = [
                {"role": "system", "content": TV_SYSTEM},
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
                        "TV Agent",
                        action["tool"],
                        action["arguments"],
                        tool_instance=tools,
                        run_id=run_id,
                        provider=provider_name,
                        device_id=TV_ID,
                        summary=action["summary"],
                    )
                    messages.extend(
                        [
                            {"role": "assistant", "content": reply},
                            {"role": "user", "content": json.dumps({"tool_result": result}, ensure_ascii=False)},
                        ]
                    )
                    if action["tool"] == "control_tv":
                        status = "completed"
                        message = str(result["message"])
                        break
                except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
                    if not isinstance(error, MCPToolExecutionError):
                        repo.log_tool(run_id, {"protocol": "MCP", "role": "TV Agent", "device_id": TV_ID, "error": str(error)})
                    messages.append({"role": "user", "content": json.dumps({"error": str(error)}, ensure_ascii=False)})
    except (ProviderUnavailable, ProviderConfigurationError) as error:
        try:
            provider_name = "deterministic-tv-fallback"
            status, message = _run_deterministic(provider_name, "模型不可用降級確定性電視控制", context)
        except ValueError:
            message = str(error)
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
        TV_ID,
        "TV Agent",
    )
    repo.record_run(run)
    return encode(run)
