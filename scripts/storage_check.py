# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 DocVault Contributors
# Author: Amyson Wu
"""存储完整性巡检（只读诊断，不做任何修改）

与 scripts/gc_storage.py 的关系：GC 是修复通道，本脚本是诊断通道。
四类问题一次查清，退出码非 0 表示存在问题，可直接接 cron / CI 告警：

1. 缺失对象：清单项块文件不在磁盘；版本引用的整文件不在磁盘
2. 孤儿文件：磁盘上既不在块表、也不被任何版本引用（含 24 小时内的
   崩溃残留，GC 只清超过 24 小时的，这里全部报出）
3. 引用计数漂移：storage_chunks.refcount 与清单项实际引用数不一致
4. --deep：逐块解压 + SHA-256 校验 + 大小比对（防磁盘腐坏静默扩散；
   块多时耗时按块数线性增长，日常巡检可不带，备份前建议带）

用法：python scripts/storage_check.py [--deep]
"""
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import zstandard  # noqa: E402
from sqlalchemy import func  # noqa: E402

from app.config import BLOB_DIR  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import (DocumentVersion, StorageChunk, StorageManifest,  # noqa: E402
                        StorageManifestItem)

DEEP = "--deep" in sys.argv


def blob_path(h: str) -> Path:
    return BLOB_DIR / h[:2] / h[2:4] / h


def main():
    sess = SessionLocal()
    problems = 0

    try:
        live = {h for (h,) in sess.query(DocumentVersion.blob_hash) if h}
        live |= {h for (h,) in sess.query(DocumentVersion.original_blob_hash) if h}

        # ---- 1) 缺失对象 ----
        missing_items = [h for (h,) in sess.query(StorageManifestItem.item_hash).distinct()
                         if not blob_path(h).exists()]
        # 版本引用哈希：office/chunks 是清单哈希，内容按块存在磁盘（无同名文件），
        # 只要清单项齐全即视为存在；raw（或无清单）才要求同名文件在盘
        manifest_kinds = {m.file_hash: m.kind for m in sess.query(StorageManifest)}
        missing_live = [h for h in live
                        if manifest_kinds.get(h, "raw") == "raw" and not blob_path(h).exists()]
        if missing_items:
            problems += len(missing_items)
            print(f"[1a] 缺失块文件: {len(missing_items)} 个 -> {missing_items[:5]}")
        else:
            print("[1a] 缺失块文件: 0")
        if missing_live:
            problems += len(missing_live)
            print(f"[1b] 版本引用的整文件缺失: {len(missing_live)} 个 -> {missing_live[:5]}")
        else:
            print("[1b] 版本引用的整文件缺失: 0")

        # ---- 2) 孤儿文件 ----
        known = {c.hash for c in sess.query(StorageChunk)} | live
        orphans, orphan_bytes = [], 0
        for p in BLOB_DIR.glob("*/*/*"):
            if p.name in known:
                continue
            orphans.append(p.name)
            orphan_bytes += p.stat().st_size
        if orphans:
            problems += len(orphans)
            print(f"[2] 孤儿文件: {len(orphans)} 个 / {orphan_bytes} 字节 -> {orphans[:5]}"
                  f"（可由 scripts/gc_storage.py 清理，24 小时内的属正常窗口）")
        else:
            print("[2] 孤儿文件: 0")

        # ---- 3) 引用计数漂移 ----
        counts = dict(sess.query(StorageManifestItem.item_hash,
                                 func.count(StorageManifestItem.file_hash))
                      .group_by(StorageManifestItem.item_hash).all())
        drift = [(c.hash, c.refcount, counts.get(c.hash, 0))
                 for c in sess.query(StorageChunk)
                 if c.refcount != counts.get(c.hash, 0)]
        if drift:
            problems += len(drift)
            print(f"[3] refcount 漂移: {len(drift)} 个（记录值/实际值） -> "
                  f"{[(h, r, a) for h, r, a in drift[:5]]}")
        else:
            print("[3] refcount 漂移: 0")

        # ---- 4) --deep 逐块校验 ----
        if DEEP:
            dctx = zstandard.ZstdDecompressor()
            bad = []
            for c in sess.query(StorageChunk):
                p = blob_path(c.hash)
                if not p.exists():
                    continue    # [1a] 已报
                raw = manifest_kinds.get(c.hash) == "raw"   # raw 整件：磁盘是原文，非 zstd 帧
                try:
                    if raw:
                        data = p.read_bytes()
                        ok = (hashlib.sha256(data).hexdigest() == c.hash
                              and len(data) == c.size)
                    else:
                        data = dctx.decompress(p.read_bytes())
                        ok = (hashlib.sha256(data).hexdigest() == c.hash
                              and len(data) == c.size)
                    # 边界：同一哈希既被 raw 又被块级清单引用时，磁盘编码取决于
                    # 先落盘方；一种校验失败不立即判坏，两种都失败才算腐坏
                    if not ok and not raw:
                        data = p.read_bytes()
                        ok = (hashlib.sha256(data).hexdigest() == c.hash
                              and len(data) == c.size)
                    if not ok:
                        bad.append(c.hash)
                except Exception:
                    bad.append(c.hash)
            if bad:
                problems += len(bad)
                print(f"[4] 块校验失败（腐坏）: {len(bad)} 个 -> {bad[:5]}")
            else:
                n = sess.query(func.count(StorageChunk.hash)).scalar()
                print(f"[4] 块校验失败: 0（已校验 {n} 个块）")

        # ---- 汇总 ----
        n_manifests = sess.query(func.count(StorageManifest.file_hash)).scalar()
        n_items = sess.query(func.count(StorageManifestItem.file_hash)).scalar()
        n_chunks = sess.query(func.count(StorageChunk.hash)).scalar()
        print()
        print(f"汇总: 清单 {n_manifests} 份 / 清单项 {n_items} 条 / 块 {n_chunks} 个 / "
              f"版本引用哈希 {len(live)} 个")
        print("结论: " + ("存在问题，见上方明细" if problems else "块库完整，未发现异常"))
    finally:
        sess.close()
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
