"""严格叶子 Sub 契约与部署命令透传。"""
from types import SimpleNamespace

import pytest

from orchestra import cli
from orchestra.targets import ExecutionTarget


@pytest.fixture
def cfg():
    target = ExecutionTarget(
        "sub-a", "claude_code", "workbuddy", "model-a", "configured", "acct", "acct",
        ("messages",), "agentos-target-sub-a",
    )
    return SimpleNamespace(
        execution_targets={"sub-a": target},
        model_pools={"agentos-subordinate": ("sub-a",)},
        external_sub=None,
    )


def invoke(monkeypatch, cfg, *, model=None, status=False):
    import io

    monkeypatch.setattr(cli, "_load", lambda _: cfg)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("task body"))
    return SimpleNamespace(
        config=None, ledger=None, harness=None, host_channel=None, policy=None,
        dispatch_plan=False, allow_tool=[], status=status, model=model,
        cwd="/tmp/project", timeout=10, gateway_url=None, sub_only=True,
    )


@pytest.mark.parametrize("prompt", ["", " \n\t\u3000", None, "broken\udcff"])
@pytest.mark.parametrize("harness,model", [("pi", None), ("other", None), ("other", "sub-a")])
def test_reject_invalid_task_before_leaf_contract(monkeypatch, cfg, tmp_path, prompt, harness, model):
    from orchestra import resource_admission
    from orchestra.dispatch import Dispatch
    from orchestra.sub_executor import SubTask

    monkeypatch.setattr(resource_admission, "run_admitted", lambda *_: pytest.fail("不应占用执行资源"))
    route = Dispatch(harness, "gateway", sub_only=True)
    receipt, code, _ = route.run(cfg, SubTask(prompt, str(tmp_path)), target_id=model)
    assert code == 2 and receipt["executed"] is False
    assert receipt["error"]["code"] == "invalid_prompt"


