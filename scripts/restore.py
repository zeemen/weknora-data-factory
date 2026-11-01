#!/usr/bin/env python
"""从一份备份里恢复数据目录。

恢复是破坏性操作：会把当前数据库和上传原件挪到 `<数据目录>/.pre-restore-<时间>`
而不是删掉，出错还能退回来。

用法：
    python scripts/restore.py backups/zhishi-data-20261101-101500.tar.gz
    python scripts/restore.py ... --data /data --yes

服务正在运行时不要恢复：SQLite 会继续往被换掉的旧文件里写，看起来"恢复了但没生效"。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tarfile
from datetime import datetime
from pathlib import Path


def _resolve_data_dir(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.cwd() / "data").resolve()


def _safe_members(tar: tarfile.TarFile) -> list[tarfile.TarInfo]:
    """只接受相对路径、且只有 app.db 与 uploads/ 两项。

    tar 里的绝对路径或 .. 会在解包时写到目录外面；备份文件是用户给的，
    不能默认它可信。
    """
    members: list[tarfile.TarInfo] = []
    for member in tar.getmembers():
        name = member.name
        if name.startswith("/") or ".." in Path(name).parts:
            raise SystemExit(f"备份文件里有非法路径，已中止：{name}")
        if not (name == "app.db" or name.startswith("uploads")):
            continue
        members.append(member)
    return members


def main() -> int:
    parser = argparse.ArgumentParser(description="从备份恢复知识加工台的数据目录")
    parser.add_argument("archive", help="备份文件（tar.gz）")
    parser.add_argument("--data", help="数据目录，默认取 DATA_DIR 或 ./data")
    parser.add_argument("--yes", action="store_true", help="跳过确认")
    arg = parser.parse_args()

    archive = Path(arg.archive).expanduser().resolve()
    if not archive.is_file():
        print(f"备份文件不存在：{archive}", file=sys.stderr)
        return 1

    data_dir = _resolve_data_dir(arg.data)
    data_dir.mkdir(parents=True, exist_ok=True)

    with tarfile.open(archive, "r:gz") as tar:
        members = _safe_members(tar)
        names = {member.name for member in members}
        if "app.db" not in names:
            raise SystemExit("这份备份里没有 app.db，看起来不是本产品的数据备份。")

        if not arg.yes:
            print(f"即将把 {archive.name} 恢复到 {data_dir}")
            print("当前数据会被移到 .pre-restore-<时间> 目录（不删除），然后把服务重启一次。")
            answer = input("确认恢复？输入 yes 继续：").strip().lower()
            if answer != "yes":
                print("已取消。")
                return 1

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        keep = data_dir / f".pre-restore-{stamp}"
        keep.mkdir(parents=True, exist_ok=True)
        for name in ("app.db", "uploads"):
            current = data_dir / name
            if current.exists():
                shutil.move(str(current), str(keep / name))
        print(f"当前数据已移到：{keep}")

        # filter 在 3.12+ 才有，py3.11 及以下直接按成员解包。
        if sys.version_info >= (3, 12):
            tar.extractall(data_dir, members=members, filter="data")
        else:
            tar.extractall(data_dir, members=members)

    print("恢复完成。重新启动服务后生效：make dev-api 或 docker compose restart api")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
