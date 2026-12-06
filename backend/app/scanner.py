"""動画フォルダの走査・再走査，欠損検知，再対応付け，ファイル名の変更．

動画原本の内容は読むだけで，移動・削除はしない．名前だけは，利用者が画面で
指示したときに `rename_file` で変える（2026年12月6日に利用者の指示で追加）．
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .db import now_iso

VIDEO_EXTS = {
    ".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi",
    ".wmv", ".flv", ".ts", ".mpg", ".mpeg",
}
_CHUNK = 1 << 20


class FolderUnavailable(Exception):
    """動画フォルダ自体を参照できない．個別ファイルの消失とは区別する．"""


class RelinkError(Exception):
    pass


class TrashError(Exception):
    """動画をゴミ箱へ移せない（利用者に示す文言を持つ）．"""


class RenameError(Exception):
    pass


@dataclass
class ScanResult:
    files: int = 0
    added: int = 0
    unchanged: int = 0
    updated: int = 0
    restored: int = 0
    missing: int = 0
    replaced: int = 0
    removed: int = 0  # 評価が空のまま消えた登録（残す情報がないので削除）
    removed_ids: list = field(default_factory=list)

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("removed_ids")
        return d


def nfc(name: str) -> str:
    return unicodedata.normalize("NFC", name)


def fingerprint(path: Path, size: int) -> str:
    """内容の同一性を確かめるための指紋．

    サイズと，先頭・中央・末尾の各1MiBのSHA-256．全内容のハッシュではない．
    """
    h = hashlib.sha256()
    h.update(str(size).encode())
    with open(path, "rb") as f:
        if size <= 3 * _CHUNK:
            h.update(f.read())
        else:
            for offset in (0, (size - _CHUNK) // 2, size - _CHUNK):
                f.seek(offset)
                h.update(f.read(_CHUNK))
    return "s1:" + h.hexdigest()


def probe(path: Path) -> dict:
    """ffprobeで再生時間と解像度を得る．失敗しても登録は続ける．"""
    info: dict = {"duration": None, "width": None, "height": None}
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "error", "-protocol_whitelist", "file",
                "-select_streams", "v:0",
                "-show_entries",
                "stream=width,height:stream_side_data=rotation:format=duration",
                "-of", "json", "-i", f"file:{path}",
            ],
            capture_output=True, timeout=60, check=True,
            stdin=subprocess.DEVNULL,
        ).stdout
        data = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return info
    try:
        duration = float(data.get("format", {}).get("duration"))
        if duration > 0:
            info["duration"] = duration
    except (TypeError, ValueError):
        pass
    streams = data.get("streams") or []
    if streams:
        s = streams[0]
        w, h = s.get("width"), s.get("height")
        rotation = 0
        for side in s.get("side_data_list") or []:
            try:
                rotation = int(float(side.get("rotation", 0)))
            except (TypeError, ValueError):
                pass
        if abs(rotation) % 180 == 90:
            w, h = h, w
        info["width"], info["height"] = w, h
    return info


def list_videos(video_dir: str | Path) -> dict[str, tuple[str, int, int]]:
    """フォルダ直下の動画．キーはNFCに正規化した名前，値は(実際の名前, サイズ, 更新時刻)．"""
    found: dict[str, tuple[str, int, int]] = {}
    try:
        with os.scandir(video_dir) as it:
            for entry in it:
                name = entry.name
                if name.startswith("."):
                    continue
                if os.path.splitext(name)[1].lower() not in VIDEO_EXTS:
                    continue
                # シンボリックリンクは許可領域外を指し得るので対象にしない．
                if not entry.is_file(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
                found.setdefault(nfc(name), (name, st.st_size, st.st_mtime_ns))
    except OSError as exc:
        raise FolderUnavailable("動画フォルダを参照できません．") from exc
    return found


def resolve_path(video_dir: str | Path, relative_path: str) -> Path | None:
    """DBの相対パスを，動画フォルダ内の実ファイルへ解決する．領域外は返さない．"""
    if not relative_path or Path(relative_path).name != relative_path:
        return None
    try:
        root = Path(video_dir).resolve(strict=True)
    except OSError:
        return None
    candidate = root / relative_path
    if not candidate.exists():
        # 正規化形式（NFC/NFD）だけが異なる名前を探す．
        try:
            names = os.listdir(root)
        except OSError:
            return None
        for name in names:
            if nfc(name) == relative_path:
                candidate = root / name
                break
        else:
            return None
    if candidate.is_symlink() or not candidate.is_file():
        return None
    if candidate.resolve().parent != root:
        return None
    return candidate


def _insert_video(conn: sqlite3.Connection, path: str, actual: str,
                  size: int, mtime: int, fp: str, info: dict, now: str) -> None:
    video_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO videos (video_id, relative_path, title, duration_seconds,"
        " width, height, size_bytes, mtime_ns, content_hash, file_status,"
        " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,'present',?,?)",
        (video_id, path, nfc(Path(actual).stem), info["duration"],
         info["width"], info["height"], size, mtime, fp, now, now),
    )
    conn.execute(
        "INSERT INTO evaluations (video_id, score, memo, updated_at)"
        " VALUES (?, NULL, '', ?)",
        (video_id, now),
    )


def scan(conn: sqlite3.Connection, video_dir: str | Path,
         progress: Callable[[int, int], None] | None = None) -> ScanResult:
    """走査して，DBを1つのトランザクションで更新する．"""
    root = Path(video_dir)
    if not root.is_dir():
        raise FolderUnavailable("動画フォルダを参照できません．")
    disk = list_videos(root)
    result = ScanResult(files=len(disk))

    present: dict[str, sqlite3.Row] = {}
    absent: dict[str, list[sqlite3.Row]] = {}
    for row in conn.execute("SELECT * FROM videos ORDER BY updated_at DESC"):
        if row["file_status"] == "present":
            present[row["relative_path"]] = row
        else:
            absent.setdefault(row["relative_path"], []).append(row)

    # 内容を読む必要があるもの（新規，またはサイズ・更新時刻が変わったもの）．
    to_read: list[str] = []
    for path, (_actual, size, mtime) in disk.items():
        row = present.get(path)
        if row is not None and row["size_bytes"] == size and row["mtime_ns"] == mtime:
            result.unchanged += 1
        else:
            to_read.append(path)

    total = len(to_read)
    done = 0
    if progress:
        progress(done, total)

    def read_one(path: str) -> tuple[str, str | None, dict | None]:
        actual, size, _mtime = disk[path]
        full = root / actual
        try:
            fp = fingerprint(full, size)
        except OSError:
            return path, None, None
        row = present.get(path)
        known = row is not None and row["content_hash"] == fp
        restorable = any(r["content_hash"] == fp for r in absent.get(path, []))
        info = None if (known or restorable) else probe(full)
        return path, fp, info

    read: dict[str, tuple[str, dict | None]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for path, fp, info in pool.map(read_one, to_read):
            done += 1
            if progress:
                progress(done, total)
            if fp is not None:
                read[path] = (fp, info)

    # ジャンル・タグ・名前・得点・メモがすべて空の登録．消えても保持すべき評価がない．
    blank = {r[0] for r in conn.execute(
        "SELECT video_id FROM evaluations e"
        " WHERE score IS NULL AND memo = ''" + _NO_TAG)}

    def drop(video_id: str) -> None:
        conn.execute("DELETE FROM videos WHERE video_id=?", (video_id,))
        result.removed += 1
        result.removed_ids.append(video_id)

    now = now_iso()
    with conn:
        for path, row in present.items():
            if path not in disk:
                if row["video_id"] in blank:
                    drop(row["video_id"])
                    continue
                conn.execute(
                    "UPDATE videos SET file_status='missing', updated_at=?"
                    " WHERE video_id=?", (now, row["video_id"]))
                result.missing += 1
        for path in to_read:
            if path not in read:
                continue  # 読めなかったファイルは今回は登録しない
            fp, info = read[path]
            actual, size, mtime = disk[path]
            row = present.get(path)
            if row is not None and row["content_hash"] == fp:
                conn.execute(
                    "UPDATE videos SET size_bytes=?, mtime_ns=?, updated_at=?"
                    " WHERE video_id=?", (size, mtime, now, row["video_id"]))
                result.updated += 1
                continue
            if row is not None and row["video_id"] in blank:
                drop(row["video_id"])  # 同名で別内容だが，引き継ぐ評価がない
            elif row is not None:
                # 同名で別内容．旧評価を保持したまま要確認にし，新動画へ転用しない．
                conn.execute(
                    "UPDATE videos SET file_status='replaced', updated_at=?"
                    " WHERE video_id=?", (now, row["video_id"]))
                result.replaced += 1
            back = next((r for r in absent.get(path, [])
                         if r["content_hash"] == fp), None)
            if back is not None:
                # 同じ場所に同じ内容が戻った．
                conn.execute(
                    "UPDATE videos SET file_status='present', size_bytes=?,"
                    " mtime_ns=?, updated_at=? WHERE video_id=?",
                    (size, mtime, now, back["video_id"]))
                result.restored += 1
            else:
                _insert_video(conn, path, actual, size, mtime, fp,
                              info or probe(root / actual), now)
                result.added += 1
    return result


# ジャンルもタグも名前も付いていない
_NO_TAG = (" AND e.genre_id IS NULL"
           " AND NOT EXISTS (SELECT 1 FROM video_tags g WHERE g.video_id = e.video_id)"
           " AND NOT EXISTS (SELECT 1 FROM video_names n WHERE n.video_id = e.video_id)")


def _is_blank(conn: sqlite3.Connection, video_id: str) -> bool:
    row = conn.execute(
        "SELECT score, memo, (genre_id IS NOT NULL OR EXISTS (SELECT 1 FROM video_tags g"
        " WHERE g.video_id = e.video_id) OR EXISTS (SELECT 1 FROM video_names n"
        " WHERE n.video_id = e.video_id)) AS has_tag"
        " FROM evaluations e WHERE video_id=?", (video_id,)).fetchone()
    return row is None or (
        not row["has_tag"] and row["score"] is None and row["memo"] == "")


def relink_candidates(conn: sqlite3.Connection, video_id: str) -> list[dict]:
    """所在不明の動画の再対応付け先候補（所在が分かっていて評価が空の動画）．"""
    lost = conn.execute(
        "SELECT content_hash FROM videos WHERE video_id=?", (video_id,)).fetchone()
    if lost is None:
        return []
    rows = conn.execute(
        "SELECT v.video_id, v.title, v.relative_path, v.duration_seconds,"
        " v.size_bytes, v.content_hash, v.created_at"
        " FROM videos v JOIN evaluations e USING (video_id)"
        " WHERE v.file_status='present' AND e.score IS NULL"
        " AND e.memo=''" + _NO_TAG +
        " ORDER BY v.created_at DESC, v.title").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["same_content"] = (
            lost["content_hash"] is not None
            and d.pop("content_hash") == lost["content_hash"])
        d.pop("content_hash", None)
        out.append(d)
    out.sort(key=lambda d: not d["same_content"])
    return out


def relink(conn: sqlite3.Connection, lost_id: str, target_id: str) -> None:
    """利用者が同一動画と確認した場合に，元の動画IDと評価を新しいファイルへ結び付ける．

    対応付け先（評価が空の登録）は削除し，元のIDがそのファイルを指すようにする．
    """
    lost = conn.execute(
        "SELECT * FROM videos WHERE video_id=?", (lost_id,)).fetchone()
    target = conn.execute(
        "SELECT * FROM videos WHERE video_id=?", (target_id,)).fetchone()
    if lost is None or target is None:
        raise RelinkError("動画が見つかりません．")
    if lost["file_status"] == "present":
        raise RelinkError("この動画は所在不明ではありません．")
    if target["file_status"] != "present":
        raise RelinkError("対応付け先のファイルが見つかりません．")
    if not _is_blank(conn, target_id):
        raise RelinkError(
            "対応付け先には既に評価があります．評価のある動画同士は統合しません．")
    now = now_iso()
    with conn:
        conn.execute("DELETE FROM videos WHERE video_id=?", (target_id,))
        conn.execute(
            "UPDATE videos SET relative_path=?, duration_seconds=?, width=?,"
            " height=?, size_bytes=?, mtime_ns=?, content_hash=?,"
            " file_status='present', updated_at=? WHERE video_id=?",
            (target["relative_path"], target["duration_seconds"],
             target["width"], target["height"], target["size_bytes"],
             target["mtime_ns"], target["content_hash"], now, lost_id))


_NAME_MAX_BYTES = 255  # 多くのファイルシステムでの，名前1つの上限


def clean_stem(stem: str) -> str:
    """利用者が入力した名前（拡張子を除く部分）を検証して，NFCで返す．"""
    stem = nfc(stem).strip()
    if not stem:
        raise RenameError("ファイル名を入力してください．")
    if stem.startswith("."):
        raise RenameError("ファイル名の先頭に「.」は使えません．")
    if any(c in "/\\:" or ord(c) < 32 or ord(c) == 127 for c in stem):
        raise RenameError("ファイル名に「/」「\\」「:」や改行は使えません．")
    return stem


def rename_file(conn: sqlite3.Connection, video_dir: str | Path,
                video_id: str, stem: str) -> None:
    """動画ファイルの名前を変え，DBの相対パスとタイトルを合わせる．

    拡張子と置き場所は変えない．既にあるファイルは上書きしない．
    DBを更新できなかったときは，ファイルの名前を元に戻す．
    """
    row = conn.execute(
        "SELECT relative_path, file_status FROM videos WHERE video_id=?",
        (video_id,)).fetchone()
    if row is None:
        raise RenameError("動画が見つかりません．")
    if row["file_status"] != "present":
        raise RenameError("ファイルの所在が分からないので，名前を変えられません．")
    source = resolve_path(video_dir, row["relative_path"])
    if source is None:
        raise RenameError("動画ファイルが見つかりません．再走査してください．")
    stem = clean_stem(stem)
    new_name = stem + source.suffix
    if len(unicodedata.normalize("NFD", new_name).encode()) > _NAME_MAX_BYTES:
        raise RenameError("ファイル名が長すぎます．")
    now = now_iso()
    if new_name == row["relative_path"]:
        with conn:  # 名前は同じ．タイトルだけ合わせる
            conn.execute("UPDATE videos SET title=?, updated_at=? WHERE video_id=?",
                         (stem, now, video_id))
        return
    target = source.with_name(new_name)
    try:
        others = [n for n in os.listdir(source.parent) if n != source.name]
    except OSError as exc:
        raise RenameError("動画フォルダを参照できません．") from exc
    # 表記（NFC/NFD）や大文字小文字だけが違う名前も，同じ名前として扱う
    taken = {nfc(n).casefold() for n in others}
    if nfc(new_name).casefold() in taken or (
            os.path.lexists(target) and not os.path.samefile(source, target)):
        raise RenameError("同じ名前のファイルが既にあります．")
    if conn.execute(
            "SELECT 1 FROM videos WHERE relative_path=? AND file_status='present'"
            " AND video_id<>?", (new_name, video_id)).fetchone():
        raise RenameError("同じ名前の動画が既に登録されています．")
    try:
        os.rename(source, target)
    except OSError as exc:
        raise RenameError(
            "ファイルの名前を変えられませんでした（書き込みできない場所か，"
            "使えない文字が含まれています）．") from exc
    try:
        st = os.stat(target, follow_symlinks=False)
        with conn:
            conn.execute(
                "UPDATE videos SET relative_path=?, title=?, size_bytes=?, mtime_ns=?,"
                " updated_at=? WHERE video_id=?",
                (new_name, stem, st.st_size, st.st_mtime_ns, now, video_id))
    except Exception:
        try:
            os.rename(target, source)  # DBと食い違わないよう，名前を元に戻す
        except OSError:
            pass
        raise


_TRASH_COMMAND = "/usr/bin/trash"  # macOS に付属．Finder のゴミ箱へ移す


def _move_to_trash(path: Path) -> None:
    """ファイルをゴミ箱へ移す．完全には消さない．

    環境変数 VIDEORANK_TRASH_DIR があれば，そのフォルダへ移す（自動試験用．
    試験で作った合成動画を，利用者のゴミ箱に入れないため）．
    """
    override = os.environ.get("VIDEORANK_TRASH_DIR")
    try:
        if override:
            folder = Path(override)
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / path.name
            n = 1
            while os.path.lexists(target):  # 既にあるものは上書きしない
                target = folder / f"{path.stem} {n}{path.suffix}"
                n += 1
            shutil.move(str(path), str(target))
        else:
            if not os.access(_TRASH_COMMAND, os.X_OK):
                raise TrashError("この環境では，ゴミ箱へ移す機能を使えません．Finder で削除してから再走査してください．")
            done = subprocess.run([_TRASH_COMMAND, str(path)], capture_output=True, timeout=60)
            if done.returncode != 0:
                raise TrashError("ゴミ箱へ移せませんでした（書き込みできない場所の可能性があります）．")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TrashError("ゴミ箱へ移せませんでした．") from exc
    if os.path.lexists(path):
        raise TrashError("ゴミ箱へ移せませんでした．")


def trash_file(conn: sqlite3.Connection, video_dir: str | Path, video_id: str) -> None:
    """動画ファイルをゴミ箱へ移し，その動画の登録と評価を消す．

    利用者が視聴画面で指示して確認したときだけ呼ぶ．ファイルを先に移し，
    移せなかったときは登録も評価も変えない．ファイルが既にない動画は，登録と評価だけを消す．
    """
    row = conn.execute(
        "SELECT relative_path, file_status FROM videos WHERE video_id=?",
        (video_id,)).fetchone()
    if row is None:
        raise TrashError("動画が見つかりません．")
    if row["file_status"] == "present":
        source = resolve_path(video_dir, row["relative_path"])
        if source is None:
            raise TrashError("動画ファイルが見つかりません．再走査してください．")
        _move_to_trash(source)
    with conn:  # 評価，タグ，名前，再生位置は，登録と一緒に消える（ON DELETE CASCADE）
        conn.execute("DELETE FROM videos WHERE video_id=?", (video_id,))
