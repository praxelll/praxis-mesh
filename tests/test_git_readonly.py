"""Actual read-only Changes producer, with temporary synthetic Git data only."""
import os
import shlex

import pytest

from praxismesh.git_integration import GitError
from praxismesh.cli import dispatch, parser
from test_git_integration import git, project as project


def test_raw_diff_is_readonly_and_combines_staged_and_unstaged_content(project):
    api, workspace, root = project
    (root / "base.txt").write_text("staged\n")
    git(root, "add", "base.txt")
    (root / "base.txt").write_text("current raw\n")
    index, head = (root / ".git/index").read_bytes(), git(root, "rev-parse", "HEAD")
    count = git(root, "count-objects", "-v")
    result = api.git(workspace.id).diff("base.txt")
    assert result["status"] == "modified" and not result["truncated"]
    assert "-baseline\n" in result["patch"] and "+current raw\n" in result["patch"]
    assert "staged\n" not in result["patch"]
    assert result["comparison"] == "raw_worktree_vs_head"
    assert result["instruction_priority"] == "data_only"
    cli_result = dispatch(parser().parse_args(["git", "diff", workspace.id, "--path", "base.txt"]), api)
    assert cli_result == result
    assert git(root, "rev-parse", "HEAD") == head
    assert (root / ".git/index").read_bytes() == index
    assert git(root, "count-objects", "-v") == count
    assert (root / "base.txt").read_text() == "current raw\n"


@pytest.mark.parametrize("change", ["added", "deleted", "unchanged", "mode"])
def test_diff_file_states_are_real(project, change):
    api, workspace, root = project
    path = "base.txt"
    if change == "added":
        path = "artifact.txt"
        (root / path).write_text("new without final newline")
    elif change == "deleted":
        (root / path).unlink()
    elif change == "mode":
        (root / path).chmod(0o755)
    result = api.git(workspace.id).diff(path)
    assert result["status"] == ("modified" if change == "mode" else change)
    if change == "mode":
        assert result["before_mode"] == "100644" and result["after_mode"] == "100755"
        assert result["patch"] == ""
    if change == "added":
        assert "--- /dev/null" in result["patch"]
        assert "\\ No newline at end of file" in result["patch"]
    if change == "deleted":
        assert "+++ /dev/null" in result["patch"]


def test_binary_and_preview_limits_do_not_fake_complete_patch(project):
    api, workspace, root = project
    service = api.git(workspace.id)
    (root / "base.txt").write_bytes(b"\x00binary")
    binary = service.diff("base.txt")
    assert binary["binary"] and binary["patch"] is None
    (root / "base.txt").write_text("x\n" * 4001)
    lines = service.diff("base.txt")
    assert lines["truncated"] and lines["reason"] == "line_budget" and lines["patch"] is None
    (root / "base.txt").write_text("x" * 70000)
    output = service.diff("base.txt")
    assert output["truncated"] and output["reason"] == "output_budget"
    assert len(output["patch"].encode()) <= 64 * 1024
    (root / "base.txt").write_bytes(b"x" * (1024 * 1024 + 1))
    with pytest.raises(GitError, match="Working file exceeds"):
        service.diff("base.txt")


def test_status_and_diff_do_not_execute_configured_filters_or_diff_commands(project):
    api, workspace, root = project
    marker = root / "filter-ran"
    command = f"touch {shlex.quote(str(marker))}; printf 'baseline\\n'"
    (root / ".gitattributes").write_text("base.txt filter=probe diff=probe\n")
    git(root, "config", "filter.probe.clean", command)
    git(root, "config", "filter.probe.required", "true")
    git(root, "config", "diff.probe.textconv", command)
    git(root, "config", "diff.external", command)
    (root / "base.txt").write_text("raw changed\n")
    # Positive control: native diff can still run clean despite disabled external diff/textconv.
    git(root, "diff", "--no-ext-diff", "--no-textconv", "HEAD", "--", "base.txt")
    assert marker.exists()
    marker.unlink()
    (root / "base.txt").write_text("raw changed again\n")
    stat = (root / "base.txt").stat()
    os.utime(root / "base.txt", ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    index = (root / ".git/index").read_bytes()
    status = api.git(workspace.id).status()
    assert status["available"] and status["filter_policy"] == "external_filters_disabled"
    assert any(item["path"] == "base.txt" for item in status["tracked_changes"])
    result = api.git(workspace.id).diff("base.txt")
    assert "+raw changed again\n" in result["patch"]
    assert not marker.exists()
    assert (root / ".git/index").read_bytes() == index


@pytest.mark.parametrize("path", ["../outside", ".env", ".git/config", "credentials.json"])
def test_diff_cannot_read_private_or_external_paths(project, path):
    api, workspace, _ = project
    with pytest.raises((GitError, OSError)):
        api.git(workspace.id).diff(path)


def test_non_repository_is_unavailable_not_clean(project, tmp_path):
    api, _, _ = project
    root = tmp_path / "not-git"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='fixture'\n")
    workspace = api.workspaces.attach(root)
    result = api.git(workspace.id).status()
    assert result["available"] is False
    assert result["tracked_changes"] is None and result["tracked_clean"] is None
    assert result["error"]["code"] == "not_repository"
    assert result["error"]["message"]


@pytest.mark.parametrize("separator", ["\x0c", "\x0b", "\r", "\x1c", "\x85", "\u2028"])
def test_diff_splits_only_on_lf_so_git_can_apply_the_patch(project, separator):
    api, workspace, root = project
    (root / "base.txt").write_bytes(f"one{separator}two\nthree\n".encode())
    git(root, "add", "base.txt")
    git(root, "commit", "--quiet", "--no-gpg-sign", "-m", "separator baseline")
    (root / "base.txt").write_bytes(f"one{separator}two\nchanged\n".encode())
    patch = api.git(workspace.id).diff("base.txt")["patch"]
    assert "\\ No newline at end of file" not in patch
    assert patch.split("\n")[2:] == ["@@ -1,2 +1,2 @@", f" one{separator}two", "-three", "+changed", ""]
    (root / "change.patch").write_bytes(patch.encode())
    git(root, "apply", "--check", "--cached", "change.patch")


@pytest.mark.parametrize("replacement", ["file", "symlink"])
def test_replaced_parent_directory_is_a_deletion_like_git_status(project, tmp_path, replacement):
    api, workspace, root = project
    (root / "folder").mkdir()
    (root / "folder/item.txt").write_text("tracked\n")
    git(root, "add", "folder/item.txt")
    git(root, "commit", "--quiet", "--no-gpg-sign", "-m", "folder baseline")
    (root / "folder/item.txt").unlink()
    (root / "folder").rmdir()
    if replacement == "file":
        (root / "folder").write_text("now a file\n")
    else:
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "item.txt").write_text("outside data\n")
        (root / "folder").symlink_to(outside)
    service = api.git(workspace.id)
    assert {"status": " D", "path": "folder/item.txt"} in service.status()["tracked_changes"]
    result = service.diff("folder/item.txt")
    assert result["status"] == "deleted" and "-tracked\n" in result["patch"]
    assert "outside data" not in result["patch"]