def test_leaf_byte_limit_includes_contract(monkeypatch, cfg, tmp_path):
    from orchestra import sub_pool
    from orchestra.dispatch import LEAF_CONTRACT, Dispatch
    from orchestra.sub_executor import SubTask

    calls = []
    monkeypatch.setattr(sub_pool, "run_pool", lambda _cfg, prompt, *_a, **_k: (
        calls.append(prompt) or {"status": "success"}, 0, ""))
    route = Dispatch("other", "gateway", sub_only=True)
    room = 2 * 1024 * 1024 - len(LEAF_CONTRACT.encode())
    exact = "界" * (room // 3) + "x" * (room % 3)
    assert route.run(cfg, SubTask(exact, str(tmp_path)))[1] == 0
    receipt, code, _ = route.run(cfg, SubTask(exact + "x", str(tmp_path)))
    assert code == 2 and receipt["error"]["code"] == "invalid_prompt"
    assert calls == [exact + LEAF_CONTRACT]


def test_sub_bounds_oversized_prompt_and_does_not_execute(monkeypatch, cfg, tmp_path, capsys):
    import io
    import json

    from orchestra import sub_pool

    limit = 2 * 1024 * 1024 + 1

    class BoundedInput(io.StringIO):
        def read(self, size: int | None = -1):
            assert size is not None and 0 <= size <= limit
            return super().read(size)

    args = invoke(monkeypatch, cfg)
    args.cwd = str(tmp_path)
    stream = BoundedInput(" " * (limit + 1) + "x")
    monkeypatch.setattr(cli.sys, "stdin", stream)
    monkeypatch.setattr(sub_pool, "run_pool", lambda *_a, **_k: pytest.fail("不应启动任务池"))
    assert cli.cmd_sub(args) == 2
    assert stream.tell() <= limit
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_prompt"


def test_sub_only_rejects_empty_pool_without_fallback(monkeypatch, cfg, capsys):
    cfg.model_pools["agentos-subordinate"] = ()
    args = invoke(monkeypatch, cfg)
    assert cli.cmd_sub(args) == 2
    assert "canonical 池非空" in capsys.readouterr().err


@pytest.mark.parametrize("model", ["other-pool-target", "unknown"])
def test_sub_only_rejects_model_outside_canonical_pool(monkeypatch, cfg, capsys, model):
    args = invoke(monkeypatch, cfg, model=model)
    assert cli.cmd_sub(args) == 2
    assert "必须属于" in capsys.readouterr().err


@pytest.mark.parametrize("model", [None, "sub-a"])
def test_sub_only_executes_canonical_pool_with_or_without_model(monkeypatch, cfg, capsys, model):
    from orchestra import sub_executor, sub_pool

    calls = []
    monkeypatch.setattr(sub_pool, "run_pool", lambda _cfg, prompt, *_a, **_k: (
        calls.append(("pool", prompt)) or {"status": "success"}, 0, ""))
    monkeypatch.setattr(sub_executor, "run_target", lambda target, _ext, prompt, *_a: (
        calls.append((target.id, prompt)) or {"status": "success"}, 0, ""))
    args = invoke(monkeypatch, cfg, model=model)
    assert cli.cmd_sub(args) == 0
    assert calls[0][0] == ("pool" if model is None else "sub-a")
    assert "不得再派发" in calls[0][1]
    assert "不得扩大范围" in calls[0][1]
    capsys.readouterr()


def test_sub_only_rejects_unknown_target_referenced_by_pool(monkeypatch, cfg, capsys):
    cfg.model_pools["agentos-subordinate"] = ("not-registered",)
    args = invoke(monkeypatch, cfg)
    assert cli.cmd_sub(args) == 2
    assert "未知执行目标" in capsys.readouterr().err


def test_runtime_for_passes_sub_only_to_external_binding(monkeypatch, tmp_path):
    import sys
    from praxismesh.plugins import deployment, external_orchestra

    plugin = {
        "enabled": True,
        "compatible": True,
        "version": "0.1.28",
        "granted_permissions": sorted(deployment.REQUIRED_PERMISSIONS),
        "source": {"deployment": {
            "runtime": {"name": "orchestra", "module": "orchestra.cli", "arguments": ["sub"]},
            "external_orchestra": {"binding": "explicit", "python": sys.executable},
        }},
    }

    class Manager:
        def __init__(self, _home):
            pass

        def get(self, _name):
            return plugin

    monkeypatch.setattr("praxismesh.plugins.manager.PluginManager", Manager)
    captured = []
    monkeypatch.setattr(external_orchestra, "managed_command", lambda _binding, _request:
                        captured.append(True) or ["python", "-m", "orchestra.cli", "sub"])
    from praxismesh.runtime.process import RuntimeRequest

    runtime = deployment.runtime_for("orchestra", tmp_path, sub_only=True, harness="pi",
                                     host_channel="gateway", executor="pi")
    request = RuntimeRequest("run-1", "task", str(tmp_path), timeout=10)
    command = runtime.command(request)
    assert command[-7:] == ["--harness", "pi", "--host-channel", "gateway", "--executor", "pi", "--sub-only"]
    with pytest.raises(ValueError, match="executor"):
        deployment.runtime_for("orchestra", tmp_path, executor="--status")
    assert captured == [True]


def test_runtime_for_passes_sub_only_to_managed_deployment(monkeypatch, tmp_path):
    import sys
    from praxismesh.plugins import deployment

    config = tmp_path / "providers.yaml"
    config.write_text("providers: {}\\n")
    deployed = {
        "runtime": {"name": "orchestra", "module": "orchestra.cli",
                    "arguments": ["sub", "--config", "{config}", "--cwd", "{cwd}",
                                  "--timeout", "{timeout}", "--gateway-url", "{gateway_url}"]},
        "python": sys.executable,
        "config": str(config),
        "service_state": {"url": "http://127.0.0.1:19001"},
    }
    plugin = {"enabled": True, "compatible": True, "version": "0.1.28",
              "granted_permissions": sorted(deployment.REQUIRED_PERMISSIONS),
              "source": {"deployment": deployed}}

    class Manager:
        def __init__(self, _home):
            pass

        def get(self, _name):
            return plugin

    monkeypatch.setattr("praxismesh.plugins.manager.PluginManager", Manager)
    from praxismesh.runtime.process import RuntimeRequest

    runtime = deployment.runtime_for("orchestra", tmp_path, sub_only=True)
    request = RuntimeRequest("run-2", "task", str(tmp_path), timeout=10)
    command = runtime.command(request)
    assert command[-1] == "--sub-only"


def test_runtime_for_rejects_sub_only_for_non_orchestra(monkeypatch, tmp_path):
    from praxismesh.plugins import deployment

    class Manager:
        def __init__(self, _home):
            pass

        def get(self, _name):
            return {"enabled": True, "compatible": True,
                    "granted_permissions": sorted(deployment.REQUIRED_PERMISSIONS),
                    "source": {"deployment": {"runtime": {"name": "other", "module": "x", "arguments": []}}}}

    monkeypatch.setattr("praxismesh.plugins.manager.PluginManager", Manager)
    with pytest.raises(deployment.PluginError, match="仅适用于 Orchestra managed"):
        deployment.runtime_for("other", tmp_path, sub_only=True)
