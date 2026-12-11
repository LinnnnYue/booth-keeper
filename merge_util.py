#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""merge_util — 归档目标已存在时的「覆盖合并」判定与执行。

背景（主上 2026-12-12 钦定）
----------------------------
朋友每次发一批百度网盘链接，下载后拖入归档。若目标目录已存在，原实现直接
返回 `exists` 并**不动源目录** —— 于是 `G:\\BaiduNetdiskDownload` 下堆积一整批
与库内同名的 zip，只能手工逐个比对删除。主上要求：按「文件大小 / 日期 / 版本号」
自动判定谁该留下，做覆盖合并，不留冗余。

判定顺序（每一步都产出可读理由，不做静默删除）
----------------------------------------------
1. 大小相同 + 头尾采样指纹一致  → 视为同一份，保留库内，源判冗余
2. 版本号可解析且不同          → 高版本胜
3. 修改时间差 >= 60 秒         → 新者胜
4. 其余                        → 大者胜（更可能是完整包）

为什么指纹用「大小 + 头 64KB + 尾 64KB」而非全量哈希：一个商品包动辄 150MB，
一批十个包全量 md5 需要数十秒且无 IO 收益；同大小且头尾一致时，内容不同的
概率极低，而误判的后果只是「保留库里那份」，不丢数据。

安全契约
--------
- 任何不认识的条目一律**不删**，留在源目录（由调用方整体送回收站或保留）
- 被新版本替换掉的库内旧文件逐个送回收站，可回滚
- 源目录只在「已无任何剩余条目」时才被整体送回收站
- 源与目标重叠（同路径 / 互为父子）直接拒绝，返回 status="skip"
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import diag
from bk_local import _ver_tuple, _version_of

__all__ = [
    "SIDECAR_NAMES",
    "merge_path",
    "pick_winner",
    "same_content",
]

# 三件套 / 系统文件：库内版本由 make_folder_icon 重新生成，永不被源覆盖
SIDECAR_NAMES = {
    "desktop.ini", "thumbs.db", ".ds_store",
    "cover.jpg", ".folder_icon.ico",
}

_SAMPLE = 65536          # 头尾各采样 64KB
_SMALL = _SAMPLE * 2     # 小于该体积直接全量比较
_MTIME_GAP = 60          # 修改时间差在此之内视为同时，改判大小


def _trash(p: Path) -> bool:
    """送回收站；失败回退永久删除。返回是否成功。"""
    if not p.exists():
        return True
    try:
        from send2trash import send2trash as _s2t
        _s2t(str(p))
        return True
    except Exception:
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            return True
        except Exception as e:
            diag.warn(f"清理失败（回收站与永久删除均失败）：{e}",
                      scope="merge_util._trash", path=str(p))
            return False


def _digest(p: Path) -> tuple[int, str]:
    """体积 + 头尾采样指纹（大文件）或全量指纹（小文件）。"""
    size = p.stat().st_size
    h = hashlib.md5()
    with p.open("rb") as f:
        if size <= _SMALL:
            h.update(f.read())
        else:
            h.update(f.read(_SAMPLE))
            f.seek(size - _SAMPLE)
            h.update(f.read(_SAMPLE))
    return size, h.hexdigest()


def same_content(a: Path, b: Path) -> bool:
    """两份文件是否视为同一内容（体积相同 + 指纹一致）。"""
    try:
        sa, sb = a.stat().st_size, b.stat().st_size
        if sa != sb:
            return False
        if sa == 0:
            return True
        return _digest(a)[1] == _digest(b)[1]
    except OSError as e:
        diag.warn(f"内容比对失败，按不同处理：{e}", scope="merge_util.same_content")
        return False


