"""Sub 派发 CLI 只验证参数与 Platform 转发，不启动 Runtime。"""
import json

import pytest

from praxismesh.cli import parser
from praxismesh.organization_cli import dispatch


class StubPlatform:
    organization = object()

    def __init__(self):
        self.calls = []

    def dispatch_sub(self, *args, **kwargs):
        self.calls.append(("dispatch_sub", args, kwargs))
        return {"status": "accepted", "key": kwargs["key"]}

    def dispatch_subs(self, *args):
        self.calls.append(("dispatch_subs", args))
        return {"results": [], "all_succeeded": True}

    def subtasks(self, *args):
        self.calls.append(("subtasks", args))
        return [{"key": "leaf-1", "status": "running"}]

    def accept_sub(self, *args):
        self.calls.append(("accept_sub", args))
        return {"status": "accepted", "key": args[2]}


def test_sub_commands_parse_and_forward_to_platform(tmp_path):
    root = parser()
    dispatch_args = root.parse_args([
        "org", "execution", "dispatch", "execution-1", "7",
        "--key", "leaf-1", "--goal", "调查入口", "--accept", "报告可复现",
        "--accept", "验证通过", "--context", "仅读上下文", "--constraint", "不改实现",
        "--sub", "sub-target", "--replaces", "leaf-old", "--file", "src/a.py",
        "--file", "docs", "--heavy", "--execute",
    ])
    assert dispatch_args.execute is True
    assert dispatch_args.accept == ["报告可复现", "验证通过"]
    assert dispatch_args.constraint == ["不改实现"]

    platform = StubPlatform()
    assert dispatch(dispatch_args, platform)["key"] == "leaf-1"
    name, args, kwargs = platform.calls[-1]
    assert name == "dispatch_sub"
    assert args == ("execution-1", 7)
    assert kwargs == {
        "key": "leaf-1", "goal": "调查入口", "acceptance": ["报告可复现", "验证通过"],
        "context": "仅读上下文", "constraints": ["不改实现"], "sub": "sub-target",
        "replaces": "leaf-old", "files": ["src/a.py", "docs"], "heavy": True,
    }

    subtasks_args = root.parse_args(["org", "execution", "subtasks", "execution-1", "7"])
    assert dispatch(subtasks_args, platform) == [{"key": "leaf-1", "status": "running"}]
    assert platform.calls[-1] == ("subtasks", ("execution-1", 7))

    evidence = tmp_path / "evidence.json"
    evidence.write_text(json.dumps({"报告可复现": "fixture-output.txt"}), encoding="utf-8")
    accept_args = root.parse_args([
        "org", "execution", "accept-sub", "execution-1", "7",
        "--key", "leaf-1", "--evidence", str(evidence),
    ])
    assert dispatch(accept_args, platform)["status"] == "accepted"
    assert platform.calls[-1] == (
        "accept_sub", ("execution-1", 7, "leaf-1", {"报告可复现": "fixture-output.txt"})
    )


def test_dispatch_requires_explicit_execute_without_calling_platform():
    root = parser()
    args = root.parse_args([
        "org", "execution", "dispatch", "execution-1", "7",
        "--key", "leaf-1", "--goal", "调查入口", "--accept", "报告可复现",
    ])
    platform = StubPlatform()
    with pytest.raises(PermissionError, match="--execute"):
        dispatch(args, platform)
    assert platform.calls == []


def test_dispatch_batch_reads_jobs_file_and_requires_execute(tmp_path):
    jobs = [{"key": "a", "goal": "读 A", "acceptance": ["报告"]},
            {"key": "b", "goal": "改 B", "acceptance": ["测试"], "files": ["b.py"]}]
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
    root = parser()
    platform = StubPlatform()
    refused = root.parse_args(["org", "execution", "dispatch-batch", "execution-1", "7", "--jobs", str(path)])
    with pytest.raises(PermissionError, match="--execute"):
        dispatch(refused, platform)
    assert platform.calls == []
    args = root.parse_args(["org", "execution", "dispatch-batch", "execution-1", "7",
                            "--jobs", str(path), "--execute"])
    assert dispatch(args, platform)["all_succeeded"] is True
    assert platform.calls == [("dispatch_subs", ("execution-1", 7, jobs))]
