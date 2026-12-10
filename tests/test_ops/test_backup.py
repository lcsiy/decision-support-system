from pathlib import Path

from dss.ops.backup import create_backup, restore_backup, verify_backup


def test_backup_and_verify(tmp_path):
    project = tmp_path / "project"
    (project / "data" / "swing" / "daily").mkdir(parents=True)
    (project / "data" / "swing" / "swing_pool.json").write_text('{"pool": []}', encoding="utf-8")
    (project / "data" / "swing" / "daily" / "20260101_swing.json").write_text("{}", encoding="utf-8")
    (project / "openspec").mkdir()
    (project / "openspec" / "config.yaml").write_text("schema: spec-driven\n", encoding="utf-8")

    manifest = create_backup(project_root=project, dest_root=tmp_path / "backups")
    backup_dir = Path(manifest["backup_dir"])
    assert backup_dir.exists()
    assert manifest["file_count"] == 3

    ok, errors = verify_backup(backup_dir)
    assert ok, errors


def test_verify_detects_corruption(tmp_path):
    project = tmp_path / "project"
    (project / "data" / "swing").mkdir(parents=True)
    (project / "data" / "swing" / "swing_pool.json").write_text('{"pool": []}', encoding="utf-8")

    manifest = create_backup(project_root=project, dest_root=tmp_path / "backups")
    backup_dir = Path(manifest["backup_dir"])
    target = backup_dir / "data" / "swing" / "swing_pool.json"
    target.write_text('{"tampered": true}', encoding="utf-8")

    ok, errors = verify_backup(backup_dir)
    assert not ok
    assert any("校验失败" in e for e in errors)


def test_restore_backup(tmp_path):
    project = tmp_path / "project"
    (project / "data" / "swing").mkdir(parents=True)
    (project / "data" / "swing" / "swing_pool.json").write_text('{"pool": []}', encoding="utf-8")

    manifest = create_backup(project_root=project, dest_root=tmp_path / "backups")
    restore_root = tmp_path / "restore"
    restore_backup(Path(manifest["backup_dir"]), restore_root)
    assert (restore_root / "data" / "swing" / "swing_pool.json").exists()
