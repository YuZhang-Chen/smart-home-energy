import json

import pytest
from fastapi.testclient import TestClient

from smart_home_energy.http_api.app import create_app
from smart_home_energy.http_api.agui import event_stream, expand_for_storage, queue_run
from smart_home_energy.core.config import HemsSettings
from smart_home_energy.storage.repository import AgentRun, Repository


def input_body(run_id="run-1", message_id="message-1", text="開冷氣"):
    return {"threadId": "home", "runId": run_id,
            "messages": [{"id": message_id, "role": "user", "content": text}],
            "tools": [], "context": []}


def test_assistant_run_is_durable_and_idempotent(tmp_path):
    repo = Repository(tmp_path / "assistant.db")
    run_id, created = queue_run(repo, input_body())
    assert created and run_id == "run-1"
    assert queue_run(repo, input_body()) == ("run-1", False)
    assert queue_run(repo, input_body(text="  開冷氣  ")) == ("run-1", False)
    assert repo.assistant_messages() == [{
        "id": "message-1", "role": "user", "content": "開冷氣",
        "created": repo.assistant_messages()[0]["created"],
    }]
    with pytest.raises(ValueError, match="內容不一致"):
        queue_run(repo, input_body(text="改成關冷氣"))
    with repo.transaction() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        assert db.execute("SELECT kind FROM requests WHERE id='assistant:run-1'").fetchone()[0] == "create_household"


def test_agui_sse_replays_persisted_events_and_plan_tool(tmp_path):
    repo = Repository(tmp_path / "events.db")
    queue_run(repo, input_body())
    repo.update_assistant_run("run-1", "completed", "已完成規劃")
    repo.append_assistant_event("run-1", {"kind": "finished"})
    repo.append_assistant_event("run-1", {"kind": "task_card", "tool_call_id": "plan:task:1", "task_id": "task", "version": 1, "device_id": "ac-1"})
    repo.append_assistant_event("run-1", {"kind": "content", "text": "已完成規劃"})
    repo.append_assistant_event("run-1", {"kind": "message_end"})
    repo.append_assistant_event("run-1", {"kind": "done"})
    output = "".join(event_stream(repo, "run-1"))
    events = [json.loads(line[6:]) for line in output.splitlines() if line.startswith("data: ")]
    assert events[0]["type"] == "RUN_STARTED"
    assert events[0]["protocolVersion"] == "1.0"
    assert [event["type"] for event in events].count("TOOL_CALL_START") == 1
    assert events[-1]["type"] == "RUN_FINISHED"
    assert "id: " in output


def test_light_card_is_replayed_and_restored(tmp_path):
    repo = Repository(tmp_path / "light-card.db")
    queue_run(repo, input_body(text="開燈"))
    repo.submit("light-request", "set_bulb", {"device_id": "bulb-1", "power": True})
    repo.add_assistant_reply("run-1", "等待設備回報")
    repo.append_assistant_event("run-1", {"kind": "finished"})
    repo.append_assistant_frames("run-1", expand_for_storage({"kind": "light_card", "tool_call_id": "light:1", "request_id": "light-request"}))
    repo.append_assistant_event("run-1", {"kind": "message_end"})
    repo.append_assistant_event("run-1", {"kind": "done"})
    repo.update_assistant_run("run-1", "completed")
    output = "".join(event_stream(repo, "run-1"))
    assert "render_light_card" in output and "light-request" in output
    client = TestClient(create_app(repo=repo, hems=HemsSettings.from_env(), static_directory=tmp_path / "missing"))
    messages = client.get("/api/assistant").json()["messages"]
    assistant = next(message for message in messages if message["role"] == "assistant")
    assert assistant["toolCalls"][0]["function"]["name"] == "render_light_card"
    assert json.loads(assistant["toolCalls"][0]["function"]["arguments"]) == {"request_id": "light-request"}


def test_tv_and_curtain_cards_are_replayed_and_restored(tmp_path):
    repo = Repository(tmp_path / "tv-curtain-cards.db")
    queue_run(repo, input_body(text="開電視並開窗簾"))
    tail = [
        {"kind": "finished"},
        *expand_for_storage({
            "kind": "tv_card",
            "tool_call_id": "tv:run-1",
            "device_id": "tv-1",
            "request_id": "req-tv-1",
            "summary": "已排入電視控制",
        }),
        *expand_for_storage({
            "kind": "curtain_card",
            "tool_call_id": "curtain:run-1",
            "device_id": "curtain-1",
            "request_id": "req-curtain-1",
            "summary": "已排入窗簾控制",
        }),
        {"kind": "content", "text": "已排入電視與窗簾控制"},
        {"kind": "message_end"},
        {"kind": "done"},
    ]
    repo.complete_assistant_run("run-1", None, "completed", "已排入電視與窗簾控制", tail)

    output = "".join(event_stream(repo, "run-1"))
    assert "render_tv_card" in output and "render_curtain_card" in output

    client = TestClient(create_app(repo=repo, hems=HemsSettings.from_env(), static_directory=tmp_path / "missing"))
    messages = client.get("/api/assistant").json()["messages"]
    assistant = next(message for message in messages if message["role"] == "assistant")
    names = [tc["function"]["name"] for tc in assistant["toolCalls"]]
    assert names == ["render_tv_card", "render_curtain_card"]
    tv_args = json.loads(assistant["toolCalls"][0]["function"]["arguments"])
    curtain_args = json.loads(assistant["toolCalls"][1]["function"]["arguments"])
    assert tv_args == {"device_id": "tv-1", "summary": "已排入電視控制", "request_id": "req-tv-1"}
    assert curtain_args == {"device_id": "curtain-1", "summary": "已排入窗簾控制", "request_id": "req-curtain-1"}
    tool_msgs = [m for m in messages if m["role"] == "tool"]
    assert [m["toolCallId"] for m in tool_msgs] == ["tv:run-1", "curtain:run-1"]


