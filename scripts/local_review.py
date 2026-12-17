"""DSS 本地开发检查。Git 钩子只检查暂存快照，不带入工作区数据文件。"""
import argparse
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from dss.performance.identity import execution_file


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def paths(*args):
    return {Path(os.fsdecode(p)) for p in git(*args, "-z").split(b"\0") if p}


def evidence(path):
    parts = path.parts
    if len(parts) == 3 and parts[0] == "tests" and parts[1].startswith("test_"):
        return path.match("test_*.py")
    return (path.name == "spec.md" and (
        (len(parts) == 4 and parts[:2] == ("openspec", "specs"))
        or (len(parts) == 6 and parts[:2] == ("openspec", "changes") and parts[3] == "specs")
    ))


def staged_changes():
    git("diff", "--cached", "--check")
    diff = ("diff", "--cached", "--name-only", "--no-renames")
    changed = paths(*diff)
    business = [p for p in changed if p.suffix != ".md" and (
        p.parts[0] in {"dss", "config"} or
        (p.parts[0] == "scripts" and p.name != "local_review.py")
    )]
    if business:
        if not any(map(evidence, paths(*diff, "--diff-filter=AM"))):
            raise SystemExit("业务改动缺少同步暂存的 OpenSpec 规范或分层回归测试。")
    return changed


def snapshot(dest, staged):
    if staged:
        git("checkout-index", "--all", f"--prefix={dest}/")
        return
    for path in paths("ls-files", "--cached", "--others", "--exclude-standard"):
        source = ROOT / path
        if source.is_file() and not source.is_symlink():
            target = dest / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def check(dest, docs_only):
    # 只传递工具路径，隔离用户配置、真实 API 凭据与 Git 索引。
    env = dict(PATH=os.environ["PATH"], HOME=str(dest), PYTHONPATH=str(dest),
               OPENSPEC_TELEMETRY="0", DO_NOT_TRACK="1", TUSHARE_TOKEN="offline")

    def run(*args):
        print("+", *args, flush=True)
        subprocess.run(args, cwd=dest, env=env, check=True)

    run("openspec", "validate", "--all", "--strict")
    if docs_only:
        return

    import yaml
    rules = yaml.safe_load((dest / ".coderabbit.yaml").read_text())
    reviews = rules["reviews"]
    if reviews["auto_review"]["enabled"] is not False or not reviews["path_instructions"]:
        raise SystemExit("请保留 CLI 审查规则并关闭远程 PR 自动审查。")
    for manifest in (dest / "config").rglob("*.json"):
        json.loads(manifest.read_text())
    directories = sorted(p.name for p in (dest / "tests").glob("test_*") if p.is_dir())
    if not directories:
        raise SystemExit("未找到分层测试，停止检查。")
    suites = [f"tests/{name}" for name in directories]
    run(sys.executable, "-m", "ruff", "check", "--select", "E9,F63,F7,F82,B,PLE",
        "dss", "scripts", *suites)
    run(sys.executable, "-m", "pytest", "-q", "-rs", "--tb=short", *suites)


def verify_changes(dest, changed, *, run=subprocess.run):
    """导出 Git 基线，受检侧一律用刚验证过的工作区或暂存快照。"""
    manifests = {p.as_posix() for p in changed if p.match("config/strategies*.json")
                 and len(p.parts) == 2 and (dest/p).is_file()}
    if any(execution_file(p) or p.as_posix() in {
        "scripts/replay_portfolio.py", "dss/performance/behavior.py", "dss/performance/identity.py",
        "dss/performance/trace.py", "scripts/validate_strategy.py", "scripts/validation_worker.py"
    } for p in changed):
        manifests.add("config/strategies.json")
    if not manifests:
        return
    if not (ROOT/"data/warehouse/market.db").is_file():
        print("绩效验证未完成，缺少本地 data/warehouse/market.db。无可比证据，不能判断收益改善。", flush=True)
        return False
    revision = git("rev-parse", "--verify", "HEAD").decode().strip()
    with TemporaryDirectory(prefix="dss-baseline-") as tmp:
        directories = paths("ls-tree", "--name-only", revision) & {Path("dss"), Path("config"), Path("scripts")}
        if not directories:
            raise SystemExit("基线缺少交易代码，无法运行对照")
        archive = git("archive", "--format=tar", revision, "--", *sorted(directories))
        with tarfile.open(fileobj=io.BytesIO(archive)) as tree:
            for member in tree:
                path = Path(member.name)
                if member.isfile() and path.suffix in {".py", ".json"}:
                    target = Path(tmp) / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(tree.extractfile(member).read())
        args = [sys.executable, "-I", "scripts/validate_strategy.py", "--baseline", tmp,
                "--market", str(ROOT/"data/warehouse/market.db"),
                "--output", str(ROOT/"data/validation"), "--revision", revision]
        for name in sorted(manifests):
            args.extend(["--manifest", name])
        print("离线绩效验证", revision[:12], *sorted(manifests), flush=True)
        run(args, cwd=dest, check=True, env=dict(PATH=os.environ["PATH"], HOME=str(dest)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged", action="store_true", help="只校验 Git 暂存内容")
    args = parser.parse_args()
    docs_only = False
    if args.staged:
        changed = staged_changes()
        if not changed:
            print("暂存区没有改动。检查工作区请去掉 --staged。")
            return
        docs_only = all(p.suffix == ".md" for p in changed)
    else:
        git("diff", "--check")
        git("diff", "--cached", "--check")
        changed = paths("diff", "--name-only", "--no-renames", "HEAD") | paths(
            "ls-files", "--others", "--exclude-standard")
    with TemporaryDirectory(prefix="dss-review-") as tmp:
        dest = Path(tmp)
        snapshot(dest, args.staged)
        check(dest, docs_only)
        checked = verify_changes(dest, changed)
    print("静态检查与回归通过，绩效验证缺少行情。" if checked is False
          else "本地检查通过。请按 AGENTS.md 复核差异与回放证据。")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        if exc.output:
            print(os.fsdecode(exc.output), file=sys.stderr)
        sys.exit(exc.returncode)
    except FileNotFoundError as exc:
        sys.exit(f"缺少本地工具或文件 {exc.filename}，请检查 README 第 7 节。")
