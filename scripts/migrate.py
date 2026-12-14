# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 DocVault Contributors
# Author: Amyson Wu
"""启动前迁移守卫：一条命令同时覆盖新库与已有库。

- 全新数据库（没有 users 表）：alembic upgrade head，按迁移链建全部表
- 已有数据库（有 users 表但没有 alembic_version）：alembic stamp head，
  把当前状态标记为 baseline，之后随版本正常 upgrade
- 已在迁移链上：alembic upgrade head 增量升级

镜像入口先跑本脚本再起 uvicorn；手动执行：python scripts/migrate.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import inspect, text  # noqa: E402

from app.db import engine  # noqa: E402


def main() -> None:
    cfg = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    insp = inspect(engine)
    has_schema = insp.has_table("users")
    with engine.connect() as conn:
        has_version = conn.execute(text(
            "SELECT COUNT(*) FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'alembic_version'"
        )).scalar() > 0

    if not has_version and has_schema:
        # 已有部署的存量库：对齐 baseline，不动任何数据
        command.stamp(cfg, "head")
        print("migrate: 存量库已 stamp 到 baseline")
    else:
        command.upgrade(cfg, "head")
        print("migrate: schema 已升级到 head")


if __name__ == "__main__":
    main()
