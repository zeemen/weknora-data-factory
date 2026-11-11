# 知识加工台

基于腾讯 WeKnora 的 AI 知识数据加工台。产品不重复建设知识库、索引和检索能力，而是帮助普通用户把原始资料加工成结构清晰、分类准确、来源可追溯，并能导入 WeKnora 供 AI Agent 使用的知识数据。

产品需求见 [AI知识数据加工台_PRD_V2.0.md](./AI知识数据加工台_PRD_V2.0.md)，中台与 AI Agent 产品的连接架构见 [docs/agent-integration-architecture.svg](./docs/agent-integration-architecture.svg)。

## 当前里程碑

当前代码完成第一个可运行的纵向切片：

- 账号注册、登录与工作区（租户）隔离：一个工作区内的资料、知识单元、问题、关系和交付记录彼此不可见。
- 成员邀请与角色权限：管理员 / 编辑 / 审核 / 只读四种角色，邀请走一次性链接；批次创建人、问题确认人、交付发起人都留痕。
- 选择行业知识、产业知识或企业知识。
- 设置行业、产业环节、企业主体、用途和适用范围。
- 上传 PDF、DOCX、XLSX、PPTX、Markdown、TXT、CSV、JSON，以及图片和音视频文件。
- 有文字层的 PDF 先用 **pdf-inspector** 抽取结构化 Markdown：保留标题层级、表格与多栏版面，并逐页判断哪些页需要 OCR（扫描页、水印页、无文字层页）；原文绝不改写，只把需要识别的页交给下方 OCR 引擎。
- 图片和扫描件走 PaddleOCR 识别：识别结果按句读与行间距还原成段落，低置信度行直接丢弃，识别质量偏低会自动开一条待确认项；扫描版 PDF 只对没有文字层的页面做识别，已有文字层的页面保持原样。
- 配置百度智能云凭据后，扫描件与图片改走 **Unlimited-OCR 2**：公式还原成 LaTeX、表格还原成 Markdown、跨页段落自动合并，标题层级直接进入切分；同一个文件只提交一次、只送没有文字层的页，并按内容哈希缓存结果避免重复计费；云端失败自动回退本地 PaddleOCR。
- 可选配置**视觉模型**看懂学科示意图：几何图、受力图、实验装置图这类「图里话不多」的资料，OCR 只能捞出零星标注，视觉模型给出整图的结构化描述（含 LaTeX 公式与文字标注）。描述是模型生成的，只作为待确认附注展示，需要人工核对，绝不混进可交付正文；捞不出文字的纯图形图会成为「画面理解」单元并自动开一条待确认项。
- 音频与视频走 Whisper（faster-whisper）：音轨转成带时间点的讲解词，视频再按画面变化抽关键帧识别画面上的文字；每段都记下自己在录音第几秒，低置信度片段自动进入待确认。
- 转写前先用批次属性与画面上的展品名组成领域提示词，纠正「缠枝莲纹 → 缠织莲文」这类同音字错误；讲不清的录音不会被伪装成准确内容。
- 对可解析文档提取知识单元，保留来源位置和处理置信度。
- 切分兼容真实资料的常见形态：Markdown 标题、教材与 PDF 里「一、二、」中文序号小节、无标题的篇名并列，以及 PDF 转出的页眉页脚（自动跳过，不会建成知识单元）。
- 可选接入大模型：判断片段类型、改写标题、生成摘要与主题实体，并在片段之间发现带原文证据的关系；未配置模型时自动退回规则抽取，功能不受影响。
- 检查缺失分类、短片段、解析失败等质量问题；模型也会提交自己发现的问题，一律进入待确认队列。
- 文旅资料基于共同朝代、文化主题生成带原文证据的关系建议。
- 在批次详情中确认问题、采用或驳回知识关系。
- 通过 WeKnora 适配层完成交付；本地默认启用可追踪的演示模式。
- 交付可以撤销：撤掉目标知识库里的那次导入，批次回到「可交付」，改完能重新导入。
- 周期数据源：把一个目录（共享盘/NAS 同步目录）或一份远程清单挂成数据源，按天/周自动检查；按内容指纹比对，只把新增和改过的资料建成本次增量批次，源里消失的只标记不删知识。
- 段落级增量：一份资料只改了一段时，只重新处理改动的小节，未变的段落直接沿用上一轮确认过的知识片段（不重跑切分，也不重花大模型调用）；被新版本顶掉的旧片段标记为「已被取代」，交付时自动排除，但仍留在原批次里可查。
- 浏览数据任务、数据资产、数据源和交付记录。
- 处理走后台任务队列：发起后立即返回，任务由进程内 worker 取走执行，页面显示阶段与进度；失败按退避自动重试，进程崩溃后任务会自动回收重排。
- 带标注语料的抽取质量评估（[`evals/`](./evals/README.md)）：11 份教育、文旅、企业语料，可重复测量切分召回、类型准确率与关系命中。

