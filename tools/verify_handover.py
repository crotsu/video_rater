#!/usr/bin/env python3
"""引継ぎの検証プログラム（受入試験A03用）．

VideoRank（旧称 video_rater）のコードを一切使わず，Pythonの標準ライブラリだけで
「動画フォルダ」と「管理DB」の2点から動画と評価の対応を復元できることを確かめる．
仕様は docs/database.md に従う．

使い方：
    python tools/verify_handover.py --videos 動画フォルダ --db DBファイル \
        [--expect 期待値.json] [--edit]
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import unicodedata
from pathlib import Path

SUPPORTED_SCHEMA = "4"


def find_file(folder: Path, relative_path: str) -> Path | None:
    direct = folder / relative_path
    if direct.is_file():
        return direct
    for name in os.listdir(folder):
        if unicodedata.normalize("NFC", name) == relative_path:
            return folder / name
    return None


def load(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT v.video_id, v.relative_path, v.title, v.file_status,"
        " e.score, e.memo, g.name"
        " FROM videos v JOIN evaluations e ON e.video_id = v.video_id"
        " LEFT JOIN genres g ON g.genre_id = e.genre_id"
        " ORDER BY v.video_id").fetchall()
    # genre はジャンルの名前（動画1本に1つ．なければ None）．
    videos = [dict(zip(("video_id", "relative_path", "title", "file_status",
                        "score", "memo", "genre"), r)) for r in rows]
    # タグは動画1本に複数付く．名前の昇順の一覧にする．
    tags: dict[str, list[str]] = {}
    for video_id, name in conn.execute(
            "SELECT vg.video_id, g.name FROM video_tags vg"
            " JOIN tags g ON g.tag_id = vg.tag_id"):
        tags.setdefault(video_id, []).append(name)
    # 名前も同じ構造（動画1本に複数）．
    names: dict[str, list[str]] = {}
    for video_id, name in conn.execute(
            "SELECT vn.video_id, n.name FROM video_names vn"
            " JOIN names n ON n.name_id = vn.name_id"):
        names.setdefault(video_id, []).append(name)
    for v in videos:
        v["tags"] = sorted(tags.get(v["video_id"], []))
        v["names"] = sorted(names.get(v["video_id"], []))
    return videos


def can_play(path: Path) -> bool:
    """冒頭1秒を実際に復号できるかで，再生可能かを確かめる．"""
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
         "-t", "1", "-i", f"file:{path}", "-f", "null", "-"],
        capture_output=True, stdin=subprocess.DEVNULL)
    return result.returncode == 0 and not result.stderr.strip()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--videos", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--expect", type=Path)
    parser.add_argument("--edit", action="store_true",
                        help="評価を1件書き換えて保存し，読み直して確かめる")
    ns = parser.parse_args()
    report: dict = {"ok": False, "problems": []}
    problems: list[str] = report["problems"]

    # 1. スキーマ版を読み取り専用で確かめる．未対応なら何も変更せずに終わる．
    ro = sqlite3.connect(ns.db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        meta = dict(ro.execute("SELECT key, value FROM meta").fetchall())
    finally:
        ro.close()
    report["schema_version"] = meta.get("schema_version")
    if meta.get("schema_version") != SUPPORTED_SCHEMA:
        problems.append("未対応のスキーマ版")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2

    conn = sqlite3.connect(ns.db)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        videos = load(conn)
        report["videos"] = len(videos)

        # 2. 動画IDから相対パスを引き，新しいフォルダを起点にファイルを特定する．
        located = {}
        for v in videos:
            if v["file_status"] != "present":
                continue
            path = find_file(ns.videos, v["relative_path"])
            if path is None:
                problems.append(f"ファイルなし: {v['video_id']}")
            else:
                located[v["video_id"]] = path
        report["located"] = len(located)

        # 3. 旧システムが書き出した期待値と全件照合する．
        if ns.expect:
            expected = json.loads(ns.expect.read_text(encoding="utf-8"))
            key = lambda v: v["video_id"]  # noqa: E731
            fields = ("video_id", "relative_path", "score", "memo", "genre", "tags", "names")
            got = [{f: v[f] for f in fields} for v in sorted(videos, key=key)]
            want = [{f: v[f] for f in fields} for v in sorted(expected, key=key)]
            report["matched"] = got == want
            if got != want:
                problems.append("動画ID・パス・評価が期待値と一致しない")

        # 4. 代表動画を再生（復号）する．
        if located:
            sample_id = sorted(located)[0]
            report["played"] = can_play(located[sample_id])
            if not report["played"]:
                problems.append("代表動画を再生できない")

        # 5. 評価を編集して保存し，接続し直して読めることを確かめる．
        if ns.edit and videos:
            target = videos[0]["video_id"]
            memo = "引継ぎ後に編集\n2行目"
            with conn:
                conn.execute(
                    "UPDATE evaluations SET score = ?, memo = ?,"
                    " updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
                    " WHERE video_id = ?", (42, memo, target))
            conn.close()
            conn = sqlite3.connect(ns.db)
            row = conn.execute(
                "SELECT score, memo FROM evaluations WHERE video_id = ?",
                (target,)).fetchone()
            report["edited"] = row == (42, memo)
            if not report["edited"]:
                problems.append("編集した評価を再読込できない")
    finally:
        conn.close()

    report["ok"] = not problems
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