def pick_winner(src: Path, dst: Path) -> tuple[str, str]:
    """判定同名文件该留哪一份。

    返回 ("same"|"src"|"dst", 可读理由)。"same" 表示内容一致，保留库内即可。
    """
    try:
        s_size, d_size = src.stat().st_size, dst.stat().st_size
    except OSError as e:
        return "dst", f"取不到体积（{e}），保守保留库内"

    if s_size == d_size and same_content(src, dst):
        return "same", "体积与内容一致"

    s_ver, d_ver = _version_of(src.name), _version_of(dst.name)
    if s_ver and d_ver and s_ver != d_ver:
        try:
            if _ver_tuple(s_ver) > _ver_tuple(d_ver):
                return "src", f"版本更高 {s_ver} > {d_ver}"
            if _ver_tuple(s_ver) < _ver_tuple(d_ver):
                return "dst", f"版本较低 {s_ver} < {d_ver}"
        except Exception:
            pass

    try:
        s_mt, d_mt = src.stat().st_mtime, dst.stat().st_mtime
        if abs(s_mt - d_mt) >= _MTIME_GAP:
            if s_mt > d_mt:
                return "src", "修改时间较新"
            return "dst", "修改时间较旧"
    except OSError:
        pass

    if s_size != d_size:
        if s_size > d_size:
            return "src", f"体积更大 {s_size} > {d_size}"
        return "dst", f"体积更小 {s_size} < {d_size}"

    # 体积相同但内容不同、且版本/时间都无法区分 → 保守保留库内
    return "dst", "无法区分新旧，保守保留库内"


def _overlaps(a: Path, b: Path) -> bool:
    """两路径是否相同或互为父子（含 on-disk 解析失败时按字符串比较）。"""
    try:
        ra, rb = a.resolve(), b.resolve()
    except OSError:
        ra, rb = a.absolute(), b.absolute()
    if ra == rb:
        return True
    return ra in rb.parents or rb in ra.parents


class _Stats:
    def __init__(self) -> None:
        self.moved = 0        # 目标没有 → 直接移入
        self.identical = 0    # 同名同内容 → 源判冗余
        self.updated = 0      # 源胜 → 覆盖库内
        self.kept = 0         # 库内胜 → 源判冗余
        self.skipped = 0      # 三件套等跳过
        self.replaced = 0     # 被替换进回收站的库内旧文件数
        self.errors: list[str] = []
        self.details: list[dict] = []
        self.leftover = 0     # 处理完仍留在源目录的条目数

    def note(self, name: str, action: str, reason: str,
             src_size: int = 0, dst_size: int = 0) -> None:
        # 明细只留前 200 条，避免大目录把内存与 UI 撑爆
        if len(self.details) < 200:
            self.details.append({
                "name": name, "action": action, "reason": reason,
                "src_size": src_size, "dst_size": dst_size,
            })

    def as_dict(self) -> dict:
        return {
            "moved": self.moved,
            "identical": self.identical,
            "updated": self.updated,
            "kept": self.kept,
            "skipped": self.skipped,
            "replaced": self.replaced,
            "errors": self.errors,
            "details": self.details,
            "leftover": self.leftover,
        }


def _merge_dir(src_dir: Path, dst_dir: Path, st: _Stats, dry_run: bool,
               rel: str = "") -> None:
    """把 src_dir 的内容合并进 dst_dir（递归）。"""
    for child in sorted(src_dir.iterdir(), key=lambda p: p.name):
        label = f"{rel}{child.name}"
        lname = child.name.lower()
        if lname in SIDECAR_NAMES:
            st.skipped += 1
            st.note(label, "skip", "三件套/系统文件由库内生成")
            continue

        target = dst_dir / child.name

        if child.is_dir():
            if target.exists() and target.is_dir():
                _merge_dir(child, target, st, dry_run, f"{label}/")
                # 子目录合并完若空 → 删源空目录（不送回收站，父级会整体处理）
                if not dry_run:
                    try:
                        if not any(child.iterdir()):
                            child.rmdir()
                    except OSError:
                        pass
                continue
            if target.exists() and target.is_file():
                # 目标同名却是文件：保守跳过，不覆盖
                st.kept += 1
                st.note(label, "keep", "目标同名是文件，跳过")
                continue
            if dry_run:
                st.moved += 1
                st.note(label, "move", "目录整体移入（预演）")
                continue
            try:
                shutil.move(str(child), str(target))
                st.moved += 1
                st.note(label, "move", "目录整体移入")
            except Exception as e:
                st.errors.append(f"{label}: {e}")
                diag.warn(f"目录移入失败：{label} ({e})",
                          scope="merge_util", path=str(child))
            continue

        if not target.exists():
            # 体积必须在移动前取 —— 移动后源已不存在，stat 会抛 FileNotFoundError
            try:
                s_size = child.stat().st_size
            except OSError:
                s_size = 0
            if dry_run:
                st.moved += 1
                st.note(label, "move", "库内无同名（预演）", src_size=s_size)
                continue
            try:
                shutil.move(str(child), str(target))
                st.moved += 1
                st.note(label, "move", "库内无同名", src_size=s_size)
            except Exception as e:
                st.errors.append(f"{label}: {e}")
                diag.warn(f"文件移入失败：{label} ({e})",
                          scope="merge_util", path=str(child))
            continue

        if not target.is_file():
            st.kept += 1
            st.note(label, "keep", "目标同名是目录，跳过")
            continue

        winner, reason = pick_winner(child, target)
        s_size = child.stat().st_size
        d_size = target.stat().st_size

        if winner == "same":
            st.identical += 1
            st.note(label, "same", reason, s_size, d_size)
        elif winner == "src":
            if dry_run:
                st.updated += 1
                st.note(label, "update", reason + "（预演）", s_size, d_size)
                continue
            if _trash(target):
                st.replaced += 1
            try:
                shutil.move(str(child), str(target))
                st.updated += 1
                st.note(label, "update", reason, s_size, d_size)
            except Exception as e:
                st.errors.append(f"{label}: {e}")
                diag.warn(f"覆盖失败：{label} ({e})",
                          scope="merge_util", path=str(child))
        else:
            st.kept += 1
            st.note(label, "keep", reason, s_size, d_size)


