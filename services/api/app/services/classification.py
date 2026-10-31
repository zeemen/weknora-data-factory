from __future__ import annotations

import re

SUBJECTS = ["语文", "数学", "英语", "物理", "化学", "道德与法治", "历史", "地理", "生物"]
GRADE_PATTERNS = [
    ("初一", ("初一", "七年级", "七年级上", "七年级下")),
    ("初二", ("初二", "八年级", "八年级上", "八年级下")),
    ("初三", ("初三", "九年级", "九年级上", "九年级下")),
    ("高一", ("高一", "必修一", "必修二")),
    ("高二", ("高二", "选择性必修")),
    ("高三", ("高三", "高考")),
]
PUBLISHERS = [
    ("人民教育出版社", ("人教版", "人民教育出版社")),
    ("江苏凤凰教育出版社", ("苏教版", "江苏凤凰教育出版社")),
    ("北京师范大学出版社", ("北师大版", "北京师范大学出版社")),
]
PROVINCES = ["江苏", "浙江", "北京", "上海", "广东", "山东", "四川"]
EDITIONS = ["2026 版", "2025 版", "2024 版"]
DYNASTIES = [
    "新石器时代",
    "商代",
    "西周",
    "春秋",
    "战国",
    "秦代",
    "汉代",
    "西汉",
    "东汉",
    "三国",
    "六朝",
    "魏晋",
    "南北朝",
    "隋代",
    "唐代",
    "宋代",
    "元代",
    "明代",
    "清代",
    "近现代",
]
CULTURE_TERMS = [
    "佛教",
    "道教",
    "儒家",
    "六朝文化",
    "江南文化",
    "运河文化",
    "海上丝绸之路",
    "青铜文明",
    "陶瓷",
    "书画",
    "建筑",
    "民俗",
    "革命历史",
]
UNIT_TYPE_LABELS = {
    "knowledge_point": "知识点",
    "question": "题目",
    "artifact": "展品 / 文物",
    "person": "人物",
    "narrative": "讲解段落",
    "service_note": "服务信息",
    "section": "资料章节",
}


def _find_first(text: str, values: list[str]) -> str | None:
    for value in values:
        if value in text:
            return value
    return None


def detect_attributes(text: str, purpose: str) -> dict[str, str]:
    detected: dict[str, str] = {}
    if purpose == "education_tutoring":
        subject = _find_first(text, SUBJECTS)
        if subject:
            detected["subject"] = subject
        for grade, patterns in GRADE_PATTERNS:
            if any(pattern in text for pattern in patterns):
                detected["grade"] = grade
                break
        for publisher, patterns in PUBLISHERS:
            if any(pattern in text for pattern in patterns):
                detected["publisher"] = publisher
                break
        province = _find_first(text, PROVINCES)
        if province:
            detected["province"] = province
        edition = _find_first(text, EDITIONS)
        if edition:
            detected["edition"] = edition
    elif purpose == "tourism_guide":
        venue_match = re.search(
            r"([\u4e00-\u9fff]{2,20}(?:博物院|博物馆|纪念馆|艺术馆|美术馆|景区))", text
        )
        if venue_match:
            detected["venue_name"] = venue_match.group(1)
    return detected


def detect_topics(text: str) -> list[str]:
    topics: list[str] = []
    for dynasty in DYNASTIES:
        if dynasty in text:
            topics.append(dynasty)
    for culture in CULTURE_TERMS:
        if culture in text:
            topics.append(culture)
    return list(dict.fromkeys(topics))


ARTIFACT_TERMS = (
    "文物",
    "展品",
    "藏品",
    "器物",
    "书画",
    "砖画",
    "壁画",
    "碑刻",
    "陶俑",
    "瓷器",
    "青铜",
    "玉器",
    "钱币",
    "印章",
    "织绣",
    "家具",
    "雕塑",
    "拓片",
    # 金银器是唐代以降展陈的主力类目。
    "金器",
    "银器",
    "金银器",
    "铜器",
    "漆器",
    "石刻",
    "石窟",
    "遗址",
    # 产品定位包含「5A 景区（含展馆）导览」，建筑与景点点位必须能识别，
    # 否则太和殿、雷峰塔、断桥这类主力讲解内容会被判成普通段落。
    "建筑",
    "殿",
    "塔",
    "桥",
    "堤",
    "园林",
)
# 「真赏斋图」「落霞孤鹜图」这类标题直指一件作品，不必等正文出现「书画」。
ARTWORK_SUFFIXES = ("图", "卷", "轴", "册", "帖", "碑")
PERSON_TERMS = (
    "生平",
    "生卒",
    "籍贯",
    "字号",
    "诗人",
    "画家",
    "书法家",
    "作者",
    "主持修建",
)
SERVICE_TERMS = ("开放时间", "票价", "预约", "闭馆", "临时封闭", "公告", "讲解服务", "交通")

QUESTION_TERMS = (
    "例题",
    "习题",
    "题目",
    "练习",
    "选择题",
    "填空题",
    "解答题",
    "真题",
    "试卷",
    "错题",
)
# 标题带这些词时，即使正文提到「例题」也应归为知识点，避免「易错点」被误判成题目。
KNOWLEDGE_POINT_TERMS = (
    "知识点",
    "考点",
    "概念",
    "定义",
    "公式",
    "定理",
    "性质",
    "方法",
    "总结",
    "归纳",
    "易错",
    "注意事项",
    "辨析",
)


def _match(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def _title_is_artwork(title: str) -> bool:
    """标题本身以作品体裁词收尾时，直接判为展品。"""
    stripped = title.strip().rstrip("·0123456789 ")
    return len(stripped) >= 3 and stripped.endswith(ARTWORK_SUFFIXES)


def infer_unit_type(text: str, purpose: str, title: str = "") -> str:
    """判断知识单元类型。

    标题优先：标题是人工或教材给出的结构信号，正文里的词常常只是顺带提到。
    """
    head = text[:400]
    if purpose == "education_tutoring":
        if _match(title, KNOWLEDGE_POINT_TERMS):
            return "knowledge_point"
        if _match(title, QUESTION_TERMS) or _match(head, QUESTION_TERMS):
            return "question"
        return "knowledge_point"
    if purpose == "tourism_guide":
        # 展览资料里“人物”“场景”常作为描述词出现，先判断服务信息和展品，再判断人物。
        if _match(title, SERVICE_TERMS) or _match(head, SERVICE_TERMS):
            return "service_note"
        if (
            _match(title, ARTIFACT_TERMS)
            or _match(head, ARTIFACT_TERMS)
            or _title_is_artwork(title)
        ):
            return "artifact"
        if _match(title, PERSON_TERMS) or _match(head, PERSON_TERMS):
            return "person"
        return "narrative"
    return "section"