def test_chat01_per_frame_sse_cursor_resumes_mid_card_without_loss(tmp_path):
    """CHAT-01: Every AG-UI frame in a card has a distinct monotonic SSE cursor for lossless resume."""
    repo = Repository(tmp_path / "chat01.db")
    queue_run(repo, input_body(text="安排冷氣"))
    tail = [
        {"kind": "finished"},
        *expand_for_storage({
            "kind": "task_card",
            "tool_call_id": "plan:t1:1",
            "task_id": "t1",
            "version": 1,
            "device_id": "ac-1",
        }),
        {"kind": "content", "text": "冷氣計畫已建立"},
        {"kind": "message_end"},
        {"kind": "done"},
    ]
    repo.complete_assistant_run("run-1", None, "completed", "冷氣計畫已建立", tail)

    def parse_sse(raw: str) -> list[tuple[int, dict]]:
        pairs = []
        for block in raw.strip().split("\n\n"):
            lines = block.splitlines()
            id_line = next((l for l in lines if l.startswith("id: ")), None)
            data_line = next((l for l in lines if l.startswith("data: ")), None)
            if id_line and data_line:
                pairs.append((int(id_line[4:]), json.loads(data_line[6:])))
        return pairs

    full = parse_sse("".join(event_stream(repo, "run-1", after=0)))
    ids = [seq for seq, _ in full]
    # Strictly increasing unique cursor per frame (no shared cursor across the 4 card tool frames)
    assert ids == sorted(set(ids))
    types_full = [evt["type"] for _, evt in full]
    assert ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"] == [
        t for t in types_full if t.startswith("TOOL_CALL_")
    ]

    # Simulate disconnect right after EVERY single frame and verify exact lossless resumption
    for split_index in range(len(full)):
        last_seen_cursor = full[split_index][0]
        resumed = parse_sse("".join(event_stream(repo, "run-1", after=last_seen_cursor)))
        combined = full[: split_index + 1] + resumed
        assert combined == full


def test_chat02_atomic_completion_and_startup_recovery_prevents_busy_lock(tmp_path):
    """CHAT-02: Stranded running assistant_runs recover cleanly on restart so new runs are never stuck 409."""
    repo = Repository(tmp_path / "chat02.db")
    queue_run(repo, input_body(run_id="run-crash", message_id="msg-crash", text="開燈"))
    # Simulate controller converting request to event and worker crashing after event finished
    # but before assistant_runs was marked terminal.
    repo.finish_request("assistant:run-crash", "done", "ok")
    repo.event("household:run-crash", None, {"root_id": "run-crash", "text": "開燈"})
    ev = repo.claim_event()
    repo.update_assistant_run("run-crash", "running")
    repo.record_run(AgentRun("agent-1", ev.event_id, "completed", "fake", 1, 0.2, "照明設定已排入控制佇列"))
    repo.finish_event(ev.event_id)

    # Before recovery, a new run would be rejected as busy
    with pytest.raises(RuntimeError, match="正在處理上一筆需求"):
        queue_run(repo, input_body(run_id="run-next", message_id="msg-next", text="開電視"))

    # Startup recovery reconciles stranded assistant_runs using recorded agent_run result
    repo.recover_events()
    recovered = repo.assistant_run("run-crash")
    assert recovered["status"] == "completed"
    assert recovered["response"] == "照明設定已排入控制佇列"
    assert any(m["role"] == "assistant" and m["content"] == "照明設定已排入控制佇列" for m in repo.assistant_messages())

    # New conversation run is now accepted without 409 busy lock
    next_id, created = queue_run(repo, input_body(run_id="run-next", message_id="msg-next", text="開電視"))
    assert created and next_id == "run-next"


def test_v4_migration_recovers_streamlit_transcript_once(tmp_path):
    path = tmp_path / "legacy.db"
    repo = Repository(path)
    created = "2026-10-01T00:00:00+00:00"
    with repo.transaction() as db:
        db.execute("PRAGMA user_version=3")
        db.execute("INSERT INTO requests(id,kind,payload,status,result,created) VALUES (?,?,?,?,?,?)",
                   ("legacy-request", "create_household", json.dumps({"root_id": "legacy-root", "text": "安排洗衣"}), "done", "", created))
        db.execute("INSERT INTO events(id,key,task_id,payload,status) VALUES (?,?,?,?,?)",
                   ("event-1", "household:legacy-root", None, json.dumps({"root_id": "legacy-root", "text": "安排洗衣"}), "done"))
        db.execute("INSERT INTO agent_runs(id,data) VALUES (?,?)",
                   ("agent-1", json.dumps({"event_id": "event-1", "status": "completed", "message": "洗衣計畫已建立"})))
    migrated = Repository(path)
    assert [(m["role"], m["content"]) for m in migrated.assistant_messages()] == [
        ("user", "安排洗衣"), ("assistant", "洗衣計畫已建立")]
    assert Repository(path).assistant_messages() == migrated.assistant_messages()


def test_read_models_are_exposed_by_fastapi(tmp_path):
    repo = Repository(tmp_path / "api.db")
    app = create_app(repo=repo, hems=HemsSettings.from_env(), static_directory=tmp_path / "missing")
    client = TestClient(app)
    assert client.get("/api/assistant").json()["thread_id"] == "home"
    assert len(client.get("/api/energy").json()["samples"]) == 0
    settings = client.get("/api/settings").json()
    assert settings["tariff"]["plan"] == "simulated"
    assert client.get("/api/diagnostics").json()["services"]["api"] == "online"
