"""将明确选定的 HEAD 到工作区差异放入独立仓库，调用 CodeRabbit CLI。"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
RULES = Path(".coderabbit.yaml")


def allowed(path):
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return False
    if path in (RULES, Path("pyproject.toml"), Path(".githooks/pre-commit")):
        return True
    if any(part.startswith(".") for part in path.parts):
        return False
    return (path.parts[0] in {"dss", "scripts", "tests"} and path.suffix == ".py"
            or path.match("config/strategies*.json") and len(path.parts) == 2)


def isolated_environment():
    # Git 钩子和其他工具可能导出索引、引用、对象目录等定位变量。
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def prepare(dest, selected):
    def git(*args, cwd=ROOT):
        return subprocess.check_output(["git", *args], cwd=cwd, env=isolated_environment())

    if not (ROOT / RULES).is_file():
        raise ValueError("缺少 .coderabbit.yaml 审查规则")
    files = set(selected) | {RULES}
    if not all(map(allowed, files)):
        raise ValueError("仅支持项目相对路径下的 Python 源码、策略清单、构建与审查配置")
    known = git("ls-files", "-co", "--exclude-standard", "-z", "--", *sorted(files))
    tracked = git("ls-tree", "-r", "--name-only", "-z", "HEAD", "--", *sorted(files))
    baseline = {Path(os.fsdecode(p)) for p in tracked.split(b"\0") if p}
    known = {Path(os.fsdecode(p)) for p in known.split(b"\0") if p}
    git("init", "-q", "-b", "main", cwd=dest)
    git("config", "--local", "core.hooksPath", os.devnull, cwd=dest)
    for path in files:
        source = ROOT / path
        if source.resolve() != source or (path not in known and
                                          (path not in baseline or source.exists())):
            raise ValueError(f"拒绝链接、忽略文件或未知路径 {path}")
        if path in baseline:
            (dest / path).parent.mkdir(parents=True, exist_ok=True)
            (dest / path).write_bytes(git("show", f"HEAD:{path}"))
            if git("ls-tree", "HEAD", "--", path).startswith(b"100755 "):
                (dest / path).chmod(0o755)
    git("add", ".", cwd=dest)
    git("-c", "user.name=Review", "-c", "user.email=review@localhost",
        "commit", "-qm", "baseline", "--allow-empty", cwd=dest)
    for path in files:
        target = dest / path
        if (ROOT / path).is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, target)
        elif target.exists():
            target.unlink()
    git("add", "-A", cwd=dest)
    return git("diff", "--cached", "--stat", cwd=dest).decode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--send", action="store_true", help="联网提交所选差异供托管审查")
    args = parser.parse_args()
    if any(os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")):
        parser.error("请在普通工作区终端执行，避免继承其他 Git 索引")
    with TemporaryDirectory(prefix="dss-coderabbit-") as tmp:
        dest = Path(tmp)
        try:
            stats = prepare(dest, args.files)
        except ValueError as exc:
            parser.error(str(exc))
        if not stats:
            parser.error("所选文件没有差异")
        print(stats, flush=True)
        if args.send:
            result = subprocess.run(["coderabbit", "review", "--agent", "--uncommitted",
                                     "--base", "main", "--fresh", "-c", str(RULES)], cwd=dest, env=isolated_environment())
            return result.returncode
        print("仅预览，确认内容后加 --send 发起 CodeRabbit 审查。")


if __name__ == "__main__":
    raise SystemExit(main())
