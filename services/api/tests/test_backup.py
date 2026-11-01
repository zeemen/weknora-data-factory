"""备份与恢复脚本的测试。

这两个脚本不进 API 包，但它们是「客户数据在哪」这件事的唯一保险，
所以按正式代码的标准测：备份要能拿回来，恢复不能写到目录外面。
"""

from __future__ import annotations

import importlib.util
import io
import sqlite3
import sys
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load(name: str) -> ModuleType:
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"scripts_{name}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_database(path: Path, units: int = 3) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("create table knowledge_units (id integer primary key, title text)")
        conn.executemany(
            "insert into knowledge_units (title) values (?)", [(f"片段 {i}",) for i in range(units)]
        )
        conn.commit()
    finally:
        conn.close()


def _run(module: ModuleType, argv: list[str], monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(sys, "argv", [module.__name__, *argv])
    return module.main()


def test_backup_contains_database_and_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    (data_dir / "uploads").mkdir(parents=True)
    (data_dir / "uploads" / "教材.md").write_text("勾股定理", encoding="utf-8")
    _make_database(data_dir / "app.db", units=3)
    # 缓存目录不该进备份：它能重算，打进去只会让备份大几倍。
    (data_dir / "ocr-cache").mkdir()
    (data_dir / "ocr-cache" / "big.bin").write_bytes(b"x" * 1024)

    backup = _load("backup")
    assert _run(backup, ["--data", str(data_dir)], monkeypatch) == 0

    archives = sorted((data_dir / "backups").glob("zhishi-data-*.tar.gz"))
    assert len(archives) == 1
    with tarfile.open(archives[0], "r:gz") as tar:
        names = tar.getnames()
    assert "app.db" in names
    assert "uploads/教材.md" in names
    assert not any("ocr-cache" in name for name in names)


def test_backup_snapshot_is_readable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _make_database(data_dir / "app.db", units=7)

    backup = _load("backup")
    _run(backup, ["--data", str(data_dir)], monkeypatch)

    archive = next((data_dir / "backups").glob("*.tar.gz"))
    with tarfile.open(archive, "r:gz") as tar:
        member = tar.extractfile("app.db")
        assert member is not None
        payload = member.read()

    # 快照必须是能打开的库，不是半截文件。
    probe = tmp_path / "probe.db"
    probe.write_bytes(payload)
    conn = sqlite3.connect(probe)
    try:
        assert conn.execute("select count(*) from knowledge_units").fetchone()[0] == 7
    finally:
        conn.close()


def test_backup_without_database_fails_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "empty"
    data_dir.mkdir()

    backup = _load("backup")
    assert _run(backup, ["--data", str(data_dir)], monkeypatch) == 1


def test_restore_rejects_path_traversal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = tmp_path / "evil.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        payload = b"pwned"
        info = tarfile.TarInfo("../evil.txt")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))

    target = tmp_path / "d"
    target.mkdir()
    restore = _load("restore")
    monkeypatch.setattr(sys, "argv", ["restore", str(archive), "--data", str(target), "--yes"])
    with pytest.raises(SystemExit) as excinfo:
        restore.main()
    assert "非法路径" in str(excinfo.value)
    # 写不到目录外面：上一级不该出现 evil.txt。
    assert not (tmp_path / "evil.txt").exists()


def test_restore_requires_app_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    archive = tmp_path / "not-ours.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        payload = b"hello"
        info = tarfile.TarInfo("uploads/a.md")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))

    restore = _load("restore")
    monkeypatch.setattr(
        sys, "argv", ["restore", str(archive), "--data", str(tmp_path / "d"), "--yes"]
    )
    with pytest.raises(SystemExit) as excinfo:
        restore.main()
    assert "app.db" in str(excinfo.value)


def test_restore_keeps_previous_data_aside(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    (source / "uploads").mkdir(parents=True)
    (source / "uploads" / "new.md").write_text("新版本", encoding="utf-8")
    _make_database(source / "app.db", units=5)

    backup = _load("backup")
    _run(backup, ["--data", str(source)], monkeypatch)
    archive = next((source / "backups").glob("*.tar.gz"))

    target = tmp_path / "target"
    target.mkdir()
    _make_database(target / "app.db", units=1)
    (target / "uploads").mkdir()
    (target / "uploads" / "old.md").write_text("旧版本", encoding="utf-8")

    restore = _load("restore")
    monkeypatch.setattr(sys, "argv", ["restore", str(archive), "--data", str(target), "--yes"])
    assert restore.main() == 0

    kept = list(target.glob(".pre-restore-*"))
    assert len(kept) == 1
    assert (kept[0] / "uploads" / "old.md").exists()
    assert not (target / "uploads" / "old.md").exists()
    assert (target / "uploads" / "new.md").read_text(encoding="utf-8") == "新版本"

    conn = sqlite3.connect(target / "app.db")
    try:
        assert conn.execute("select count(*) from knowledge_units").fetchone()[0] == 5
    finally:
        conn.close()