当前仍是开发版。详见 [当前限制](#当前限制)。

界面截图见 [`docs/screenshots/`](./docs/screenshots/)。

## 技术结构

```text
apps/web                 React 19 + TypeScript + Vite + Tailwind CSS
services/api             FastAPI + SQLAlchemy + SQLite/PostgreSQL
  app/api                HTTP API
  app/services           解析、分类、知识单元、大模型增强和质量处理
  app/integrations       WeKnora 适配层、OpenAI 兼容的大模型客户端
data/                    本地原始资料和 SQLite 数据库
```

前端不直接访问 WeKnora，也不持有 WeKnora 凭证。后端通过适配层调用其官方 API。

### 职责边界

| 组件 | 负责 |
| --- | --- |
| 知识加工台 | 原始资料、处理任务、业务分类、知识单元、知识关系、质量问题和交付映射 |
| WeKnora | 知识库、文档解析与索引、Chunk、向量、检索、问答和 Agent |
| 自研数据库 | 不保存 Chunk 和向量，只保存加工过程及 WeKnora 外部 ID 映射 |

## 本地启动

环境要求：

- Node.js 22+
- pnpm 10+
- Python 3.12+

```bash
cp .env.example .env
make install
```

终端一：

```bash
make dev-api
```

终端二：

```bash
make dev-web
```

访问：

- Web：<http://localhost:5173>
- API 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health>

首页点击“使用示例资料”可以立即跑通上传、处理、确认和演示交付。

### 用容器部署（交付给客户时用这套）

本地开发用 `make dev-*`；交给客户的是容器，一条命令起来：

```bash
cp .env.example .env          # 改掉 BOOTSTRAP_* 与 DEMO_LOGIN_ENABLED
docker compose up -d --build  # 或 make up
```

- Web 在 `http://<服务器>:8090`，API 在 `:8000`（`/docs` 有接口文档，`/health` 给探针用）。
- 端口用 8090 而不是 8080：WeKnora 自己占 80（前端）和 8080（app），同机部署必然撞车。客户环境没有冲突就改 `<端口>:80` 的左边。
- 数据只有一个卷 `knowledge_data`，挂到容器内 `/data`：SQLite 库、上传原件、OCR 与 ASR 缓存都在里面。换机器就是搬这个卷。
- 默认镜像只装基础依赖：文字资料全功能，图片与音视频会如实显示「当前无法处理」。需要识别就带构建参数重建：

```bash
API_EXTRAS=ocr docker compose up -d --build      # 图片与扫描件
API_EXTRAS=ocr,asr docker compose up -d --build  # 再加语音转写与视频抽帧
```

- `docker-compose.yml` 里写了 `name:`，因为 compose 默认拿目录名当项目名，中文目录名会直接报错起不来。
- web 容器等 api 的健康检查通过才启动，避免前端起来时后端还在建表。

**备份与恢复**（客户数据在自己机器上，试用第一天就该约定）：

```bash
make backup-docker    # 容器部署：在容器内做 SQLite 在线快照，再拷到当前目录
make backup           # 非容器：直接备份 ./data
make restore FILE=data/backups/zhishi-data-20261101-101500.tar.gz
```

备份只打包数据库与上传原件，不含 OCR/ASR 缓存（能重算）；恢复时当前数据会被移到 `.pre-restore-<时间>` 而不删除。

客户侧的一步步操作见 [docs/trial-guide.html](./docs/trial-guide.html)（教育行业试用指南）。

### 安装图片识别（可选）

图片与扫描件的识别依赖 PaddleOCR。它不在默认安装里——paddle 全家桶有几百 MB，
只处理文字资料的用户没必要付这个代价：

```bash
.venv/bin/python -m pip install -e "services/api[ocr]"
```

装完后重启 API 即可，`GET /api/v1/meta/capabilities` 的 `ocr.available` 会变成 `true`，
首页也不再提示“图片识别未启用”。首次识别会联网下载模型权重，之后缓存在
`data/ocr-cache/`。

不装也能正常使用其余全部功能：图片和扫描件会被标记为「当前无法处理」并进入
待确认队列，界面会写明缺少什么，不会伪造识别结果。

想确认引擎真的能用，跑一次自检（会生成一张中文样图并识别）：

```bash
.venv/bin/python scripts/check_ocr.py
```

### 接入云端文档解析（可选）

PaddleOCR 是逐行识别：段落、标题层级、表格和公式都靠事后规则去猜，教材里的
`a² + b² = c²` 出来常常是 `a2 + b2 = c2`，三列表格会变成十几行散字。

[百度智能云「文档解析（Unlimited-OCR 2）」](https://cloud.baidu.com/doc/OCR/s/fmr1p39gb)
直接返回带标题层级的 Markdown、LaTeX 公式与 Markdown 表格，并按 `merge_text`
合并跨页接续的段落。填上凭据即生效，不需要 GPU、不需要额外装包：

```dotenv
OCR_ENGINE=local_first                # 默认：本地先跑，识别不足的页按页升级云端
                                      # auto 优先云端，回退本地；paddle 只用本地；unlimited 只用云端
BAIDU_OCR_API_KEY=你的API_KEY
BAIDU_OCR_SECRET_KEY=你的SECRET_KEY
```

- **谁能用**：图片与扫描件。有文字层的 PDF 仍然走原生抽取 —— 不拿模型输出替换原文。
- **怎么省钱**：默认 `local_first`——本地 PaddleOCR 先识别，字数过少或置信度偏低的页
  才按页升级到云端（`OCR_ESCALATE_MIN_CHARS` / `OCR_ESCALATE_CONFIDENCE` 可调），
  公式页、表格页才花钱，整本教材不重跑。整份提交时 `page_filter` 只送没有文字层的页；
  结果按内容 sha256 落在 `data/ocr-cache/unlimited/`，同一份文件重复处理不再计费。
- **失败怎么办**：云端失败自动回退本地 PaddleOCR，并在待确认项里写明云端失败原因
  （例如额度不足），不会笼统说「图片可能模糊」让人白扫一遍。
- **视频画面不走云端**：一帧一次远程调用，24 帧要等好几分钟，这条路径只支持本地引擎。

用真实接口跑一次（消耗免费额度 1 页）：

```bash
make check-unlimited-ocr
```

**必须知道的代价**：视觉模型输出的是**按版面重新组织过的正文**，不是逐字转录，
极端情况会补字、漏字或把图注并进正文。所以这类片段：

- 单元置信度固定为 72（低于原生文字层的 78），**不伪造逐行置信度**；
- 来源位置写成「第 3 页（云端识别）」，片段上带「云端识别」徽章；
- 数据会离开内网 —— 教材版权页、未公开馆藏档案请把 `OCR_ENGINE` 设为 `paddle`，
  或直接打开 `LOCAL_ONLY=true`（所有公网调用口一律不发请求）。

### 安装语音转写与视频抽帧（可选）

音频与视频的语音转写用 faster-whisper（Whisper 系，CTranslate2 推理），
视频关键帧用 PyAV 解码。两者共用同一个可选依赖：

```bash
.venv/bin/python -m pip install -e "services/api[asr]"
```

- **不需要装 PyTorch**，也不需要在系统里装 ffmpeg 命令行：`av` 自带解码器，mp3 / wav / m4a / flac / ogg / mp4 / mov / mkv 都能直接读。
- 首次转写会下载模型权重（`small` 约 460MB、`medium` 约 1.5GB），之后缓存在 `data/asr-cache/`。
  内网部署可以预置模型目录，把 `ASR_MODEL` 直接指向本地路径；HuggingFace 访问慢时可以设 `HF_ENDPOINT=https://hf-mirror.com`。
- 装完后重启 API，`GET /api/v1/meta/capabilities` 的 `asr.available` 会变成 `true`，首页也不再提示「语音转写未启用」。
- 不装也能用其余全部功能：音频与视频会被标记为「当前无法处理」并进入待确认队列，界面写明缺少什么，不会伪造转写结果。

自检会合成一段中文讲解语音和一段带画面的视频，把语音转写、抽帧、画面识别整条链路真跑一遍：

```bash
make check-asr
```

#### 转写质量是怎么保住的

- **时间轴**：每段都带 `音频 00:12–01:35（语音转写）` 这样的来源位置，交付后能回到原片核对。
- **低置信度必进待确认**：平均置信度低于 0.65 的片段开一条 `low_asr_confidence`，把「可能听错」写在明面上。
- **同音字校正**：把批次属性（场馆名、学科、教材版本）和画面识别到的展品名组成提示词交给模型。
  实测「青花缠枝莲纹瓶」会被听成「青花蝉之联纹瓶」，带上提示词后能纠正回来。
  额外术语可以用 `ASR_VOCABULARY` 补。
- **幻觉与重复过滤**：Whisper 在静音和片尾会吐出「请不吝点赞 订阅转发」这类原文里没有的句子，
  连续重复也会卡带；这两类直接丢弃并计数，不写进知识单元。
- **水印不建单元**：跨帧重复出现的短文本判为台标/固定页脚，只保留一屏内容时不删（那是唯一的知识）。

### 成员与角色

工作区里怎么分工，是这一版新增的能力。角色按“知识生产”的环节切开，而不是按功能开关：

| 角色 | 能做什么 | 不能做什么 |
| --- | --- | --- |
| 管理员 | 全部操作，并管理成员与工作区设置 | — |
| 编辑 | 创建批次、上传资料、发起处理、确认质量问题 | 不能导入知识库 |
| 审核 | 确认质量问题、采用知识关系、导入知识库 | 不能创建批次或上传资料 |
| 只读 | 查看批次、知识内容、成员名单 | 不能改动任何数据 |

这样“谁加工、谁放行”在接口层就是分开的：编辑把资料做成知识，审核才按交付关口。
权限在后端按权限点校验（`batch:write` / `review` / `deliver` / `member:manage`），
前端只是把点不动的按钮换成说明，避免用户点完再看到 403。

邀请成员不需要邮件服务：管理员生成一条 7 天内有效的一次性链接，自行转发。
对方打开 `/invite/<token>` 设置密码即加入。链接可随时撤销，令牌只存 SHA-256 摘要。

### 首次登录

首次启动会自动创建一个示范工作区和管理员账号：

| 账号 | 密码 | 说明 |
| --- | --- | --- |
| `admin@zhishi.local` | `zhishi-2026` | 示范工作区管理员，可用 `BOOTSTRAP_*` 覆盖 |
| 演示账号（登录页按钮） | — | 独立的“演示工作区”，预置两个已处理完成的示例批次 |

演示账号与管理员不在同一个工作区，演示数据不会被真实资料污染。
**上线前必须通过环境变量改掉默认管理员口令，并把演示登录关掉：**

```dotenv
BOOTSTRAP_EMAIL=you@your-domain.com
BOOTSTRAP_PASSWORD=一个足够长的口令
DEMO_LOGIN_ENABLED=false
COOKIE_SECURE=true
```

登录态保存在 HttpOnly Cookie（`kh_session`）里，前端脚本读不到令牌；API 客户端也可以改用
`Authorization: Bearer <token>` 访问，但令牌只能从登录响应的 Cookie 中获得。

### 改过数据表之后

新建的表由 SQLAlchemy 在启动时创建；后加的**列**由 `app/migrations.py` 在启动时补齐并给旧数据回填工作区，所以升级后不需要删库。

如果改动涉及列类型、约束或索引策略，仍需删掉本地库重新生成：

```bash
rm -rf data/app.db data/uploads
```

## 测试与构建

```bash
make test
make build
```

单独执行：

```bash
.venv/bin/python -m pytest services/api/tests --basetemp=.pytest-tmp
pnpm --dir apps/web type-check
pnpm --dir apps/web build
.venv/bin/ruff check services/api
```

抽取质量评估（走真实管线，不需要大模型也能跑）：

```bash
make eval          # 跑标注语料，打印逐条对齐明细
make eval-report   # 写入 evals/report-rules.md
```

评估集的标注格式、指标口径和已知局限见 [`evals/README.md`](./evals/README.md)。

## 配置

复制 `.env.example` 为 `.env`。关键配置：

| 变量 | 说明 |
| --- | --- |
| `DATABASE_URL` | 默认 SQLite；生产可切换 PostgreSQL |
| `DATA_DIR` | 原始资料、处理数据和上传文件目录 |
| `MAX_UPLOAD_MB` | 单个文件大小限制 |
| `WEKNORA_BASE_URL` | WeKnora 服务地址 |
| `WEKNORA_API_KEY` | WeKnora API Key |
| `WEKNORA_DEFAULT_KB_ID` | 默认目标知识库 ID |
| `WEKNORA_MOCK_MODE` | `true` 时不写入真实 WeKnora |
| `WEKNORA_DELETE_PATH` | 撤销交付时的删除接口路径，默认 `/api/v1/knowledge-bases/{kb_id}/knowledge/{knowledge_id}` |
| `DELIVERY_TEMPLATE` | 交付文档的渲染模板：`generic`（默认，通用形态）或 `lban_k3`（按旅伴 Agent 的 K3 语料规范重组）。模板只重组、不改写单元正文，结构识别不了时自动退回 `generic`；中台不声明「已审校」，`metadata.hub_dual_sign` 恒为 `not_performed`。详见 `docs/fuzimiao-demo.html` |
| `SOURCE_SCHEDULER_ENABLED` | 是否启动周期数据源调度线程，默认 `true` |
| `SOURCE_TICK_SECONDS` | 检查到期数据源的间隔，默认 30 秒 |
| `LLM_ENABLED` | 是否启用大模型增强，默认 `false` |
| `LLM_BASE_URL` | OpenAI 兼容接口地址，例如 `https://api.deepseek.com/v1` |
| `LLM_API_KEY` | 模型接口密钥；内网模型可以留空 |
| `LLM_MODEL` | 模型名称，例如 `deepseek-chat` |
| `LLM_UNITS_PER_CALL` | 单次请求带几个知识片段，默认 6 |
| `LLM_MAX_UNITS` | 单批次最多交给模型多少个片段，默认 120 |
| `JOB_INLINE` | `true` 时处理在请求内同步跑完；默认 `false` 走队列 |
| `JOB_WORKERS` | 进程内 worker 线程数，默认 1 |
| `JOB_MAX_ATTEMPTS` | 单个任务最多尝试几次，默认 3 |
| `JOB_RETRY_BACKOFF_SECONDS` | 重试退避基数，实际等待为 5s、10s、20s |
| `JOB_LOCK_TIMEOUT_SECONDS` | 任务租约超时，超过就把 running 任务放回队列，默认 600 |
| `JOB_POLL_SECONDS` | 队列空时的轮询间隔，默认 1 秒 |
| `OCR_ENABLED` | 是否允许使用 OCR，默认 `true`；未安装依赖时不影响其它功能 |
| `OCR_ENGINE` | `local_first` 本地先跑、识别不足的页按页升级云端（默认）；`auto` 优先云端、回退本地；`paddle` 只用本地；`unlimited` 只用云端 |
| `OCR_ESCALATE_MIN_CHARS` / `OCR_ESCALATE_CONFIDENCE` | local_first 的升级判据：一页字数低于前者或平均置信度低于后者才送云端，默认 80 / 0.72 |
| `LOCAL_ONLY` | `true` 时所有指向公网的调用口（云端 OCR / 视觉 / 大模型）一律不发请求，原件不出内网，默认 `false` |
| `OCR_LANG` | 识别语言，默认 `ch`；英文资料可设 `en` |
| `OCR_MIN_CONFIDENCE` | 低于该置信度的识别行直接丢弃，默认 0.5 |
| `OCR_PDF_DPI` | 扫描件渲染精度，默认 200 DPI |
| `OCR_MAX_PAGES` | 单份 PDF 最多识别多少页，默认 40 |
| `PDF_EXTRACTOR` | 有文字层 PDF 的抽取器：`pypdf`（默认，纯文本层）或 `pdf_inspector`（保留标题层级/表格/多栏版面，并标注需 OCR 的页） |
| `UNLIMITED_OCR_BACKEND` | Unlimited-OCR 2 后端：`cloud`（百度智能云，默认）或 `local`（团队自托管，免费且不出内网，详见 `docs/local-unlimited-ocr.html`） |
| `LOCAL_UNLIMITED_OCR_BASE_URL` | 自托管 Unlimited-OCR 2 服务的基址，如 `http://192.168.1.10:7860`；`UNLIMITED_OCR_BACKEND=local` 且非空才生效 |
| `LOCAL_UNLIMITED_OCR_USER` / `LOCAL_UNLIMITED_OCR_API_KEY` | 若自托管服务前置 Basic Auth 才填；不填则不鉴权 |
| `LOCAL_UNLIMITED_OCR_POLL_SECONDS` | 本地任务轮询间隔，默认 3 秒（本地 GPU 比云端慢） |
| `LOCAL_UNLIMITED_OCR_TIMEOUT_SECONDS` | 单次请求超时，默认 120 秒 |
| `LOCAL_UNLIMITED_OCR_MAX_WAIT_SECONDS` | 单份文件最长等待时间，默认 1800 秒 |
| `BAIDU_OCR_API_KEY` / `BAIDU_OCR_SECRET_KEY` | 百度智能云文档解析凭据；两者都填才启用云端引擎 |
| `BAIDU_OCR_BASE_URL` | 接口地址，默认 `https://aip.baidubce.com` |
| `BAIDU_OCR_POLL_SECONDS` | 异步任务轮询间隔，默认 5 秒（官方建议 5–10 秒） |
| `BAIDU_OCR_MAX_WAIT_SECONDS` | 单份文件最长等待时间，默认 900 秒 |
| `BAIDU_OCR_CACHE` | 按内容哈希缓存解析结果，避免重复计费，默认 `true` |
| `BAIDU_OCR_ERASE_WATERMARK` | 是否擦除水印，默认 `false`（擦除会改变原图） |
| `VISION_ENABLED` | 是否启用视觉模型画面理解，默认 `false` |
| `VISION_BASE_URL` / `VISION_MODEL` / `VISION_API_KEY` | 视觉模型接口（OpenAI 兼容、需支持 image_url 输入）；本机 vLLM / Ollama 同样可以，指向 `http://127.0.0.1:8001/v1` 即可；留空时回落 `LLM_*` 配置 |
| `VISION_TIMEOUT_SECONDS` | 单张图片的分析超时，默认 90 秒 |
| `VISION_MAX_SIDE` | 送模型前等比缩到的最大边长，默认 1600（token 成本按像素走） |
| `ASR_ENABLED` | 是否允许语音转写，默认 `true`；未安装依赖时不影响其它功能 |
| `ASR_MODEL` | Whisper 模型规格，默认 `small`；中文讲解词建议 `medium`，也可填本地模型目录 |
| `ASR_LANGUAGE` | 语种，默认 `zh`；留空表示自动识别 |
| `ASR_DEVICE` / `ASR_COMPUTE_TYPE` | 推理设备与精度，默认 `cpu` / `int8` |
| `ASR_VAD_FILTER` | 跳过静音段，默认 `true`；讲解视频里静音常占一半时长 |
| `ASR_MIN_CONFIDENCE` | 低于该置信度的句子直接丢弃，默认 0.35 |
| `ASR_MAX_SECONDS` | 单份音视频最多转写多少秒，默认 5400 |
| `ASR_VOCABULARY` | 额外术语表（逗号分隔），拼进转写提示词纠正同音字 |
| `VIDEO_KEYFRAMES_ENABLED` | 是否读取视频画面上的文字，默认 `true` |
| `VIDEO_KEYFRAME_MAX` | 单段视频最多抽多少帧，默认 24 |
| `VIDEO_KEYFRAME_THRESHOLD` | 画面变化阈值，默认 0.12；调低会抽更多帧 |
| `VIDEO_KEYFRAME_MIN_GAP_SECONDS` | 两个关键帧的最短间隔，默认 2 秒 |
| `VIDEO_MAX_SECONDS` | 只分析视频前多少秒的画面，默认 1800 |
| `BOOTSTRAP_EMAIL` / `BOOTSTRAP_PASSWORD` | 首次启动创建的示范工作区管理员 |
| `SESSION_TTL_HOURS` | 登录会话有效期，默认 168 小时 |
| `COOKIE_SECURE` | HTTPS 部署时设为 `true` |
| `DEMO_LOGIN_ENABLED` | 是否开放登录页的演示账号入口 |

### 切换真实 WeKnora

```dotenv
WEKNORA_BASE_URL=https://your-weknora.example.com
WEKNORA_API_KEY=your-api-key
WEKNORA_DEFAULT_KB_ID=your-kb-id
WEKNORA_MOCK_MODE=false
```

真实适配器调用 WeKnora 官方手动知识接口：

```text
POST /api/v1/knowledge-bases/{knowledge_base_id}/knowledge/manual
```

首次接入前需要在目标 WeKnora 版本上完成接口契约测试。产品不直接修改 WeKnora 数据库。

### 接入大模型（可选）

不接模型也能完整跑通：切分、类型判断、短内容检查和文旅主题关系都由确定性规则完成。
接入模型后，规则仍然先跑一遍，模型只做规则做不好的部分：

```dotenv
LLM_ENABLED=true
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=sk-...
LLM_MODEL=deepseek-chat
```

- 只要接口符合 `POST {LLM_BASE_URL}/chat/completions`，DeepSeek、通义、Kimi、vLLM、Ollama 的 `/v1` 网关都可以直接用。
- 模型只提交**标题、摘要、主题、实体、类型、置信度和问题**，正文永远是原文切片，交付给 Agent 的内容可以逐句回溯到资料。
- 每条关系必须附两端原文证据；证据在原文里找不到就自动降权，人工复核时一眼能看出哪条不够硬。
- 模型从原文推断出的分类属性只写成待确认项，不会自动改批次属性。
- 调用失败、超时或返回的不是 JSON，都只降级到规则结果，并在批次详情里写明原因，不会让整个批次失败。
- 批次详情会显示这批数据的处理引擎（规则抽取 / 大模型增强 · 模型名），`GET /api/v1/meta/capabilities` 供前端说明当前配置。

成本控制：`LLM_UNITS_PER_CALL` 决定一次带几个片段（太少浪费调用，太多容易漏项）；
`LLM_MAX_UNITS` 是单批次上限，超出部分保留规则结果并写入处理说明。

### 处理任务与重试

发起处理只做一件事：把任务写进 `jobs` 表然后返回，接口耗时在毫秒级。真正的处理由进程内 worker 取走执行。

- **不重复执行**：抢任务是一条带 `status='queued'` 条件的 UPDATE，多进程同时抢也只有一方成功。同一批次已有排队或执行中的任务时，再次发起返回 409。
- **失败有退避**：单次失败按 5s、10s、20s 退避重试，超过 `JOB_MAX_ATTEMPTS` 才判死；判死后批次标记为失败并保留原因。
- **崩溃可恢复**：worker 被 kill 后任务会停在 running，超过 `JOB_LOCK_TIMEOUT_SECONDS` 自动放回队列。批次若因此停在「处理中」但已无活跃任务，可以直接再次发起。
- **进度是真的**：解析阶段按文件推进，模型阶段单独上报；界面显示的是任务实际进度，不是装饰动画。

用数据库当队列而不是 Redis/Celery 是有意的：产品要「装起来就能用」，多背一个中间件意味着用户得先运维 Redis 才能处理第一份资料。代价是队列吞吐受数据库写入能力限制，SQLite 下并发处理多批次建议换 PostgreSQL。

### 周期数据源与增量 Diff

「同一批资料每周还要不要重新处理一遍」是这个产品最先会遇到的问题。答案是：不重新处理，只处理变了的部分。

数据源支持两种来源：

| 类型 | 指向 | 适合 |
| --- | --- | --- |
| 文件夹同步 | 服务端可访问的目录（共享盘请先挂载） | 教研组共享盘、NAS 同步目录、策划案归档目录 |
| 远程清单 | 一个文本地址，每行 `文件名<TAB>地址`，`#` 开头为注释 | 供应商/内容方定期更新的资源列表 |

- **按内容指纹比对，不看修改时间**：网盘客户端和 rsync 经常改掉 mtime 但内容一个字没动，按时间判断会让每周都「全量重处理」；反过来也有人原地改错别字却保留原 mtime。只有 sha256 两头都稳。
- **变化才建批次**：新增与修改的文件落进一个新的增量批次并自动入队处理；没有变化就不建批次，但**仍然记一条「没有变化」的同步记录** —— 否则人分不清「没变」和「没跑」。
- **源里消失不等于知识消失**：只在同步记录里标记「消失」，不删知识单元。旧内容可能已经被 Agent 引用，下不下架是人的决定。而且只上报一次，不会让数据源永远显示「有变化」。
- **跳过要说清楚**：不支持的类型、空文件、超过大小限制的，逐条记录原因（试扫阶段就能看到），不做「悄悄少同步几份」。
- **归属模板跟着走**：数据源上的行业、产业环节、用途和分类属性会继承给每个增量批次，否则同步来的资料处理时匹配不到模板、交付时也分不了类。
- **周期靠库里的到期时间**：`source_feeds.next_sync_at` 是唯一的事实来源，调度线程每 `SOURCE_TICK_SECONDS` 秒把到期的排进任务队列。进程重启后错过的周期会被补上，不依赖内存定时器；失败不等一整个周期，一小时后自己再来一次。
- **去重键是数据源**：定时任务和手点的「立即同步」会收敛成同一个任务，不会两份同时比对同一个目录。

### 交付撤销

改完正文重新导入之后，旧版本还留在知识库里，Agent 检索到的是两份互相矛盾的答案 —— 交付可逆，才谈得上「更新」。

- `POST /api/v1/deliveries/{id}/revoke` 调 WeKnora 删除对应内容，成功后写 `revoked_at / revoked_by / revoke_message`，批次回到「可交付」（内容还在，只是目标库里没有了，改完能再导一次）。
- 撤销失败**不做任何美化**：状态与原因如实返回，`revoked_at` 不写，界面显示失败原因，人去 WeKnora 侧人工处理。
- 只有「已完成」的交付能撤销，重复撤销返回 409。删除接口路径随 WeKnora 版本不同，用 `WEKNORA_DELETE_PATH` 配置，部署时对着自己的版本核一次。

## 主要 API

| 方法 | 路径 | 作用 | 鉴权 |
| --- | --- | --- | --- |
| `POST` | `/api/v1/auth/register` | 创建工作区并登录 | 公开 |
| `POST` | `/api/v1/auth/login` | 邮箱口令登录 | 公开 |
| `POST` | `/api/v1/auth/demo` | 进入演示工作区 | 公开 |
| `POST` | `/api/v1/auth/logout` | 注销当前会话 | 需登录 |
| `GET` | `/api/v1/auth/me` | 当前账号与工作区 | 需登录 |
| `GET` | `/api/v1/meta/options` | 知识归属、行业、产业环节和属性选项 | 公开 |
| `GET` | `/api/v1/meta/capabilities` | 当前处理引擎、大模型、OCR、语音转写与视频能力状态 | 公开 |
| `GET` | `/api/v1/members` | 成员列表 | 需登录 |
| `GET` | `/api/v1/members/roles` | 角色与权限说明 | 需登录 |
| `PATCH` | `/api/v1/members/{id}` | 调整成员角色 | 需 `member:manage` |
| `DELETE` | `/api/v1/members/{id}` | 停用成员并清空其会话 | 需 `member:manage` |
| `POST` | `/api/v1/members/invitations` | 生成邀请链接 | 需 `member:manage` |
| `GET` | `/api/v1/members/invitations` | 待接受的邀请 | 需 `member:manage` |
| `DELETE` | `/api/v1/members/invitations/{id}` | 撤销邀请 | 需 `member:manage` |
| `GET` | `/api/v1/invitations/{token}` | 查看邀请内容 | 公开 |
| `POST` | `/api/v1/invitations/{token}/accept` | 接受邀请并登录 | 公开 |
| `POST` | `/api/v1/batches` | 创建处理批次 | 需登录 |
| `POST` | `/api/v1/batches/{id}/assets` | 上传资料 | 需登录 |
| `POST` | `/api/v1/batches/{id}/process` | 发起处理（入队，立即返回） | 需 `batch:write` |
| `GET` | `/api/v1/batches/{id}` | 获取批次、知识单元、问题和关系，含当前任务状态 | 需登录 |
| `GET` | `/api/v1/jobs` | 当前工作区的处理任务列表 | 需登录 |
| `PATCH` | `/api/v1/issues/{id}` | 确认或忽略质量问题 | 需登录 |
| `PATCH` | `/api/v1/relations/{id}` | 采用或驳回知识关系 | 需登录 |
| `POST` | `/api/v1/batches/{id}/deliveries` | 交付到 WeKnora | 需登录 |
| `POST` | `/api/v1/deliveries/{id}/revoke` | 撤销一次交付（从目标知识库撤回） | 需 `deliver` |
| `GET` | `/api/v1/deliveries` | 交付记录 | 需登录 |
| `GET` | `/api/v1/sources` | 数据源列表（含文件数、消失数、批次数） | 需登录 |
| `POST` | `/api/v1/sources` | 新建数据源 | 需 `batch:write` |
| `POST` | `/api/v1/sources/preview` | 试扫：路径能不能读、会读进哪些文件 | 需 `batch:write` |
| `POST` | `/api/v1/sources/{id}/sync` | 立即同步（入队，立即返回） | 需 `batch:write` |
| `PATCH` | `/api/v1/sources/{id}` | 改名、改周期、暂停/恢复 | 需 `batch:write` |
| `DELETE` | `/api/v1/sources/{id}` | 删除数据源（保留已同步的批次与知识） | 需 `batch:write` |
| `GET` | `/api/v1/sources/{id}/runs` | 该数据源的同步记录 | 需登录 |
| `GET` | `/api/v1/sync-runs` | 当前工作区最近的同步记录 | 需登录 |
| `GET` | `/api/v1/units` | Headless 知识资产查询 | 需登录 |
| `GET` | `/api/v1/integrations/weknora/status` | WeKnora 接入状态 | 需登录 |

除 `/auth/*` 与 `/meta/options`、`/health` 外，所有接口都要求登录，并按当前工作区过滤数据；访问其他工作区的批次一律返回 404，不暴露资源是否存在。

## 当前限制

1. 大模型抽取已接入，但提示词只在示例资料和自建资料上验证过；现有标注集是**合成语料**（11 份），真实教材、题库与展陈文案进来后要作为独立留出集重跑，那个数字才算准。
2. 图片与扫描件已接入 PaddleOCR 与云端 Unlimited-OCR 2（可选依赖 / 可选凭据）。仍有限制：云端能还原公式、表格与跨页段落，但正文是按版面重排的结果、不等同逐字转录，且数据出内网、按页计费（百度侧当前限时免费），目前也**没有**与本地逐行结果做交叉校验；本地引擎仍只出纯文本行，不还原表格版面。视觉模型的画面理解同样未经真实教材验证，描述可能漏画错认，所以只作为待确认附注；PDF 内嵌图形暂不做逐图分析。PDF 单份最多识别 40 页；音频单份最多转写 90 分钟、视频只分析前 30 分钟画面，超出部分会跳过并记录原因；推理在 CPU 上串行执行，30 分钟讲解视频大约要十几分钟。
3. 段落级增量已接入，但指纹粒度是「页面内的段落」：整章重排、跨页段落被拆开时仍会重算更多片段。源里消失的资料只标记不下架，需要人手动决定。远程清单要求对方提供文本列表，没有实现 RSS / 网页抓取 / 数据库直连。
4. 一个账号当前只属于一个工作区，多工作区切换与跨组织授权尚未实现；成员只能被停用，不能彻底删除（保留审计痕迹）。
5. 数据库表由 SQLAlchemy 启动时创建，缺失列由启动补丁处理；正式环境需要引入 Alembic 迁移。
6. WeKnora 真实交付适配器已按官方文档实现，但必须以目标部署版本完成契约验证后启用。
7. 任务队列跑在应用进程内，用 `jobs` 表当队列，不依赖 Redis；多副本部署时靠抢锁避免重复执行，但跨进程的并发额度、按工作区限流和任务取消尚未实现。SQLite 在并发写时是单写者，多人同时处理多批次时建议换 PostgreSQL。

## 下一步

1. 把真实教材、题库与展陈文案收进 `evals/corpus/real/` 作为留出集，先在留出集上测大模型模式的准确率，再据此调领域提示词与置信度阈值。
2. OCR 加交叉校验：云端结果与本地逐行结果去标记后比对，差异过大开一条待确认项（现在两者是二选一，没有互相验证）；并把云端的表格块接进交付格式。转写补上说话人分离（多人讲解时目前分不清谁在说），并把 Whisper 推理换成可并行的加速后端。
3. 增量同步下一层：把段落指纹从「页内段落」推到跨页与章节级；源里消失资料的下架流程；数据库直连与网页抓取类数据源。
4. 在真实 WeKnora 实例上完成导入、重解析、删除和升级契约测试（撤销依赖 `WEKNORA_DELETE_PATH` 与实际版本对齐）。
5. 多工作区切换与企业级授权范围。
