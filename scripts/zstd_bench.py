# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 DocVault Contributors
# Author: Amyson Wu
"""zstd 压缩等级实测：读取 blobs 内真实块（只读），解压后按多等级重压缩对比。

用途：调整 DOCVAULT_ZSTD_LEVEL 前先跑一遍，用自己库里的数据说话。
2026-12 在真实库（docx/xlsx/pptx 部件 + 文本块混合）实测结论：
L9 相对 L3 仅省约 2%（块内容多为已压缩的 zip 部件与图片），
L12 压缩耗时约为 L3 的 20 倍，故默认 level 3 维持不变。
文本占比高的库可自行验证是否值得上调。

用法：python scripts/zstd_bench.py [--blobs PATH] [--levels 1,3,6,9,12]
容器内示例：docker cp 到容器后 python /tmp/zstd_bench.py（默认读 /app/data/blobs）
"""
import argparse
import hashlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import zstandard  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--blobs", default=None, help="blobs 目录（默认取 app 配置）")
    ap.add_argument("--levels", default="1,3,6,9,12")
    args = ap.parse_args()

    if args.blobs:
        blobs = Path(args.blobs)
    else:
        from app.config import BLOB_DIR
        blobs = BLOB_DIR

    contents, raw_files = [], 0
    disk_total = 0
    for p in blobs.rglob("*"):
        if not p.is_file():
            continue
        b = p.read_bytes()
        disk_total += len(b)
        try:
            contents.append(zstandard.ZstdDecompressor().decompress(b))
        except Exception:
            raw_files += 1     # raw 整件（非 zstd 帧），不入基准

    raw_total = sum(len(c) for c in contents)
    print(f"blobs_dir={blobs}")
    print(f"blocks={len(contents)}  raw_whole_files={raw_files}")
    print(f"decompressed_total={raw_total/1048576:.2f}MB  disk_blobs={disk_total/1048576:.2f}MB")
    if not contents:
        return

    levels = [int(x) for x in args.levels.split(",")]
    print()
    print(f"{'level':>5} {'compressed':>12} {'ratio':>7} {'comp_ms':>9} {'dec_ms':>8} {'sha_ok':>7}")
    baseline_size = None
    for lv in levels:
        cctx = zstandard.ZstdCompressor(level=lv)
        dctx = zstandard.ZstdDecompressor()
        t0 = time.perf_counter()
        outs = [cctx.compress(c) for c in contents]
        t1 = time.perf_counter()
        t2 = time.perf_counter()
        ok = sum(1 for src, enc in zip(contents, outs)
                 if hashlib.sha256(dctx.decompress(enc)).digest()
                 == hashlib.sha256(src).digest())
        t3 = time.perf_counter()
        total = sum(len(o) for o in outs)
        if lv == 3:
            baseline_size = total
        gain = (f" (vs L3: {100.0*(baseline_size-total)/baseline_size:+.1f}%)"
                if baseline_size and lv != 3 else "")
        print(f"{lv:>5} {total/1048576:>11.2f}M {raw_total/total:>6.2f}x "
              f"{(t1-t0)*1000:>9.0f} {(t3-t2)*1000:>8.0f} {f'{ok}/{len(contents)}':>7}{gain}")


if __name__ == "__main__":
    main()
