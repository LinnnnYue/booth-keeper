#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_merge.py — R26 覆盖合并的判定与执行回归

覆盖主上 2026-12-12 投诉的现场：
  同商品多批次下载后，「库内」与「G:\\BaiduNetdiskDownload」各留一份同名包，
  源目录原封不动 → 手工逐个删。

判定矩阵（pick_winner）与执行矩阵（merge_path）逐条固化：
  1. 同内容        → same  → 库内保留，源判冗余
  2. 源版本更高    → src   → 覆盖库内，旧文件进回收站
  3. 库内版本更高  → dst   → 保留库内
  4. 无版本号、源更新 → src
  5. 无版本号、库内更新 → dst
  6. 目标缺失      → 移入
  7. 三件套        → 跳过，永不覆盖
  8. 子目录        → 递归合并
  9. 源即目标      → skip，绝不动手

全部在 tempfile 内构造，不触碰 BOOTH 资产库。

运行： python tests/test_merge.py [-v]
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import merge_util as mu  # noqa: E402


class WinnerMatrix(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bk_win_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pair(self, sname, sdata, dname, ddata, s_age=0.0, d_age=0.0):
        """造一对同名文件；s_age/d_age 为「距今多少秒」（越大越旧）。"""
        src = self.tmp / "s" / sname
        dst = self.tmp / "d" / dname
        src.parent.mkdir(parents=True, exist_ok=True)
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(sdata)
        dst.write_bytes(ddata)
        now = time.time()
        os.utime(src, (now - s_age, now - s_age))
        os.utime(dst, (now - d_age, now - d_age))
        return src, dst

    def test_same_content_keeps_library(self):
        src, dst = self.pair("a.zip", b"X" * 4096, "a.zip", b"X" * 4096)
        self.assertEqual(mu.pick_winner(src, dst)[0], "same")

    def test_same_size_different_content_is_not_same(self):
        src, dst = self.pair("a.zip", b"A" * 4096, "a.zip", b"B" * 4096)
        self.assertNotEqual(mu.pick_winner(src, dst)[0], "same")

    def test_higher_version_wins(self):
        src, dst = self.pair("pack_v2.1.zip", b"NEW", "pack_v1.9.zip", b"OLD")
        w, why = mu.pick_winner(src, dst)
        self.assertEqual(w, "src", why)
        self.assertIn("2.1", why)

    def test_lower_version_loses(self):
        src, dst = self.pair("pack_v1.0.zip", b"OLD", "pack_v2.0.zip", b"NEW")
        self.assertEqual(mu.pick_winner(src, dst)[0], "dst")

    def test_newer_mtime_wins_without_version(self):
        src, dst = self.pair("plain.zip", b"NEWDATA", "plain.zip", b"OLD",
                             s_age=10, d_age=3600)
        self.assertEqual(mu.pick_winner(src, dst)[0], "src")

    def test_older_mtime_loses_without_version(self):
        src, dst = self.pair("plain.zip", b"NEWDATA", "plain.zip", b"OLD",
                             s_age=3600, d_age=10)
        self.assertEqual(mu.pick_winner(src, dst)[0], "dst")

    def test_bigger_wins_when_same_time(self):
        src, dst = self.pair("x.zip", b"A" * 8192, "x.zip", b"B" * 1024)
        # 同一秒内、同尺寸规则不成立 → 走体积
        w, why = mu.pick_winner(src, dst)
        self.assertEqual(w, "src", why)


class MergeExec(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bk_merge_"))
        self.dest = self.tmp / "lib" / "1234567_商品"
        self.src = self.tmp / "下载" / "1234567_商品"
        self.dest.mkdir(parents=True)
        self.src.mkdir(parents=True)
        # merge_util 内部送回收站一律改为直接删除，测试不污染系统回收站
        p = mock.patch.object(mu, "_trash",
                              lambda p: (shutil.rmtree(p, ignore_errors=True)
                                         if p.is_dir() else p.unlink(missing_ok=True)) or True)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_moves_new_files_and_keeps_duplicates(self):
        (self.dest / "a.zip").write_bytes(b"SAME" * 100)
        (self.src / "a.zip").write_bytes(b"SAME" * 100)
        (self.src / "b.zip").write_bytes(b"ONLY-SRC")
        r = mu.merge_path(self.dest, self.src)
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual(r["identical"], 1, r)
        self.assertEqual(r["moved"], 1, r)
        self.assertTrue((self.dest / "b.zip").exists())
        self.assertTrue((self.src / "a.zip").exists(), "冗余源留给调用方整体清理")
        self.assertEqual(r["leftover"], 1, r)

    def test_updates_when_source_is_newer(self):
        (self.dest / "a.zip").write_bytes(b"OLD")
        (self.src / "a.zip").write_bytes(b"NEW-CONTENT")
        now = time.time()
        os.utime(self.src / "a.zip", (now, now))
        os.utime(self.dest / "a.zip", (now - 7200, now - 7200))
        r = mu.merge_path(self.dest, self.src)
        self.assertEqual(r["updated"], 1, r)
        self.assertEqual((self.dest / "a.zip").read_bytes(), b"NEW-CONTENT")
        self.assertFalse((self.src / "a.zip").exists())

    def test_sidecar_never_overwritten(self):
        (self.dest / "cover.jpg").write_bytes(b"LIB-COVER")
        (self.src / "cover.jpg").write_bytes(b"DL-COVER")
        (self.src / "desktop.ini").write_bytes(b"[ViewState]")
        r = mu.merge_path(self.dest, self.src)
        self.assertEqual(r["skipped"], 2, r)
        self.assertEqual((self.dest / "cover.jpg").read_bytes(), b"LIB-COVER")

    def test_recursive_subdirs(self):
        (self.dest / "bundle").mkdir()
        (self.src / "bundle").mkdir()
        (self.dest / "bundle" / "old.zip").write_bytes(b"OLD")
        (self.src / "bundle" / "new.zip").write_bytes(b"NEW")
        r = mu.merge_path(self.dest, self.src)
        self.assertEqual(r["status"], "ok", r)
        self.assertTrue((self.dest / "bundle" / "new.zip").exists())
        self.assertTrue((self.dest / "bundle" / "old.zip").exists())
        self.assertFalse((self.src / "bundle").exists(), "合并完的空源子目录应清掉")

    def test_same_path_is_skipped(self):
        r = mu.merge_path(self.dest, self.dest)
        self.assertEqual(r["status"], "skip", r)
        self.assertTrue((self.dest).exists())

    def test_missing_src_is_skipped(self):
        r = mu.merge_path(self.dest, self.tmp / "不存在")
        self.assertEqual(r["status"], "skip", r)

    def test_dry_run_touches_nothing(self):
        (self.dest / "a.zip").write_bytes(b"OLD")
        (self.src / "a.zip").write_bytes(b"NEW")
        (self.src / "b.zip").write_bytes(b"B")
        r = mu.merge_path(self.dest, self.src, dry_run=True)
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual((self.dest / "a.zip").read_bytes(), b"OLD")
        self.assertFalse((self.dest / "b.zip").exists())
        self.assertTrue((self.src / "a.zip").exists())

    def test_source_file_merge(self):
        (self.dest / "a.zip").write_bytes(b"OLD")
        single = self.tmp / "a.zip"
        single.write_bytes(b"NEW-CONTENT")
        now = time.time()
        os.utime(single, (now, now))
        os.utime(self.dest / "a.zip", (now - 7200, now - 7200))
        r = mu.merge_path(self.dest, single)
        self.assertEqual(r["updated"], 1, r)
        self.assertFalse(single.exists())


class Summary(unittest.TestCase):
    def test_summarize_reads_like_chinese(self):
        r = {"status": "ok", "moved": 2, "updated": 1, "identical": 5,
             "kept": 0, "skipped": 0, "errors": []}
        s = mu.summarize(r)
        self.assertIn("新增 2", s)
        self.assertIn("更新 1", s)
        self.assertIn("重复 5", s)

    def test_summarize_skip(self):
        self.assertEqual(mu.summarize({"status": "skip", "msg": "源不存在"}), "源不存在")


if __name__ == "__main__":
    unittest.main(verbosity=2)