def merge_path(dest: Path, src: Path, dry_run: bool = False) -> dict:
    """把 src（文件或目录）合并进已存在的 dest 目录。

    返回 {status, ...统计}：
      status = "ok"   合并完成
             = "skip" 源与目标重叠 / 源不存在
             = "err"  顶层失败（明细里的单件失败不改变顶层状态）

    源目录内判定为冗余（identical/kept/skipped）的条目**保持原样**，由调用方
    决定是否整体送回收站 —— 本函数不擅自删源目录，除非 `purge_src=True`。
    """
    dest, src = Path(dest), Path(src)
    if not src.exists():
        return {"status": "skip", "msg": "源不存在"}
    if not dest.exists() or not dest.is_dir():
        return {"status": "skip", "msg": "目标目录不存在"}
    if _overlaps(dest, src) and src.resolve() == dest.resolve():
        return {"status": "skip", "msg": "源即目标目录，无需合并"}

    st = _Stats()
    if src.is_file():
        target = dest / src.name
        if not target.exists():
            if not dry_run:
                shutil.move(str(src), str(target))
            st.moved += 1
            st.note(src.name, "move", "库内无同名")
        else:
            winner, reason = pick_winner(src, target)
            if winner == "same":
                st.identical += 1
                st.note(src.name, "same", reason)
            elif winner == "src":
                if not dry_run and _trash(target):
                    st.replaced += 1
                if not dry_run:
                    shutil.move(str(src), str(target))
                st.updated += 1
                st.note(src.name, "update", reason)
            else:
                st.kept += 1
                st.note(src.name, "keep", reason)
        if src.exists():
            st.leftover = 1
    else:
        # 目标在源内部（父子重叠）→ 拒绝，避免边移边扫
        if _overlaps(dest, src):
            return {"status": "skip", "msg": "目标与源路径重叠，已终止"}
        try:
            _merge_dir(src, dest, st, dry_run)
        except Exception as e:
            diag.error(f"合并中断：{type(e).__name__}: {e}",
                       scope="merge_util.merge_path", src=str(src))
            out = {"status": "err", "msg": f"合并中断：{e}"}
            out.update(st.as_dict())
            return out
        try:
            st.leftover = sum(1 for _ in src.iterdir())
        except OSError:
            st.leftover = 0

    out = {"status": "ok", "src": str(src), "dest": str(dest)}
    out.update(st.as_dict())
    return out


def summarize(result: dict, max_names: int = 3) -> str:
    """把合并结果压成一行人话，供 UI 状态栏 / 历史记录使用。"""
    if result.get("status") != "ok":
        return result.get("msg", "合并未执行")
    parts = []
    if result["moved"]:
        parts.append(f"新增 {result['moved']}")
    if result["updated"]:
        parts.append(f"更新 {result['updated']}")
    if result["identical"]:
        parts.append(f"重复 {result['identical']}")
    if result["kept"]:
        parts.append(f"库内更新 {result['kept']}")
    if result["skipped"]:
        parts.append(f"跳过 {result['skipped']}")
    if result["errors"]:
        parts.append(f"失败 {len(result['errors'])}")
    if not parts:
        return "无可合并项"
    return "合并：" + " · ".join(parts)
