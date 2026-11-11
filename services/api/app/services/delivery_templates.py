"""交付文档的渲染模板。

中台是通用加工台，下游 Agent 往往有自己的语料规范。旅伴的 K3 语料要求
「知识ID / 场景 / 关联锚点 / 关键词 + 来源与核对 + 资料摘要与适用边界」，
而中台默认按「批次名 + 逐单元标题 + 来源定位」拼装 —— 两者形状不同。

这里只做一件事：把已经确认过的知识单元**按目标规范重组**成一篇文档。

两条硬边界：

* 不改写任何单元正文。三段内容原样拼接，连行序都不重排；去掉的只是中台
  自己附加的「> 来源：文件正文 / 片段 N」那类装配行。
* 不伪造审校状态。来源原文写了「审核状态」就原样留；原文没有这一行时，
  补一条明确写着「双签审校未完成」的中性说明，绝不写成已审校。

识别不了结构（单元缺失、一个文件里有多组语料）就返回 None，由调用方退回
通用模板 —— 宁可多一篇通用格式的文档，也不要静默少讲或拼错。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

K3_HEADER_KEYS = ("知识ID", "场景", "关联锚点", "关键词")
SOURCE_TITLE = "来源与核对"
SUMMARY_TITLE = "资料摘要与适用边界"
MISSING_REVIEW_LINE = "审核状态：中台加工产出，双签审校未完成；不以平台解析成功代替内容审校。"


@dataclass(slots=True)
class RenderedDocument:
    title: str
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)


def _header_fields(content: str) -> dict[str, str] | None:
    """从元数据头里读出字段，只用于结构化 metadata，不改正文。

    知识ID 与场景是判据，缺一个就不当 K3 语料处理，避免把普通文字误判成
    某条 Agent 语料然后按错格式交付。
    """
    fields: dict[str, str] = {}
    for line in content.splitlines():
        for key in K3_HEADER_KEYS:
            if line.startswith(f"{key}："):
                fields[key] = line.split("：", 1)[1].strip()
    return fields if {"知识ID", "场景"} <= fields.keys() else None


def _with_review_line(source: str) -> str:
    """原文有审核状态就原样留；没有就补一条中性的未审校说明。"""
    if any(line.startswith("审核状态：") for line in source.splitlines()):
        return source.rstrip()
    return f"{source.rstrip()}\n{MISSING_REVIEW_LINE}"


def _split_list(raw: str) -> list[str]:
    return [item.strip() for item in raw.replace("、", ",").split(",") if item.strip()]


def render_k3_document(units: list[Any]) -> RenderedDocument | None:
    """把一份 K3 正本语料被切成的单元重组回目标格式。

    ``units`` 是同一个 asset 下、按 position 排好序的 KnowledgeUnit；只读取
    ``title`` 与 ``content`` 两个属性，不碰数据库、不写回任何东西。
    """
    header_hits = [
        (index, fields)
        for index, unit in enumerate(units)
        if (fields := _header_fields(unit.content)) is not None
    ]
    sources = [unit for unit in units if unit.title == SOURCE_TITLE]
    summaries = [unit for unit in units if unit.title == SUMMARY_TITLE]
    # 结构必须唯一确定：一个文件里混了多组语料时退回，避免静默丢掉后半份。
    if len(header_hits) != 1 or len(sources) != 1 or len(summaries) != 1:
        return None

    header_index, fields = header_hits[0]
    header_unit = units[header_index]
    source_unit, summary_unit = sources[0], summaries[0]
    lines = [
        f"# {header_unit.title}",
        "",
        header_unit.content.rstrip(),
        "",
        f"## {SOURCE_TITLE}",
        "",
        _with_review_line(source_unit.content),
        "",
        f"## {SUMMARY_TITLE}",
        "",
        summary_unit.content.rstrip(),
        "",
    ]
    metadata: dict[str, Any] = {
        "corpus_format": "lban_k3",
        "knowledge_id": fields.get("知识ID", ""),
        "scene": fields.get("场景", ""),
        "anchor_ids": _split_list(fields.get("关联锚点", "")),
        "keywords": _split_list(fields.get("关键词", "")),
        "k3_missing_fields": [key for key in K3_HEADER_KEYS if key not in fields],
        # 双签是下游的治理流程（规格 03 §9.2），中台只声明自己没签过。
        "hub_dual_sign": "not_performed",
    }
    return RenderedDocument(
        title=header_unit.title, content="\n".join(lines), metadata=metadata
    )
