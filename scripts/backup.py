#!/usr/bin/env python
"""把数据目录打成一份可搬走的备份。

只备份「不能重新生成」的东西：数据库和上传的原件。OCR 缓存、ASR 缓存都能
重算（重算是要花钱的，但那是可接受的代价），打进去只会让备份体积翻几倍。

数据库用 sqlite 的在线备份接口，不需要先停服务：直接 cp 正在写入的库
（尤其开了 WAL 时）会拿到一个看起来完整、实际上缺最后几条记录的文件。

用法：
    python scripts/backup.py                    # 备份 ./data
    python scripts/backup.py --data /data --out /backups
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path


def _resolve_data_dir(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.cwd() / "data").resolve()


def main() -> int:
    parser = argparse.ArgumentParser(description="备份知识加工台的数据目录")
    parser.add_argument("--data", help="数据目录，默认取 DATA_DIR 或 ./data")
    parser.add_argument("--out", help="备份文件输出目录，默认 <数据目录>/backups")
    arg = parser.parse_args()

    data_dir = _resolve_data_dir(arg.data)
    if not data_dir.is_dir():
        print(f"数据目录不存在：{data_dir}", file=sys.stderr)
        return 1

    db_path = data_dir / "app.db"
    if not db_path.is_file():
        print(f"没有找到数据库文件：{db_path}", file=sys.stderr)
        print("服务至少要启动过一次才会创建 app.db。", file=sys.stderr)
        return 1

    out_dir = Path(arg.out).expanduser().resolve() if arg.out else data_dir / "backups"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    archive = out_dir / f"zhishi-data-{stamp}.tar.gz"

    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "app.db"
        # 在线备份：拿到的是一个一致的快照，不是「拷到一半的库」。
        source = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            target = sqlite3.connect(snapshot)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()

        with tarfile.open(archive, "w:gz") as tar:
            tar.add(snapshot, arcname="app.db")
            uploads = data_dir / "uploads"
            if uploads.is_dir():
                tar.add(uploads, arcname="uploads")

    size_mb = archive.stat().st_size / 1024 / 1024
    units = _count_units(db_path)
    has_uploads = (data_dir / "uploads").is_dir()
    print(f"备份完成：{archive}")
    print(f"  体积 {size_mb:.1f} MB · 知识单元 {units} 个 · 原件{'已包含' if has_uploads else '为空'}")
    print(f"  恢复：python scripts/restore.py {archive}")
    return 0


def _count_units(db_path: Path) -> int:
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            return int(conn.execute("select count(*) from knowledge_units").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error:
        # 统计失败不影响备份本身，别把已经成功的备份报成失败。
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
