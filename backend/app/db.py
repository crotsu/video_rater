"""管理DB（SQLite）の作成・版の確認・接続・スナップショット．"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
SCORE_MIN = 0
SCORE_MAX = 100
_SCHEMA_DIR = Path(__file__).parent / "schema"


class DbError(Exception):
    """利用者に理由を表示できるDBの問題．"""


class UnsupportedSchema(DbError):
    pass


class NotADatabase(DbError):
    pass


def now_iso() -> str:
    """UTCのISO 8601（秒まで，末尾Z）．"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def inspect_db(path: str | Path) -> dict[str, str]:
    """DBを変更せずに開き，meta表の内容を返す．対応外なら例外を送出する．"""
    path = Path(path)
    if not path.is_file():
        raise NotADatabase("指定された場所にDBファイルがありません．")
    try:
        conn = _read_only(path)
    except sqlite3.Error as exc:
        raise NotADatabase(f"DBを開けません（{exc}）．") from exc
    try:
        rows = conn.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.Error as exc:
        raise NotADatabase(
            "video_rater の管理DBではありません（meta表を読めません）．"
        ) from exc
    finally:
        conn.close()
    meta = dict(rows)
    version = meta.get("schema_version")
    if version != str(SCHEMA_VERSION):
        raise UnsupportedSchema(
            f"このDBのスキーマ版は {version!r} です．"
            f"このアプリが対応するのは版 {SCHEMA_VERSION} だけなので，"
            "DBを変更せずに中止しました．"
        )
    return meta


def create_db(path: str | Path) -> None:
    """新しいDBを作る．既存ファイルは上書きしない．"""
    path = Path(path)
    if path.exists():
        raise DbError("同じ場所にファイルが既にあります．上書きはしません．")
    if not path.parent.is_dir():
        raise DbError("DBを置くフォルダがありません．")
    ddl = (_SCHEMA_DIR / f"v{SCHEMA_VERSION}.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(path)
    try:
        conn.executescript(ddl)
        with conn:
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [
                    ("schema_version", str(SCHEMA_VERSION)),
                    ("db_id", str(uuid.uuid4())),
                    ("score_min", str(SCORE_MIN)),
                    ("score_max", str(SCORE_MAX)),
                    ("created_at", now_iso()),
                    ("created_by", "video_rater"),
                ],
            )
    finally:
        conn.close()


def connect(path: str | Path) -> sqlite3.Connection:
    """読み書き用の接続．呼び出し側が閉じる．"""
    conn = sqlite3.connect(Path(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def backup(src_path: str | Path, dest_path: str | Path) -> None:
    """SQLiteのバックアップ機能で，単独で開ける1ファイルを作る．"""
    dest_path = Path(dest_path)
    if dest_path.exists():
        raise DbError("同じ名前のバックアップが既にあります．")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(Path(src_path), timeout=10)
    dest = sqlite3.connect(dest_path)
    try:
        src.backup(dest)
        result = dest.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        dest.close()
        src.close()
    if result != "ok":
        dest_path.unlink(missing_ok=True)
        raise DbError(f"バックアップの検査に失敗しました（{result}）．")
