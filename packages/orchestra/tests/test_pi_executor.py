"""Pi 宿主派发 Pi 无头 Sub：选择规则、收据解析与真实 Pi 往返（假网关，不用账号或模型）。"""
import json
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestra import native_plugin
from orchestra.dispatch import Dispatch, POOL
from orchestra.execution_policy import ExecutionPolicy
from orchestra.pi_executor import WORKER_PROMPT, PiExecutor, parse_pi_events
from orchestra.sub_executor import SubTask, run_target
from orchestra.targets import ExecutionTarget

HTTP = ExecutionTarget("luna", "claude_code", "cpa", "gpt-x", "auto", "cpa", "cpa",
                       ("messages",), "agentos-target-luna")
NATIVE = ExecutionTarget("pro", "claude_code", "claude-official", "opus", "configured", "claude-code", None,
                         ("native_task",), None)
AGY = ExecutionTarget("agy", "agy", "seatmux", "gemini", "auto", "antigravity", None, (), None)


def events(*items):
    return "\n".join(json.dumps(e, ensure_ascii=False) for e in items).encode()


def assistant(text="ok", stop="stop", provider="orchestra", **extra):
    return {"role": "assistant", "content": [{"type": "text", "text": text}], "provider": provider,
            "model": "agentos-target-luna", "stopReason": stop, "usage": {"input": 3, "output": 2}, **extra}


def parse(stdout, code=0, descendants=False):
    return parse_pi_events(stdout, "", code, descendants, "gateway", time.monotonic())


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_jsonl_unicode_reply(separator):
    text = f"before{separator}after\nnext"
    raw = events({"type": "agent_end", "messages": [assistant(text)]})
    assert separator.encode() in raw
    receipt, code, _ = parse(raw)
    assert code == 0 and receipt["response"] == text


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_jsonl_unicode_tool_error(separator):
    raw = events({"type": "tool_execution_end", "isError": True, "result": {"details": separator}},
                 {"type": "agent_end", "messages": [assistant()]})
    assert separator.encode() in raw
    receipt, code, _ = parse(raw)
    assert code == 0 and receipt["response"] == "ok"
    assert receipt["tool_errors"] == 1


def test_new_agent_start_invalidates_previous_end():
    raw = events({"type": "agent_start"}, {"type": "tool_execution_end", "isError": True},
                 {"type": "agent_end", "messages": [assistant("old")]}, {"type": "agent_start"})
    receipt, code, _ = parse(raw)
    assert code != 0 and receipt["error"]["code"] == "invalid_result"
    assert "response" not in receipt

    receipt, code, _ = parse(raw + b"\r\n" + events({"type": "agent_end", "messages": [assistant("new")]}) + b"\r\n")
    assert code == 0 and receipt["response"] == "new"
    assert receipt["tool_errors"] == 1


def test_partial_turn_usage_does_not_report_a_false_total():
    first = assistant(stop="toolUse", usage={"input": 123, "output": 2, "cacheRead": 9, "totalTokens": 134})
    last = assistant(usage={"output": 4, "cacheWrite": 12})
    receipt, code, _ = parse(events({"type": "agent_end", "messages": [first, last]}))
    assert code == 0 and receipt["turns"] == 2
    assert receipt["usage"] == {"output": 6}


def test_first_turn_usage_uses_first_assistant_after_user_prefix_and_ignores_last_missing_fields():
    first = assistant(usage={"input": 11, "output": 12, "cacheRead": 13, "cacheWrite": 14,
                             "extra": 99})
    last = assistant(usage={"input": 21, "output": 22, "cacheRead": 23})
    receipt, code, _ = parse(events({"type": "agent_end", "messages": [{"role": "user"}, first, last]}))
    assert code == 0 and receipt["status"] == "success"
    assert receipt["turns"] == 2
    assert receipt["first_turn_usage"] == {"input": 11, "output": 12, "cacheRead": 13, "cacheWrite": 14}
    assert receipt["usage"] == {"input": 32, "output": 34, "cacheRead": 36, "extra": 99}


