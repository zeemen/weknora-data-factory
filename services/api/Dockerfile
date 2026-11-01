# 国内网络直连 Docker Hub 经常握手超时，本机构建可传
# --build-arg BASE_IMAGE=docker.m.daocloud.io/library/python:3.13-slim 走加速源。
ARG BASE_IMAGE=python:3.13-slim
FROM ${BASE_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    PIP_NO_CACHE_DIR=1

# 可选能力（图片识别 / 语音转写）体积大，做成构建参数：
# 默认只装基础依赖；需要时 EXTRAS=ocr、EXTRAS=asr、EXTRAS=ocr,asr。
# 装了没装，/api/v1/meta/capabilities 都会如实报告，不会假装能处理。
ARG EXTRAS=""

# 国内客户构建时若直连 PyPI 不稳，可传
# --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple 换镜像源。
ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PIP_INDEX_URL=$PIP_INDEX_URL

WORKDIR /app

COPY services/api/pyproject.toml ./pyproject.toml
COPY services/api/app ./app
# 备份脚本要能在容器里跑：容器外没有 .venv，客户也不该为此进宿主机翻文件。
COPY scripts/backup.py scripts/restore.py ./scripts/

RUN pip install --upgrade pip \
    && if [ -n "$EXTRAS" ]; then pip install ".[${EXTRAS}]"; else pip install .; fi

RUN mkdir -p /data/uploads

EXPOSE 8000

# 探针只用标准库，不为一个 healthcheck 多装 curl。
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
