from __future__ import annotations

from typing import Any

KNOWLEDGE_SCOPES = [
    {
        "value": "industry",
        "label": "行业知识",
        "description": "标准、政策、术语和可复用的行业公共资料",
        "visibility": "按版权与授权范围共享",
    },
    {
        "value": "chain",
        "label": "产业知识",
        "description": "按细分产业和业务环节组织的专业知识",
        "visibility": "按产业、订阅或组织授权匹配",
    },
    {
        "value": "enterprise",
        "label": "企业知识",
        "description": "产品、经营和内部资料，默认仅企业可见",
        "visibility": "按企业主体隔离",
    },
]

ENTERPRISES = [
    {"id": "demo-education", "name": "启明教育内容中心", "industry": "education"},
    {"id": "demo-tourism", "name": "知行文旅运营中心", "industry": "tourism"},
    {"id": "demo-enterprise", "name": "示例科技有限公司", "industry": "other"},
]

INDUSTRIES = [
    {
        "code": "education",
        "name": "教育",
        "chains": [
            {"code": "basic-content", "name": "基础教育 · 教材教辅"},
            {"code": "basic-tutoring", "name": "基础教育 · 辅导服务"},
            {"code": "vocational", "name": "职业教育 · 课程资源"},
        ],
    },
    {
        "code": "tourism",
        "name": "文旅",
        "chains": [
            {"code": "scenic-guide", "name": "景区运营 · 导览服务"},
            {"code": "museum-curation", "name": "展馆运营 · 策展讲解"},
            {"code": "destination", "name": "目的地服务 · 文旅产品"},
        ],
    },
    {
        "code": "other",
        "name": "其他行业",
        "chains": [
            {"code": "upstream", "name": "上游 · 原料与研发"},
            {"code": "midstream", "name": "中游 · 产品与服务"},
            {"code": "downstream", "name": "下游 · 销售与交付"},
        ],
    },
]

PURPOSES = [
    {
        "code": "education_tutoring",
        "name": "中学提分辅导",
        "template_name": "中学教材与题库处理",
        "description": "识别教材版本、章节和知识点，整理题目、答案与解析。",
        "features": ["教材结构及公式识别", "知识点与题目关联", "版本冲突检查", "知识属性自动标注"],
    },
    {
        "code": "tourism_guide",
        "name": "景区展馆导览",
        "template_name": "景区与展馆资料处理",
        "description": "识别场馆、点位和展品，整理讲解内容与关联人物、朝代和事件。",
        "features": ["讲解词与展品关联", "多模态资料预处理", "跨主题关系建议", "服务时效标注"],
    },
    {
        "code": "general",
        "name": "通用知识整理",
        "template_name": "通用知识整理",
        "description": "清洗原始资料，切分内容并生成可检索、可追溯的知识单元。",
        "features": ["内容识别与格式清理", "章节结构和标签提取", "重复内容检查", "来源证据保留"],
    },
]

ATTRIBUTE_FIELDS: dict[str, list[dict[str, Any]]] = {
    "education_tutoring": [
        {
            "key": "province",
            "label": "适用省份",
            "options": ["全国", "江苏", "浙江", "北京", "上海", "广东", "山东", "四川"],
            "required": True,
        },
        {
            "key": "grade",
            "label": "年级",
            "hint": "教材也常写「八年级」：初一=七年级、初二=八年级、初三=九年级",
            "options": ["初一", "初二", "初三", "高一", "高二", "高三"],
            "required": True,
        },
        {
            "key": "subject",
            "label": "学科",
            "options": ["语文", "数学", "英语", "物理", "化学", "道德与法治", "历史", "地理", "生物"],
            "required": True,
        },
        {
            "key": "publisher",
            "label": "出版社",
            "options": ["人民教育出版社", "江苏凤凰教育出版社", "北京师范大学出版社", "其他"],
            "required": True,
        },
        {
            "key": "edition",
            "label": "教材版本",
            "options": ["2024 版", "2025 版", "2026 版", "未确定"],
            "required": True,
        },
        {
            "key": "semester",
            "label": "学期",
            "options": ["上册", "下册", "全一册"],
            "required": False,
        },
    ],
    "tourism_guide": [
        {
            "key": "venue_type",
            "label": "场馆类型",
            "options": ["5A 景区", "博物馆", "纪念馆", "艺术馆", "其他展馆"],
            "required": True,
        },
        {
            "key": "venue_name",
            "label": "场馆 / 景区名称",
            "placeholder": "例如：南京博物院",
            "required": True,
        },
        {
            "key": "region",
            "label": "所在地域",
            "options": ["南京", "苏州", "杭州", "北京", "西安", "成都", "其他"],
            "required": True,
        },
        {
            "key": "culture_theme",
            "label": "文化主题",
            "placeholder": "例如：六朝文化、佛教艺术",
            "required": False,
        },
    ],
    "general": [
        {
            "key": "audience",
            "label": "适用对象",
            "options": ["企业员工", "客户", "公众", "内部团队", "其他"],
            "required": False,
        },
        {
            "key": "language",
            "label": "主要内容语言",
            "options": ["中文", "英文", "中英混合", "其他"],
            "required": False,
        },
    ],
}

TEMPLATE_BY_PURPOSE = {purpose["code"]: purpose["template_name"] for purpose in PURPOSES}

REQUIRED_ATTRIBUTE_LABELS = {
    field["key"]: field["label"]
    for fields in ATTRIBUTE_FIELDS.values()
    for field in fields
    if field.get("required")
}


def find_industry(code: str) -> dict[str, Any] | None:
    return next((industry for industry in INDUSTRIES if industry["code"] == code), None)


def find_chain(industry_code: str, chain_code: str) -> dict[str, str] | None:
    industry = find_industry(industry_code)
    if not industry:
        return None
    return next((chain for chain in industry["chains"] if chain["code"] == chain_code), None)


def find_enterprise(enterprise_id: str | None) -> dict[str, Any] | None:
    if not enterprise_id:
        return None
    return next((item for item in ENTERPRISES if item["id"] == enterprise_id), None)


def find_purpose(code: str) -> dict[str, Any] | None:
    return next((purpose for purpose in PURPOSES if purpose["code"] == code), None)
