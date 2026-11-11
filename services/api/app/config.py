from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "知识加工台 API"
    app_env: str = "development"
    api_prefix: str = "/api/v1"
    database_url: str = "sqlite:///./data/app.db"
    data_dir: Path = Path("./data")
    cors_origins: str = "http://localhost:5173"
    max_upload_mb: int = 100

    weknora_base_url: str = ""
    weknora_api_key: str = ""
    weknora_default_kb_id: str = ""
    weknora_mock_mode: bool = True
    # 撤销交付要删目标库里的内容。不同版本路径不一样，部署时对着自己的版本核一次。
    weknora_delete_path: str = "/api/v1/knowledge-bases/{kb_id}/knowledge/{knowledge_id}"
    # 交付文档的渲染模板。默认 generic 保持通用形态；下游 Agent 有自己的语料规范时
    # 切到 lban_k3，交付层按该规范重组文档（见 services/delivery_templates.py）。
    # 识别不了结构会安全退回 generic，绝不伪造字段或改写单元正文。
    delivery_template: str = "generic"

    # OpenAI 兼容的大模型接口。不配置时处理管线自动退回确定性规则，功能仍完整可用。
    llm_enabled: bool = False
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 60.0
    # 单次请求带多少个片段：太少浪费调用，太多模型容易漏项。
    llm_units_per_call: int = 6
    # 单批次最多交给模型处理的片段数，防止误传大目录烧掉额度。
    llm_max_units: int = 120
    llm_temperature: float = 0.2

    # 视觉模型（OpenAI 兼容的多模态 chat/completions）。用于看懂学科示意图：
    # 几何图、受力图、实验装置这类「图里话不多」的资料，OCR 只能捞出零星标注，
    # 视觉模型给的是整图的结构化描述。描述是模型生成的，只进待确认附注，
    # 绝不混进可交付正文 —— 「正文永不改写」这条线不能破。
    # 不单独配置时回落到 LLM_*（如果那个模型本身支持图片输入）。
    vision_enabled: bool = False
    vision_base_url: str = ""
    vision_api_key: str = ""
    vision_model: str = ""
    vision_timeout_seconds: float = 90.0
    # 送进模型前把图片等比缩到这个边长内。视觉模型的 token 成本按像素走，
    # 本机显卡更是直接换算成等待时间；1600 对试卷插图足够看清辅助线与标注。
    vision_max_side: int = 1600

    # 「加工在本机、成果才上云」：数据团队各自部署 OCR 与视觉模型，
    # 只有加工好的正文与属性上行。打开 LOCAL_ONLY 后，任何指向公网地址的
    # 调用口（云端 OCR、视觉模型、大模型）一律不发请求，能力接口如实标注，
    # 而不是悄悄替换成云端——成本与「原件不出内网」两条约束同时守住。
    # 判定见 app/services/egress.py：回环、内网网段、容器服务名都算本地。
    local_only: bool = False

    # 后台任务队列。默认异步：POST /process 立即返回，由进程内 worker 取任务执行，
    # 网页关掉、请求断开都不影响处理继续跑完。
    # JOB_INLINE=true 时退化为同步执行（测试和小脚本用，行为等同改造前）。
    job_inline: bool = False
    # worker 线程数。大模型调用是主要耗时，默认 1 个避免把额度打满。
    job_workers: int = 1
    job_max_attempts: int = 3
    job_retry_backoff_seconds: float = 5.0
    # worker 崩溃后，running 状态超过这个时长就认为租约失效，任务放回队列。
    job_lock_timeout_seconds: int = 600
    job_poll_seconds: float = 1.0

    # 周期数据源。到期时间存在库里（source_feeds.next_sync_at），调度线程只负责
    # 把到期的排进队列 —— 进程重启后错过的周期会被补上，不依赖内存定时器。
    source_scheduler_enabled: bool = True
    # 检查到期数据源的间隔。30 秒对"每天一次"的周期足够细，也不至于空转太频繁。
    source_tick_seconds: float = 30.0

    # 图片与扫描件识别。PaddleOCR 装在可选依赖 [ocr] 里，没装时如实报告「未安装」，
    # 不会把图片伪造成「已处理」。开关只是允许关掉，实现能力仍取决于依赖是否安装。
    ocr_enabled: bool = True
    ocr_lang: str = "ch"
    # PDF 文字抽取引擎（针对「有文字层」的 PDF，与扫描件 OCR 是两回事）：
    #   pypdf        —— 默认。直接用 pypdf 抽文字层，最稳、零额外依赖；
    #   pdf_inspector —— Firecrawl 的 Rust 库，额外还原标题层级、表格、多栏阅读顺序，
    #                   并用 needs_ocr 标记「文字层读不全」的页（CID 乱码、编码缺失）。
    # 默认 pypdf 是为了不惊动既有管线；pdf_inspector 在中文教材/展陈表格上更准，
    # 验证通过后可切默认。扫描件（无文字层）两种引擎都会转交 OCR，不受此开关影响。
    pdf_extractor: str = "pypdf"
    # 识别引擎：
    #   local_first —— 本地 PaddleOCR 先跑，识别效果不足的页才按页升级到云端（默认）；
    #   auto        —— 云端已配置就整份走云端，不可用再退回本地；
    #   paddle      —— 只用本地，绝不联网；
    #   unlimited   —— 只用云端（凭据缺失时如实报错，不偷偷换引擎）。
    # 云端引擎能还原公式与表格、跨页合并段落，代价是数据出内网、按页计费。
    ocr_engine: str = "local_first"
    # local_first 的升级判据：一页识别出来的字数低于该值，或平均置信度低于
    # ocr_escalate_confidence，才把这一页单独送去云端重识别。
    # 只补短板，不整份重跑——按页计费的模式下这是最直接的省钱方式。
    ocr_escalate_min_chars: int = 80
    ocr_escalate_confidence: float = 0.72
    # 百度智能云「文档解析（Unlimited-OCR）」凭据。两个都为空时视为未配置，
    # 能力接口如实报告「未配置云端识别」，绝不假装可用。
    baidu_ocr_api_key: str = ""
    baidu_ocr_secret_key: str = ""
    baidu_ocr_base_url: str = "https://aip.baidubce.com"
    # 提交与查询都是异步任务接口，官方建议 5–10 秒轮询一次。
    baidu_ocr_poll_seconds: float = 5.0
    # 单份文件最长等多久。500 页的扫描件在官方侧也要几分钟，给足余量。
    baidu_ocr_max_wait_seconds: int = 900
    baidu_ocr_timeout_seconds: float = 60.0
    # 同一份文件（按内容 sha256）重复处理时复用上次结果，避免重复计费。
    baidu_ocr_cache: bool = True
    # 教材翻拍页常有防伪水印，擦除会改变原图，默认关掉让结果更接近原文。
    baidu_ocr_erase_watermark: bool = False
    # Unlimited-OCR 2 后端选择：
    #   cloud —— 默认。调用百度智能云端文档解析（按页计费、数据出内网）。
    #   local —— 指向团队自托管的 Unlimited-OCR 2 服务（与云端同一套模型权重，
    #            免费、不出内网，但需要一台带 NVIDIA 显卡的服务器跑模型）。
    # 自托管服务来自 unlimited-ocr2-webui 这类部署包，详见 docs/local-unlimited-ocr.html。
    # 它走的是和云端一模一样的模型，只是推理在自己机房里完成。
    unlimited_ocr_backend: str = "cloud"
    # 自托管 Unlimited-OCR 2 服务的基地址（例如 http://192.168.1.10:7860）。
    # 空字符串表示没配；配了且 UNLIMITED_OCR_BACKEND=local 才生效。
    local_unlimited_ocr_base_url: str = ""
    # 若自托管服务前面挂了 Basic Auth（Caddy 等），填用户名与密码；不填则不鉴权。
    local_unlimited_ocr_user: str = "admin"
    local_unlimited_ocr_api_key: str = ""
    local_unlimited_ocr_poll_seconds: float = 3.0
    local_unlimited_ocr_timeout_seconds: float = 120.0
    # 单份文件最多等多久（本地 GPU 推理比云端慢，给足余量）。
    local_unlimited_ocr_max_wait_seconds: int = 1800
    # 低于这个置信度的识别行直接丢弃：错字比没有更危险，会污染交付给 Agent 的正文。
    ocr_min_confidence: float = 0.5
    # 扫描件渲染精度。200 DPI 对小字号教材正文足够，再高只是变慢。
    ocr_pdf_dpi: int = 200
    # 单份 PDF 最多 OCR 多少页，防止几百页扫描件把队列钉死。
    ocr_max_pages: int = 40

    # 音频与视频的语音转写（faster-whisper，进程内推理）。放在可选依赖 [asr] 里，
    # 没装时如实报告「未安装」，不会把音频伪造成「已处理」。
    asr_enabled: bool = True
    # 模型规格。small 约 460MB、medium 约 1.5GB，中文讲解词 medium 明显更准但慢 2–3 倍。
    # 也可以直接填本地模型目录，内网部署时不用联网下载。
    asr_model: str = "small"
    # 空字符串表示自动识别语种。产品主要场景是中文讲解与课堂，默认锁定 zh，
    # 避免短视频里的人声过短时被误判成日文、韩文。
    asr_language: str = "zh"
    asr_device: str = "cpu"
    asr_compute_type: str = "int8"
    asr_beam_size: int = 5
    # Silero VAD：跳过静音段。讲解视频里静音常占一半时长，不跳就是白烧 CPU。
    asr_vad_filter: bool = True
    # 低于该置信度的句子直接丢弃：听错的字比没有更危险，会被 Agent 当原文引用。
    asr_min_confidence: float = 0.35
    # 单份音视频最多转写多少秒，防止两小时的会议录音把队列钉死。
    asr_max_seconds: int = 5400
    # 转写提示词里额外补的专有名词（逗号分隔），例如展品名、朝代、专业术语。
    # 批次上的分类属性会自动加入，这里只补属性里没有的词。
    asr_vocabulary: str = ""

    # 视频关键帧：按画面变化抽取画面文字。需要同一套可选依赖（PyAV）。
    video_keyframes_enabled: bool = True
    video_keyframe_max: int = 24
    # 相邻帧缩略图平均灰度差超过该比例，判为画面变化（0–1）。
    video_keyframe_threshold: float = 0.12
    # 两个关键帧之间的最短间隔，避免翻页动画连出七八张同一页。
    video_keyframe_min_gap_seconds: float = 2.0
    video_sample_seconds: float = 1.0
    # 只分析视频前多少秒的画面，长视频后面的画面留给下一轮处理。
    video_max_seconds: int = 1800

    session_cookie_name: str = "kh_session"
    session_ttl_hours: int = 24 * 7
    cookie_secure: bool = False
    demo_login_enabled: bool = True
    bootstrap_workspace_name: str = "示范工作区"
    bootstrap_email: str = "admin@zhishi.local"
    bootstrap_password: str = "zhishi-2026"
    bootstrap_user_name: str = "管理员"

    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
