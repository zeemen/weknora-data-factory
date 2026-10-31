#!/usr/bin/env python
"""在标注语料上评估抽取管线。

设计原则：

1. **走真实管线**。评估器不复制切分与分类逻辑，而是建临时库、建批次、上传、
   调用 `process_batch`，再读接口返回。复制一份逻辑等于评估复制品。
2. **不伪造通过**。语料里的缺陷样例会真实扣分，报告如实写没通过的原因。
3. **能量化才改提示词**。没有基线数字，"提示词改好了一点"只是感觉。

用法：

    .venv/bin/python scripts/eval_extraction.py                     # 规则模式
    LLM_ENABLED=true LLM_API_KEY=... .venv/bin/python scripts/...   # 大模型模式
    .venv/bin/python scripts/eval_extraction.py --report evals/report-rules.md
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "api"))

import yaml
from app.config import Settings
from app.factory import create_app
from app.services import processing
from fastapi.testclient import TestClient

CORPUS_DIR = ROOT / "evals" / "corpus"
BOOTSTRAP_EMAIL = "eval@zhishi.local"
BOOTSTRAP_PASSWORD = "eval-password"

# 用途 → 批次归属参数。和前端提交的口径保持一致。
SCOPE = {
    "education_tutoring": ("education", "basic-content", "eval-education"),
    "tourism_guide": ("tourism", "museum-curation", "eval-tourism"),
    "general": ("other", "midstream", "eval-enterprise"),
}

FRONT_MATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


@dataclass
class Sample:
    path: Path
    id: str
    name: str
    purpose: str
    attributes: dict[str, str]
    units: list[dict]
    relations: list[list]
    body: str
    notes: str = ""


@dataclass
class SampleResult:
    sample: Sample
    status: str
    actual_units: list[dict]
    actual_relations: list[dict]
    issues: list[dict]
    match: dict[int, int] = field(default_factory=dict)  # 期望序号 → 实际序号

    @property
    def expected(self) -> int:
        return len(self.sample.units)

    @property
    def actual(self) -> int:
        return len(self.actual_units)

    @property
    def title_recall(self) -> float:
        return len(self.match) / self.expected if self.expected else 0.0

    @property
    def type_hits(self) -> int:
        hits = 0
        for expected_index, actual_index in self.match.items():
            want = self.sample.units[expected_index]["type"]
            got = self.actual_units[actual_index]["unit_type"]
            if want == got:
                hits += 1
        return hits

    @property
    def type_recall(self) -> float:
        return self.type_hits / self.expected if self.expected else 0.0

    @property
    def topic_slots(self) -> int:
        return sum(len(u.get("topics") or []) for u in self.sample.units)

    @property
    def topic_hits(self) -> int:
        hits = 0
        for expected_index, actual_index in self.match.items():
            want = set(self.sample.units[expected_index].get("topics") or [])
            got = set(self.actual_units[actual_index]["metadata_json"].get("topics") or [])
            hits += len(want & got)
        return hits

    @property
    def topic_recall(self) -> float:
        return self.topic_hits / self.topic_slots if self.topic_slots else 1.0

    @property
    def entity_slots(self) -> int:
        return sum(len(u.get("entities") or []) for u in self.sample.units)

    @property
    def entity_hits(self) -> int:
        hits = 0
        for expected_index, actual_index in self.match.items():
            want = set(self.sample.units[expected_index].get("entities") or [])
            if not want:
                continue
            entities = self.actual_units[actual_index]["metadata_json"].get("entities") or {}
            got = {str(value) for value in entities.values() if value}
            hits += len(want & got)
        return hits

    @property
    def entity_recall(self) -> float | None:
        return self.entity_hits / self.entity_slots if self.entity_slots else None

    def relation_pair_found(self, left: int, right: int) -> dict | None:
        """期望的两个单元之间是否被连上了，与关系类型无关。"""
        if left not in self.match or right not in self.match:
            return None
        a = self.actual_units[self.match[left]]["id"]
        b = self.actual_units[self.match[right]]["id"]
        for relation in self.actual_relations:
            pair = {relation["source_unit_id"], relation["target_unit_id"]}
            if pair == {a, b}:
                return relation
        return None

    @property
    def relation_recall(self) -> float | None:
        if not self.sample.relations:
            return None
        found = sum(
            1
            for left, right, _ in self.sample.relations
            if self.relation_pair_found(left, right)
        )
        return found / len(self.sample.relations)

    @property
    def relation_type_hits(self) -> int:
        hits = 0
        for left, right, wanted in self.sample.relations:
            relation = self.relation_pair_found(left, right)
            if relation and relation["relation_type"] == wanted:
                hits += 1
        return hits


def load_samples(only: str | None = None) -> list[Sample]:
    samples: list[Sample] = []
    for path in sorted(CORPUS_DIR.rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        found = FRONT_MATTER.match(text)
        if not found:
            raise SystemExit(f"{path} 缺少 front matter 标注")
        meta = yaml.safe_load(found.group(1))
        if only and only not in meta["id"] and only not in path.name:
            continue
        samples.append(
            Sample(
                path=path,
                id=meta["id"],
                name=meta.get("name", path.stem),
                purpose=meta["purpose"],
                attributes=meta.get("attributes") or {},
                units=meta.get("units") or [],
                relations=meta.get("relations") or [],
                body=text[found.end() :].lstrip("\n"),
                notes=(meta.get("notes") or "").strip(),
            )
        )
    return samples


def build_settings() -> Settings:
    tmp = Path(tempfile.mkdtemp(prefix="kh-eval-"))
    return Settings(
        app_env="eval",
        database_url=f"sqlite:///{tmp / 'eval.db'}",
        data_dir=tmp / "data",
        weknora_mock_mode=True,
        weknora_base_url="",
        weknora_api_key="",
        weknora_default_kb_id="eval-kb",
        bootstrap_email=BOOTSTRAP_EMAIL,
        bootstrap_password=BOOTSTRAP_PASSWORD,
        # 评估直接调用 process_batch，不需要队列也不需要 worker 线程。
        job_inline=True,
    )


def align(sample: Sample, units: list[dict]) -> dict[int, int]:
    """按标注的 key 做子串匹配，每个实际单元只能被认领一次。"""
    used: set[int] = set()
    match: dict[int, int] = {}
    for index, expected in enumerate(sample.units):
        key = expected["key"]
        for actual_index, unit in enumerate(units):
            if actual_index in used:
                continue
            if key in unit["title"]:
                match[index] = actual_index
                used.add(actual_index)
                break
    return match


def run_sample(client: TestClient, app, settings: Settings, sample: Sample) -> SampleResult:
    industry, chain, enterprise = SCOPE[sample.purpose]
    created = client.post(
        "/api/v1/batches",
        json={
            "name": f"[评估] {sample.name}",
            "scope_type": "chain",
            "industry_code": industry,
            "chain_code": chain,
            "enterprise_id": enterprise,
            "purpose": sample.purpose,
            "attributes": sample.attributes,
        },
    )
    created.raise_for_status()
    batch_id = created.json()["id"]

    uploaded = client.post(
        f"/api/v1/batches/{batch_id}/assets",
        files=[("files", (sample.path.name, sample.body.encode("utf-8"), "text/markdown"))],
    )
    uploaded.raise_for_status()

    processing.process_batch(app.state.session_factory, batch_id, settings)

    detail = client.get(f"/api/v1/batches/{batch_id}").json()
    # 接口已按 position 排好序，返回顺序就是阅读顺序。
    units = detail["units"]
    return SampleResult(
        sample=sample,
        status=detail["status"],
        actual_units=units,
        actual_relations=detail["relations"],
        issues=detail["issues"],
        match=align(sample, units),
    )


PURPOSE_LABELS = {
    "education_tutoring": "教育",
    "tourism_guide": "文旅",
    "general": "通用",
}


def pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.0f}%"


def render(results: list[SampleResult], settings: Settings) -> str:
    engine = "大模型增强" if settings.llm_enabled else "规则抽取"
    lines = [
        "| 样本 | 用途 | 切分 | 类型 | 主题 | 实体 | 关系 | 备注 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for result in results:
        note_bits = [f"{result.actual} 段 / 期望 {result.expected}"]
        missing = [
            result.sample.units[i]["key"]
            for i in range(result.expected)
            if i not in result.match
        ]
        if missing:
            note_bits.append("漏：" + "、".join(missing))
        lines.append(
            "| {id} | {purpose} | {title} | {type_r} | {topic} | {entity} | {rel} | {note} |".format(
                id=result.sample.id,
                purpose=PURPOSE_LABELS.get(result.sample.purpose, result.sample.purpose),
                title=pct(result.title_recall),
                type_r=pct(result.type_recall),
                topic=pct(result.topic_recall),
                entity=pct(result.entity_recall),
                rel=pct(result.relation_recall),
                note="；".join(note_bits),
            )
        )

    titles = [r.title_recall for r in results]
    types = [r.type_recall for r in results]
    lines += [
        "",
        f"**{engine} · 汇总**",
        "",
        f"- 样本数 {len(results)}",
        f"- 切分召回（标题对齐） {sum(titles) / len(titles) * 100:.1f}%",
        f"- 类型准确率 {sum(types) / len(types) * 100:.1f}%",
    ]
    return "\n".join(lines)


def render_details(results: list[SampleResult]) -> str:
    blocks: list[str] = []
    for result in results:
        blocks.append(f"### {result.sample.id} · {result.sample.name}")
        if result.sample.notes:
            blocks.append(f"> {result.sample.notes}")
        blocks.append("")
        blocks.append("| 期望 | 类型期望 | 实际标题 | 类型实际 | 结果 |")
        blocks.append("| --- | --- | --- | --- | --- |")
        for index, expected in enumerate(result.sample.units):
            if index in result.match:
                unit = result.actual_units[result.match[index]]
                ok = "命中" if unit["unit_type"] == expected["type"] else "类型不符"
                blocks.append(
                    f"| {expected['key']} | {expected['type']} | {unit['title']} | "
                    f"{unit['unit_type']} | {ok} |"
                )
            else:
                blocks.append(f"| {expected['key']} | {expected['type']} | 未产出 | — | 漏切 |")
        extra = [
            unit["title"]
            for index, unit in enumerate(result.actual_units)
            if index not in set(result.match.values())
        ]
        if extra:
            blocks.append("")
            blocks.append("多切出来的片段：" + "、".join(extra))
        blocks.append("")
    return "\n".join(blocks)


def main() -> None:
    parser = argparse.ArgumentParser(description="评估抽取管线的标注语料表现")
    parser.add_argument("--only", help="只跑 id 或文件名包含该字符串的样本")
    parser.add_argument("--report", help="把结果写入 markdown 文件")
    parser.add_argument("--details", action="store_true", help="打印逐样本对齐明细")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="有任何样本切分召回低于 1.0 就返回非零退出码，用于后续接 CI",
    )
    args = parser.parse_args()

    samples = load_samples(args.only)
    if not samples:
        raise SystemExit("没有找到语料")

    settings = build_settings()
    app = create_app(settings)
    results: list[SampleResult] = []
    try:
        with TestClient(app) as client:
            login = client.post(
                "/api/v1/auth/login",
                json={"email": BOOTSTRAP_EMAIL, "password": BOOTSTRAP_PASSWORD},
            )
            login.raise_for_status()
            for sample in samples:
                result = run_sample(client, app, settings, sample)
                results.append(result)
                print(
                    f"{result.sample.id:4} 切分 {pct(result.title_recall):>5} "
                    f"类型 {pct(result.type_recall):>5} 段数 {result.actual}/{result.expected}",
                    file=sys.stderr,
                )
    finally:
        app.state.engine.dispose()

    table = render(results, settings)
    print()
    print(table)
    if args.details:
        print()
        print(render_details(results))
    if args.report:
        target = Path(args.report)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"# 抽取评估报告\n\n{table}\n", encoding="utf-8")
        print(f"\n已写入 {target}", file=sys.stderr)

    if args.strict and any(r.title_recall < 1.0 for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    main()
