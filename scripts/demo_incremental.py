"""段落级增量的演示脚本。跑完能在终端看到一张对比表，也能在界面上看到结果。

它做四件事：
  1. 在一个临时共享盘里放 3 份教材稿
  2. 建数据源 → 第一次同步 → 处理（全量）
  3. 只改动其中一份里的一个段落 → 再同步 → 再处理
  4. 什么都不改第三次同步，确认不产生新批次

用法：先 `make dev-api`，另开一个终端 `make demo-incremental`。
"""

from __future__ import annotations

import json
import shutil
import sys
import time
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError

API = "http://127.0.0.1:8000/api/v1"
EMAIL = "admin@zhishi.local"
PASSWORD = "zhishi-2026"
LAB = Path("/tmp/inc-lab")

# 会话走 HttpOnly Cookie，用 cookie jar 保持登录态。
_JAR = CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_JAR))

CORPUS = {
    "勾股定理.md": """# 勾股定理

直角三角形两条直角边的平方和等于斜边的平方，即 a² + b² = c²。这是初中几何最基础也最常用的结论。

## 典型例题

已知直角三角形的两条直角边分别为 3 和 4，求斜边长度。根据勾股定理，斜边为 5。

## 易错点

计算时先确认哪一条边是斜边，避免把直角边和斜边混淆。

## 常见变式

已知斜边和一条直角边求另一条直角边，同样用勾股定理；判断三角形是否为直角三角形时用它的逆定理。
""",
    "一次函数.md": """# 一次函数

形如 y = kx + b（k ≠ 0）的函数叫一次函数。k 决定直线的倾斜方向和陡缓，b 决定与 y 轴的交点。

## 图像性质

k > 0 时 y 随 x 增大而增大；k < 0 时 y 随 x 增大而减小。

## 与方程的关系

一元一次方程 kx + b = 0 的解，就是函数图象与 x 轴交点的横坐标。
""",
    "光的反射.md": """# 光的反射

光遇到物体表面时，一部分光会被反射回来。反射光线、入射光线和法线在同一平面内。

## 反射定律

反射角等于入射角，这是几何光学中最基本的一条规律。

## 镜面反射与漫反射

光滑表面发生镜面反射，粗糙表面发生漫反射，两者都遵守反射定律。
""",
}

# 第二次只改「勾股定理」的「典型例题」这一段，其余一字不动。
PATCHED = CORPUS["勾股定理.md"].replace(
    "已知直角三角形的两条直角边分别为 3 和 4，求斜边长度。根据勾股定理，斜边为 5。",
    "已知直角三角形的两条直角边分别为 5 和 12，求斜边长度。根据勾股定理，斜边为 13。",
)

_token: str = ""


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{API}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with _OPENER.open(req, timeout=60) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else {})
    except HTTPError as exc:
        raw = exc.read().decode()
        try:
            detail = json.loads(raw).get("detail", raw)
        except json.JSONDecodeError:
            detail = raw
        return exc.code, {"detail": detail}


def step(text: str) -> None:
    print(f"\n\033[1m{text}\033[0m")


def wait_batch(batch_id: str, timeout: int = 120) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        _, batch = call("GET", f"/batches/{batch_id}")
        if batch.get("status") not in ("draft", "processing"):
            return batch
        time.sleep(0.6)
    raise SystemExit(f"批次 {batch_id} 处理超时")


def run_sync(feed_id: str) -> dict:
    """发起同步并等这一轮跑完。必须等「新出现的一条」记录，否则会读成上一轮的结果。"""
    _, before = call("GET", f"/sources/{feed_id}/runs?limit=50")
    seen = {row["id"] for row in before}

    status, resp = call("POST", f"/sources/{feed_id}/sync")
    if status != 202:
        raise SystemExit(f"同步失败 {status}: {resp}")

    deadline = time.time() + 60
    while time.time() < deadline:
        _, runs = call("GET", f"/sources/{feed_id}/runs?limit=50")
        fresh = [run for run in runs if run["id"] not in seen]
        if fresh and fresh[0].get("finished_at"):
            return fresh[0]
        time.sleep(0.5)
    raise SystemExit("同步超时")


def process(batch_id: str) -> dict:
    """数据源同步成功后会自动入队处理，这里只需要等它跑完。"""
    return wait_batch(batch_id)


def line(label: str, batch: dict) -> None:
    print(
        f"  {label:<14} 单元 {batch['total_units']:>2}  "
        f"沿用 {batch['reused_units']:>2}  新处理 {batch['stale_units']:>2}"
    )


def main() -> int:
    status, resp = call("POST", "/auth/login", {"email": EMAIL, "password": PASSWORD})
    if status != 200:
        print("登录失败，先确认 API 已启动且口令正确：", resp)
        return 1
    print("已登录：", resp["workspace"]["name"], "/", resp["user"]["email"])

    if LAB.exists():
        shutil.rmtree(LAB)
    LAB.mkdir(parents=True)
    for name, text in CORPUS.items():
        (LAB / name).write_text(text, encoding="utf-8")

    step("第 1 轮 · 三份新稿，全量处理")
    _, feed = call(
        "POST",
        "/sources",
        {
            "name": "增量演示 · 初中理科共享盘",
            "kind": "folder",
            "location": str(LAB),
            "scope_type": "industry",
            "industry_code": "education",
            "chain_code": "basic-content",
            "purpose": "education_tutoring",
            "attributes": {
                "province": "全国",
                "grade": "初二",
                "subject": "数学",
                "publisher": "人民教育出版社",
                "edition": "2024 版",
            },
            "interval_hours": 24,
        },
    )
    print("  数据源:", feed["name"])
    run = run_sync(feed["id"])
    print(f"  同步结果：新增 {run['added']} 份，修改 {run['modified']} 份")
    if not run.get("batch_id"):
        print("  没有生成批次，跳过")
        return 1
    first = process(run["batch_id"])
    line("全量", first)

    step("第 2 轮 · 只改《勾股定理》的「典型例题」一段")
    (LAB / "勾股定理.md").write_text(PATCHED, encoding="utf-8")
    run = run_sync(feed["id"])
    print(f"  同步结果：新增 {run['added']} 份，修改 {run['modified']} 份")
    second = process(run["batch_id"])
    line("增量", second)

    step("第 3 轮 · 什么都不改")
    run = run_sync(feed["id"])
    print(
        f"  同步结果：新增 {run['added']} 份，修改 {run['modified']} 份，"
        f"未变 {run['unchanged']} 份"
    )

    step("结论")
    print(f"  全量一轮要处理 {first['total_units']} 段；改动一段后只处理 {second['total_units']} 段，")
    print(f"  其余 {second['reused_units']} 段直接沿用了上一轮的已确认片段。")
    print("\n  界面上验证：")
    print(f"    http://localhost:5173/batches/{second['id']}   ← 增量批次，看「沿用片段 / 取代旧片段」")
    print(f"    http://localhost:5173/batches/{first['id']}    ← 原批次，被取代的那段带「已被取代」徽章")
    print("    http://localhost:5173/sources                  ← 数据源与同步记录")
    print(f"\n  演示目录保留在 {LAB}，可以自己改着玩。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
