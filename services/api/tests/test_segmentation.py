"""切分规则回归测试。

这些用例对应 `evals/corpus` 里的真实语料形态。规则改动最容易悄悄退化，
所以每条都写清「为什么这么判」，而不是只断言长度。
"""

from __future__ import annotations

from app.services.extraction import ExtractedSection
from app.services.processing import (
    _is_heading,
    _is_page_noise,
    _looks_like_title_line,
    _split_sections,
)


def section(text: str) -> ExtractedSection:
    return ExtractedSection(title="文件", text=text, locator="文件正文", confidence=80)


def test_chinese_numbered_headings_are_split():
    """教材与 PDF 转出的小节标题是「一、二、」，不是 Markdown 的 #。"""
    text = (
        "一、质量守恒定律\n"
        "参加化学反应的各物质的质量总和，等于反应后生成的各物质的质量总和。\n"
        "\n"
        "二、实验验证\n"
        "红磷燃烧实验需要在密闭容器中进行，否则白烟会逸散。\n"
        "\n"
        "三、微观解释\n"
        "化学反应中原子种类不变、数目不增不减。\n"
    )
    chunks = _split_sections(section(text))
    assert len(chunks) == 3
    assert chunks[0].startswith("一、质量守恒定律")
    assert chunks[2].startswith("三、微观解释")


def test_body_sentences_starting_with_number_word_are_not_headings():
    """正文里的「一年之中」不能当成「一、」小节标题。"""
    assert not _is_heading("一年之中，四季更替，草木荣枯。")
    assert not _is_heading("三、四年间，他一直在这里工作。")
    assert _is_heading("三、从微观角度解释质量守恒")


def test_markdown_headings_still_work():
    """新规则不能破坏原有的 Markdown 切分。"""
    text = "# 勾股定理\n\n直角三角形两直角边平方和等于斜边平方。\n\n## 例题\n\n已知两边为 3 和 4，求斜边。\n"
    chunks = _split_sections(section(text))
    assert len(chunks) == 2
    assert chunks[0].startswith("# 勾股定理")


def test_page_header_and_footer_are_dropped():
    """页眉页脚不是知识，建成单元会污染交付内容。"""
    assert _is_page_noise("第 14 页")
    assert _is_page_noise("第 14 页 北师大版物理 八年级上册")
    assert _is_page_noise("- 12 -")
    assert not _is_page_noise("第 14 页开始介绍密度的定义，这一节先讲比值。这一段是正文，不应该被当成页眉丢掉。")
    assert not _is_page_noise("密度等于质量除以体积。")


def test_titles_without_heading_markup_are_split_apart():
    """古诗三首这类文档只有篇名、没有层级标题，不能让三首诗合成一个单元。"""
    text = (
        "古诗三首\n"
        "\n"
        "山行\n"
        "\n"
        "远上寒山石径斜，白云生处有人家。\n"
        "\n"
        "赠刘景文\n"
        "\n"
        "荷尽已无擎雨盖，菊残犹有傲霜枝。\n"
    )
    chunks = _split_sections(section(text))
    assert len(chunks) == 3, "总标题、两首诗应各自成段"
    assert "远上寒山" in chunks[1]
    assert "荷尽已无" in chunks[2]


def test_long_paragraph_is_not_treated_as_title_line():
    """一整段没有标题的正文不能被当成篇名切碎。"""
    prose = "本题考查的是密度公式的应用，需要先求出体积再代入计算。" * 3
    assert not _looks_like_title_line(prose)
    chunks = _split_sections(section(prose))
    assert len(chunks) == 1
