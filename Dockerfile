# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 DocVault Contributors
# 构建期 pip 源可用 --build-arg PIP_INDEX_URL=<url> 覆盖
FROM python:3.13-slim
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -i ${PIP_INDEX_URL} -r requirements.txt

COPY app ./app
COPY web ./web
COPY alembic ./alembic
COPY alembic.ini .
COPY scripts/migrate.py ./scripts/migrate.py

EXPOSE 8000

# 启动前先做迁移守卫（新库建表 / 存量库 stamp baseline / 已迁移的增量升级），再起服务
CMD ["sh", "-c", "python scripts/migrate.py && python -m uvicorn app.main:app --host 0.0.0.0 --port 8000"]