@pytest.mark.parametrize("first_usage", [
    {},
    {"output": 2, "cacheRead": 3, "cacheWrite": 4},
    {"input": -1, "output": 2, "cacheRead": 3, "cacheWrite": 4},
    {"input": True, "output": 2, "cacheRead": 3, "cacheWrite": 4},
    {"input": 1.0, "output": 2, "cacheRead": 3, "cacheWrite": 4},
])
def test_first_turn_usage_invalid_first_assistant_does_not_fall_back_to_last(first_usage):
    first = assistant(usage=first_usage)
    last = assistant(usage={"input": 21, "output": 22, "cacheRead": 23, "cacheWrite": 24})
    receipt, code, _ = parse(events({"type": "agent_end", "messages": [{"role": "user"}, first, last]}))
    assert code == 0 and receipt["status"] == "success"
    assert receipt["turns"] == 2 and receipt["first_turn_usage"] is None


def test_first_turn_usage_accepts_zero_extra_fields_and_single_turn():
    first = assistant(usage={"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0,
                             "totalTokens": 0})
    receipt, code, _ = parse(events({"type": "agent_end", "messages": [first]}))
    assert code == 0 and receipt["status"] == "success"
    assert receipt["turns"] == 1 and receipt["first_turn_usage"] == {
        "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
    assert receipt["usage"] == {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0}


def test_success_requires_stop_provider_text_and_sums_usage():
    first = {**assistant(stop="toolUse"), "content": [{"type": "toolCall", "name": "read"}]}
    out = events({"type": "session", "id": "s1"},
                 {"type": "tool_execution_end", "isError": True},
                 {"type": "agent_end", "messages": [{"role": "user"}, first, assistant("done")]})
    receipt, code, _ = parse(out)
    assert code == 0 and receipt["status"] == "success" and receipt["response"] == "done"
    assert receipt["usage"] == {"input": 6, "output": 4} and receipt["tool_errors"] == 1
    assert receipt["session_id"] == "s1" and receipt["served_model"] is None and "protocol" not in receipt


@pytest.mark.parametrize("stdout,code,descendants,error", [
    (events({"type": "agent_end", "messages": [assistant(stop="error", errorMessage="429")]}), 1, False, "native_agent_failed"),
    (events({"type": "agent_end", "messages": [assistant(stop="aborted")]}), 1, False, "cancelled"),
    (events({"type": "agent_end", "messages": [assistant(stop="toolUse")]}), 0, False, "native_agent_failed"),
    (events({"type": "agent_end", "messages": [assistant(text="")]}), 0, False, "native_agent_failed"),
    (events({"type": "agent_end", "messages": [assistant(provider="google")]}), 0, False, "provider_mismatch"),
    (events({"type": "agent_end", "messages": [assistant()]}), 0, True, "process_group_remained"),
    (events({"type": "session", "id": "s"}) + b'\n{"type":"agent_e', 0, False, "invalid_result"),
    (b"\xff", 0, False, "invalid_result"),
])
def test_exit_zero_or_partial_stream_is_not_success(stdout, code, descendants, error):
    receipt, exit_code, _ = parse(stdout, code, descendants)
    assert exit_code == 1 and receipt["status"] == "error" and receipt["error"]["code"] == error


@pytest.mark.parametrize("messages", [
    1, [assistant(), None], [assistant(), {"role": "user"}],
    [assistant(usage=[1])], [assistant(usage={"input": float("nan")})],
    [assistant(usage={"input": 1e308}), assistant(usage={"input": 1e308})],
    [assistant(content=123)], [assistant(content=[{"type": "text", "text": None}])], [assistant("x\ud800")],
    [assistant(content=[{"type": "text", "text": "partial"}, {"type": "text", "text": 7}])],
])
def test_malformed_terminal_message_is_a_serializable_failure(messages):
    raw = json.dumps({"type": "agent_end", "messages": messages}).encode()
    receipt, code, _ = parse(raw)
    assert code == 1 and receipt["error"]["code"] == "invalid_result"
    assert "response" not in receipt
    json.dumps(receipt, ensure_ascii=False, allow_nan=False).encode()


@pytest.mark.parametrize("extra", [
    [{"type": "tool_execution_start", "toolCallId": "pending"}],
    [{"type": "tool_execution_start", "toolCallId": "a"},
     {"type": "tool_execution_end", "toolCallId": "b", "isError": False}],
    [{"type": "tool_execution_end"}],
    [{"type": "tool_execution_end", "isError": 1}],
    [{"type": "tool_execution_end", "isError": "false"}],
])
def test_incomplete_tool_evidence_is_not_success(extra):
    raw = events({"type": "tool_execution_end", "isError": True}, *extra,
                 {"type": "agent_end", "messages": [assistant()]})
    receipt, code, _ = parse(raw)
    assert code == 1 and receipt["error"]["code"] == "invalid_result"
    assert receipt["tool_errors"] == 1 and "response" not in receipt


def test_tool_result_must_have_matching_evidence_without_double_counting():
    result = {"role": "toolResult", "toolCallId": "t", "isError": True}
    end = {"type": "agent_end", "messages": [assistant(stop="toolUse"), result, assistant()]}
    tool = {"type": "tool_execution_end", "toolCallId": "t", "isError": True}
    for raw in (events(end), events({**tool, "isError": False}, end),
                events({**tool, "toolCallId": "other"}, end)):
        receipt, code, _ = parse(raw)
        assert code == 1 and receipt["error"]["code"] == "invalid_result"
    receipt, code, _ = parse(events(tool, end))
    assert code == 0 and receipt["tool_errors"] == 1


def test_truncated_event_after_success_cannot_be_ignored_as_console_noise():
    raw = events({"type": "agent_end", "messages": [assistant("old")]}) + b"\n"
    assert parse(raw + b"ordinary log")[1] == 0
    for partial in (b'{"type":"agent_sta', b' {"type":"tool_execution_end","isError":tru'):
        receipt, code, _ = parse(raw + partial)
        assert code == 1 and receipt["error"]["code"] == "invalid_result"
        assert "response" not in receipt


def test_praxismesh_classifies_pi_receipts():
    receipts = pytest.importorskip("praxismesh.runtime.receipts")
    ok, _, _ = parse(events({"type": "agent_end", "messages": [assistant()]}))
    bad, _, _ = parse(events({"type": "agent_end", "messages": [assistant(stop="error")]}), 1)
    assert receipts.classify_receipt(ok, 0)["status"] == "succeeded"
    assert receipts.classify_receipt(bad, 1)["status"] == "failed"


def pool_config():
    return SimpleNamespace(execution_targets={t.id: t for t in (NATIVE, AGY, HTTP)},
                           model_pools={POOL: ("pro", "agy", "luna")},
                           settings={"native_claude_bridge": True}, external_sub=SimpleNamespace(home="/nonexistent/seatmux"))


def test_host_decides_worker_without_silent_client_switch():
    pi = Dispatch("pi", "gateway")
    assert [pi.worker(t) for t in (HTTP, NATIVE, AGY)] == ["pi", None, None]
    assert Dispatch("claude-code", "gateway").worker(HTTP) == "claude-code"
    assert Dispatch("pi", "gateway", "target").worker(AGY) == "agy"
    assert Dispatch("claude-code", executor="pi").worker(HTTP) == "pi"
    cfg = pool_config()
    plan = pi.plan(cfg)
    assert plan["route"] == dict(executor="pi", model=POOL, selection="gateway", native_bridge=True)
    assert [r["worker"] for r in plan["targets"]] == ["pi"] * 3
    for tid in ("pro", "agy"):
        assert pi.plan(cfg, tid)["targets"][0]["reason"] == "incompatible_executor"
    cfg.settings["native_claude_bridge"] = False
    assert pi.plan(cfg)["targets"][0]["reason"] == "gateway_backend_unavailable"
    with pytest.raises(ValueError):
        Dispatch("pi", executor="codex-cli")


def test_pi_worker_never_launches_claude(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/pi" if name == "pi" else None)
    def fake_run(prompt, cwd, timeout, argv, env, channel, *, result_parser):
        seen.update(argv=argv, env=env)
        return {"status": "success", "requested_alias": HTTP.alias}, 0, ""

    monkeypatch.setattr(native_plugin, "module", lambda _: SimpleNamespace(run_cli=fake_run))
    receipt, code, _ = run_target(HTTP, None, "task", str(tmp_path), 30, "http://127.0.0.1:9", "pi")
    assert code == 0 and receipt["agent"] == "pi" and receipt["target_agent"] == "claude_code"
    assert seen["argv"][0] == "/bin/pi" and seen["argv"][seen["argv"].index("--model") + 1] == HTTP.alias
    assert seen["env"]["ORCHESTRA_PI_SUB"] == "1" and seen["env"]["ORCHESTRA_URL"] == "http://127.0.0.1:9"
    result, code, _ = PiExecutor("http://127.0.0.1:9").run_model(SubTask("task", str(tmp_path)), POOL)
    assert code == 1 and result["error"]["code"] == "model_mismatch"
    receipt, code, _ = run_target(NATIVE, None, "task", str(tmp_path), 30, None, "pi")
    assert code == 2 and receipt["error"]["code"] == "incompatible_executor"


def test_pi_pool_cannot_bypass_policy(tmp_path):
    dispatch = Dispatch("pi", policy=ExecutionPolicy(allowed_channels=frozenset({"gateway"})))
    cfg = pool_config()
    with pytest.raises(ValueError, match="claude-official"):
        dispatch.plan(cfg)
    assert dispatch.plan(cfg, "luna")["targets"][0]["recommended"] == "headless_cli"
    result, code, _ = dispatch.run(cfg, SubTask("task", str(tmp_path)))
    assert code == 2 and not result["executed"] and result["error"]["code"] == "policy_denied"


def test_pi_sub_cannot_dispatch_again(monkeypatch, tmp_path):
    monkeypatch.setenv("ORCHESTRA_PI_SUB", "1")
    cfg = SimpleNamespace(execution_targets={"luna": HTTP}, model_pools={"agentos-subordinate": ("luna",)})
    receipt, code, _ = Dispatch("pi", "gateway").run(cfg, SubTask("t", str(tmp_path), 30))
    assert code == 2 and receipt["error"]["code"] == "nested_sub" and receipt["executed"] is False


@pytest.mark.skipif(not shutil.which("pi"), reason="需要安装 Pi coding agent")
@pytest.mark.parametrize("target", ["luna", None])
@pytest.mark.parametrize("no_context", [False, True])
def test_real_pi_sub_round_trip(tmp_path, monkeypatch, target, no_context):
    pytest.importorskip("cliweave.process")
    requests = []
    # Pi 直接输出 JSON.stringify 的结果，正文内的 Unicode 分隔符不会转义。
    reply = "第一行\u2028第二行\u2029第三行\u0085完成" if target is None else "sub done"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def send(kind, **kw):
                self.wfile.write(f"event: {kind}\ndata: {json.dumps(dict(type=kind, **kw))}\n\n".encode())

            send("message_start", message=dict(id="m", type="message", role="assistant", content=[],
                 model=body["model"], usage={"input_tokens": 5, "output_tokens": 0}))
            send("content_block_start", index=0, content_block={"type": "text", "text": ""})
            send("content_block_delta", index=0, delta={"type": "text_delta", "text": reply})
            send("content_block_stop", index=0)
            send("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": 2})
            send("message_stop")

    agent = tmp_path / ".pi/agent"
    (agent / "extensions").mkdir(parents=True)
    shutil.copy(Path(__file__).parents[1] / "examples/pi/orchestra.ts", agent / "extensions")
    (agent / "AGENTS.md").write_text("Pi is Super.")
    project = tmp_path / "project"
    project.mkdir()
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setenv("HOME", str(tmp_path))
            monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent))
            url = f"http://127.0.0.1:{server.server_port}"
            monkeypatch.setenv("ORCHESTRA_HOST", "pi")
            monkeypatch.setenv("ORCHESTRA_HOST_CHANNEL", "gateway")
            if no_context:
                monkeypatch.setenv("ORCHESTRA_PI_NO_CONTEXT_FILES", "1")
            else:
                monkeypatch.delenv("ORCHESTRA_PI_NO_CONTEXT_FILES", raising=False)
            receipt, code, diagnostic = Dispatch.from_env(sub_only=True).run(
                pool_config(), SubTask("say done", str(project), 60), target_id=target, gateway_url=url)
        finally:
            server.shutdown()
            thread.join()
    assert code == 0 and receipt["status"] == "success", (receipt, diagnostic)
    assert receipt["response"] == reply and receipt["agent"] == "pi" and receipt["native_cli"] == "pi"
    assert receipt["usage"]["output"] == 2 and receipt["descendants_at_exit"] is False
    assert len(requests) == 1 and requests[0]["model"] == (HTTP.alias if target else POOL)
    assert receipt["host"] == receipt["worker"] == "pi" and receipt["target_id"] == target
    assert receipt["served_model"] is None and receipt["selected_account"] is None
    assert "不得扩大范围" in str(requests[0]["messages"])
    assert WORKER_PROMPT in str(requests[0]["system"])
    assert ("Pi is Super." in str(requests[0]["system"])) is not no_context
    assert not any(t["name"] == "orchestra_sub" for t in requests[0].get("tools", []))
