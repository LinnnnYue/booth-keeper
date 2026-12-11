#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""merge_downloads — 把下载目录里已存在的批次并入 BOOTH 库，并清空源目录。

用途（主上 2026-12-12 场景）
--------------------------
朋友发来一批百度网盘链接，下载后按「ID + 商品名」成目录。若库里已经有同 ID
目录，旧版 BoothKeeper 只报「已存在」，源目录原封不动 ——
`G:\\BaiduNetdiskDownload` 下于是堆着几十个与库内同名的 zip。

本脚本按 7 位 ID 配对（不靠目录名相似度），逐项走 merge_util 的判定：
  体积/指纹 → 版本号 → 修改时间 → 体积大小
胜者留库内，重复/败者随源目录整体送回收站。

用法
----
    # 预演（不搬不清，只看会做什么）
    python archive/scripts/merge_downloads.py --dry-run

    # 真跑（默认源目录 G:\\BaiduNetdiskDownload，库根读 ~/.boothkeeper.json）
    python archive/scripts/merge_downloads.py --apply

    # 只处理某个 ID
    python archive/scripts/merge_downloads.py --apply --id 7809905

    # 指定路径
    python archive/scripts/merge_downloads.py --apply --src "G:\\BaiduNetdiskDownload" --root "G:\\Lin_File\\BOOTH"
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import merge_util as mu  # noqa: E402

ID_RE = re.compile(r"(?<!\d)(\d{7})(?!\d)")
CONFIG = Path.home() / ".boothkeeper.json"


def load_root() -> Path:
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        r = cfg.get("booth_root")
        if r:
            return Path(r)
    except Exception:
        pass
    return Path(r"G:\Lin_File\BOOTH")


def find_library_dir(root: Path, iid: str) -> Path | None:
    """按 ID 在库内找 `{iid}_*` 目录，返回首个命中。"""
    try:
        for d in root.rglob(f"{iid}_*"):
            if d.is_dir():
                return d
    except OSError:
        return None
    return None


def purge(p: Path) -> bool:
    """整体送回收站；失败回退永久删除。"""
    try:
        from send2trash import send2trash
        send2trash(str(p))
        return True
    except Exception:
        import shutil
        try:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            return True
        except Exception as e:
            print(f"  ! 清理失败 {p.name}: {e}")
            return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=r"G:\BaiduNetdiskDownload")
    ap.add_argument("--root", default="")
    ap.add_argument("--id", default="", help="只处理指定 7 位 ID")
    ap.add_argument("--apply", action="store_true", help="真跑（默认预演）")
    ap.add_argument("--all", action="store_true",
                    help="连库里没有对应目录的项也列出（不处理）")
    args = ap.parse_args()

    apply = args.apply
    dry = not apply
    src_root = Path(args.src)
    lib_root = Path(args.root) if args.root else load_root()

    if not src_root.is_dir():
        print(f"源目录不存在：{src_root}")
        return 2
    if not lib_root.is_dir():
        print(f"库根不存在：{lib_root}")
        return 2

    print(f"源目录：{src_root}")
    print(f"库  根：{lib_root}")
    print(f"模  式：{'真跑' if apply else '预演（不搬不清）'}")
    print("-" * 78)

    hit = miss = skipped = 0
    for d in sorted(src_root.iterdir(), key=lambda p: p.name):
        if not d.is_dir():
            continue
        m = ID_RE.search(d.name)
        if not m:
            continue
        iid = m.group(1)
        if args.id and iid != args.id:
            continue
        dest = find_library_dir(lib_root, iid)
        if dest is None:
            miss += 1
            if args.all:
                print(f"[跳过] {d.name} → 库内无 {iid}_* 目录")
            continue
        if dest.resolve() == d.resolve():
            skipped += 1
            continue

        r = mu.merge_path(dest, d, dry_run=dry)
        if r.get("status") != "ok":
            print(f"[未处理] {d.name} → {r.get('msg')}")
            skipped += 1
            continue

        hit += 1
        purged = False
        if apply and r.get("leftover") and not r.get("errors"):
            purged = purge(d)
        elif apply and r.get("leftover") == 0 and d.is_dir():
            purged = purge(d)

        flag = "" if apply else " (预演)"
        print(f"[合并{flag}] {iid} {d.name}")
        print(f"          → {dest}")
        print(f"          {mu.summarize(r)} | 残留 {r.get('leftover', 0)}"
              + (" | 源已清" if purged else
                 (" | 源有失败项，保留" if r.get("errors") else "")))
        for e in r.get("errors", [])[:3]:
            print(f"          ! {e}")
        for det in r.get("details", []):
            act = det["action"]
            if act in ("update", "move"):
                print(f"            · {act}: {det['name']}  ({det['reason']})")

    print("-" * 78)
    print(f"合计：合并 {hit} 项，库内无对应 {miss} 项，跳过 {skipped} 项")
    if dry:
        print("这是预演。确认无误后加 --apply 真跑。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
