"""DSS 关键数据备份与校验。

默认备份：data/swing、data/feedback、data/control、data/audit、openspec。
不备份 113MB 的分钟数据；分钟数据可重新采集，且体积大。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

DEFAULT_SOURCES = (
    "data/swing",
    "data/feedback",
    "data/control",
    "data/audit",
    "data/decisions.db",
    ".env",
    "dss/config.py",
    "openspec",
)

_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _iter_files(root: Path) -> Iterable[Path]:
    for path in sorted(root.rglob("*")):
        if path.is_file():
            yield path


def create_backup(
    project_root: Path,
    sources: Optional[Sequence[str]] = None,
    dest_root: Optional[Path] = None,
    label: Optional[str] = None,
) -> dict:
    """创建备份，返回 manifest。"""
    project_root = Path(project_root)
    sources = tuple(sources or DEFAULT_SOURCES)
    dest_root = Path(dest_root or (project_root / "backups"))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    label_part = f"-{label}" if label else ""
    backup_dir = dest_root / f"dss-backup-{stamp}{label_part}"
    backup_dir.mkdir(parents=True, exist_ok=False)

    entries: List[dict] = []
    missing: List[str] = []
    for rel in sources:
        src = project_root / rel
        if not src.exists():
            missing.append(rel)
            continue
        dst = backup_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=_IGNORE)
        else:
            shutil.copy2(src, dst)

    lines = []
    for path in _iter_files(backup_dir):
        rel = path.relative_to(backup_dir).as_posix()
        digest = sha256_file(path)
        entries.append({"path": rel, "sha256": digest, "size": path.stat().st_size})
        lines.append(f"{digest}  {rel}")

    (backup_dir / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    manifest = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "project_root": str(project_root),
        "backup_dir": str(backup_dir),
        "sources": list(sources),
        "missing_sources": missing,
        "file_count": len(entries),
        "total_bytes": sum(e["size"] for e in entries),
        "files": entries,
    }
    (backup_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def verify_backup(backup_dir: Path) -> Tuple[bool, List[str]]:
    """按 SHA256SUMS 校验备份完整性。"""
    backup_dir = Path(backup_dir)
    sums_path = backup_dir / "SHA256SUMS"
    if not sums_path.exists():
        return False, ["缺少 SHA256SUMS"]

    errors: List[str] = []
    checked = 0
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            expected, rel = line.split("  ", 1)
        except ValueError:
            errors.append(f"无法解析校验行: {line!r}")
            continue
        path = backup_dir / rel
        if not path.exists():
            errors.append(f"文件缺失: {rel}")
            continue
        actual = sha256_file(path)
        checked += 1
        if actual != expected:
            errors.append(f"校验失败: {rel} (expected {expected[:12]}..., got {actual[:12]}...)")
    if checked == 0:
        errors.append("SHA256SUMS 为空")
    return not errors, errors


def restore_backup(backup_dir: Path, target_root: Path) -> None:
    """把备份恢复到目标目录（用于演练；会覆盖同名文件）。"""
    backup_dir = Path(backup_dir)
    target_root = Path(target_root)
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"缺少 manifest.json: {backup_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for rel in manifest.get("sources", []):
        src = backup_dir / rel
        if not src.exists():
            continue
        dst = target_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True, ignore=_IGNORE)
        else:
            shutil.copy2(src, dst)
