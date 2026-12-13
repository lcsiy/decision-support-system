"""用临时 Git 索引验证本地检查，不触碰项目仓库的暂存区。"""
import os
import subprocess
from pathlib import Path

import pytest

from scripts import local_review


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(local_review, "ROOT", tmp_path)
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def test_staged_snapshot_excludes_unstaged_fixes_and_local_data(repo, tmp_path_factory):
    (repo / "README.md").write_text("staged\n")
    local_review.git("add", "README.md")
    (repo / "README.md").write_text("unstaged\n")
    (repo / ".env").write_text("placeholder")
    assert local_review.staged_changes() == {Path("README.md")}
    target = tmp_path_factory.mktemp("index")
    local_review.snapshot(target, staged=True)
    assert (target / "README.md").read_text() == "staged\n"
    assert not (target / ".env").exists()


@pytest.mark.parametrize("proof", [
    "openspec/specs/trade-execution/spec.md",
    "openspec/changes/change-fees/specs/trade-execution/spec.md",
    "tests/test_ledger/test_fees.py",
])
def test_business_change_needs_staged_evidence(repo, proof):
    (repo / "config").mkdir()
    (repo / "config/strategies.json").write_text("{}\n")
    local_review.git("add", "config")
    (repo / proof).parent.mkdir(parents=True)
    (repo / proof).write_text("example\n")
    with pytest.raises(SystemExit, match="缺少"):
        local_review.staged_changes()
    local_review.git("add", proof)
    assert Path(proof) in local_review.staged_changes()


def test_hosted_review_isolates_scope_and_requires_send(repo, monkeypatch):
    import sys
    from scripts import review_changes as cli

    monkeypatch.setattr(cli, "ROOT", repo)
    (repo / ".coderabbit.yaml").write_text("language: zh-CN\n")
    (repo / "dss").mkdir()
    code = repo / "dss/order.py"
    code.write_text("before\n")
    local_review.git("add", ".")
    local_review.git("-c", "user.name=test", "-c", "user.email=test@localhost",
                     "commit", "-qm", "baseline")
    code.write_text("after\n")
    (repo / "dss/other.py").write_text("unrelated\n")
    (repo / ".env").write_text("private\n")
    calls = []
    run = subprocess.run

    def intercept(args, **kwargs):
        if args[0] != "coderabbit":
            return run(args, **kwargs)
        calls.append(args)
        dest = kwargs["cwd"]
        assert (dest / "dss/order.py").read_text() == "after\n"
        assert not (dest / "dss/other.py").exists()
        assert not (dest / ".env").exists()
        assert "--use-credits" not in args
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(subprocess, "run", intercept)
    monkeypatch.setattr(sys, "argv", ["review_changes.py", "dss/order.py"])
    assert cli.main() is None and not calls
    monkeypatch.setattr(sys, "argv", ["review_changes.py", "--send", "dss/order.py"])
    assert cli.main() == 1 and len(calls) == 1
    assert not local_review.git("diff", "--cached", "--name-only")


def test_review_excludes_private_files_and_links(repo, monkeypatch):
    from scripts import review_changes as cli

    monkeypatch.setattr(cli, "ROOT", repo)
    for name in (".env", "data/orders.db", "logs/run.py", "tests/../data/order.py", "/tmp/a.py"):
        assert not cli.allowed(Path(name))
    (repo / ".coderabbit.yaml").write_text("language: zh-CN\n")
    (repo / "tests").mkdir()
    (repo / ".env").write_text("private\n")
    (repo / "tests/link.py").symlink_to(repo / ".env")
    local_review.git("add", ".coderabbit.yaml")
    local_review.git("-c", "user.name=test", "-c", "user.email=test@localhost",
                     "commit", "-qm", "baseline")
    (repo / "copy").mkdir()
    with pytest.raises(ValueError, match="拒绝"):
        cli.prepare(repo / "copy", [Path("tests/link.py")])


def test_git_common_dir_does_not_redirect_review(repo, monkeypatch, tmp_path_factory):
    from scripts import review_changes as cli
    monkeypatch.setattr(cli, "ROOT", repo)
    (repo / cli.RULES).write_text("language: zh-CN\n")
    local_review.git("add", ".")
    local_review.git("-c", "user.name=test", "-c", "user.email=test@localhost",
                     "commit", "-qm", "baseline")
    config = repo / ".git/config"
    before = config.read_bytes()
    monkeypatch.setenv("GIT_COMMON_DIR", str(repo / ".git"))
    cli.prepare(tmp_path_factory.mktemp("review"), [cli.RULES])
    assert config.read_bytes() == before
