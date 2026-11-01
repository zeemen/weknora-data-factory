PYTHON := .venv/bin/python
PIP := .venv/bin/pip

.PHONY: install install-api install-web install-ocr install-asr dev-api dev-web test test-api test-web lint lint-all build eval eval-report check-ocr check-asr check-unlimited-ocr backup backup-docker restore up down logs api-shell

install: install-api install-web

install-api:
	python3 -m venv .venv
	$(PIP) install -e "./services/api[dev]"

# 图片与扫描件识别，可选。paddle 全家桶有几百 MB，不需要就别装。
install-ocr:
	$(PIP) install -e "./services/api[ocr]"

# 音频与视频的语音转写与关键帧，可选。首次转写会自动下载 Whisper 模型权重。
install-asr:
	$(PIP) install -e "./services/api[asr]"

# 用真实 PaddleOCR 识别一张样图，确认引擎可用（单元测试里 OCR 是 mock 的）。
check-ocr:
	$(PYTHON) scripts/check_ocr.py

# 用真实 Whisper 转写一段合成语音和合成视频，确认音视频链路可用。
check-asr:
	$(PYTHON) scripts/check_asr.py

# 真实调一次百度 Unlimited-OCR（会消耗免费额度里的 1 页），确认凭据与链路可用。
# 需要先在 .env 里填 BAIDU_OCR_API_KEY / BAIDU_OCR_SECRET_KEY。
check-unlimited-ocr:
	$(PYTHON) scripts/check_unlimited_ocr.py

# 段落级增量演示：同一批资料改一段再同步，看有多少内容是直接沿用的。
# 需要先在另一个终端跑着 make dev-api。
demo-incremental:
	$(PYTHON) scripts/demo_incremental.py

install-web:
	pnpm --dir apps/web install

dev-api:
	$(PYTHON) -m uvicorn app.main:app --app-dir services/api --reload --port 8000

dev-web:
	pnpm --dir apps/web dev

test: test-api test-web

test-api:
	$(PYTHON) -m pytest services/api/tests --basetemp=.pytest-tmp

test-web:
	pnpm --dir apps/web type-check

lint:
	.venv/bin/ruff check services/api

lint-all:
	.venv/bin/ruff check services/api scripts

# 抽取质量评估：跑标注语料，看切分与类型判断的准确率。详见 evals/README.md。
eval:
	$(PYTHON) scripts/eval_extraction.py --details

eval-report:
	$(PYTHON) scripts/eval_extraction.py --report evals/report-rules.md

build:
	pnpm --dir apps/web build

# ---- 容器部署（交给客户的那套） ----

# 首次部署：准备 .env 后一条命令起来。要图片识别再加 API_EXTRAS=ocr。
up:
	test -f .env || cp .env.example .env
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

# 进容器排障：看数据卷里到底有什么、核对配置有没有被读到。
api-shell:
	docker compose exec api sh

# ---- 备份与恢复 ----

# 备份数据库与上传原件到 data/backups/（容器部署用 backup-docker）。
backup:
	$(PYTHON) scripts/backup.py

restore:
	@test -n "$(FILE)" || (echo "用法：make restore FILE=data/backups/zhishi-data-xxx.tar.gz" && exit 1)
	$(PYTHON) scripts/restore.py $(FILE)

# 容器部署下的备份：在容器内做在线快照，再把文件拷出来。
# 容器里没有 .venv，直接用镜像自带的 python 跑同一个脚本。
backup-docker:
	docker compose exec api python /app/scripts/backup.py --out /data/backups
	docker compose exec api sh -c 'ls -t /data/backups/*.tar.gz | head -1 | xargs -I{} cp {} /data/backups/latest.tar.gz'
	docker compose cp api:/data/backups/latest.tar.gz ./zhishi-data-backup.tar.gz
	@echo "已导出：./zhishi-data-backup.tar.gz"
