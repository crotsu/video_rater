"""管理DB（SQLite）の作成・版の確認・接続・スナップショット．"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 4
SCORE_MIN = 0    # DBが受け付ける下限（meta の score_min と CHECK 制約）
SCORE_MAX = 100
# 画面とAPIで新しく付けられる得点の下限（2026年12月6日に利用者の指示で 0 から変更）．
# DBの制約は変えていないので，以前に付けた60点未満の得点があっても，そのまま読める．
INPUT_SCORE_MIN = 60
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
            "VideoRank の管理DBではありません（meta表を読めません）．"
        ) from exc
    finally:
        conn.close()
    meta = dict(rows)
    version = meta.get("schema_version")
    if version != str(SCHEMA_VERSION):
        raise UnsupportedSchema(
            f"このDBのスキーマ版は {version!r} です．"
            f"このアプリが対応するのは版 {SCHEMA_VERSION}（と，そこへ移行できる古い版）だけなので，"
            "DBを変更せずに中止しました．"
        )
    return meta


def prepare_db(path: str | Path) -> dict[str, str]:
    """DBを使える状態にして meta を返す．古い版なら，バックアップしてから順に移行する．

    対応外の版やDBでないファイルは，変更せずに例外を送出する．
    """
    path = Path(path)
    try:
        return inspect_db(path)
    except UnsupportedSchema:
        if _stored_version(path) not in _MIGRATIONS:
            raise
    migrate(path)
    return inspect_db(path)


def _stored_version(path: Path) -> str | None:
    conn = _read_only(path)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def _counts_v1(conn: sqlite3.Connection) -> tuple:
    return tuple(conn.execute(
        "SELECT (SELECT COUNT(*) FROM evaluations),"
        " (SELECT COUNT(*) FROM evaluations WHERE genre_id IS NOT NULL)").fetchone())


def _counts_v2(conn: sqlite3.Connection) -> tuple:
    return tuple(conn.execute(
        "SELECT (SELECT COUNT(*) FROM evaluations),"
        " (SELECT COUNT(*) FROM video_genres)").fetchone())


def _genres(conn: sqlite3.Connection) -> list:
    return conn.execute("SELECT genre_id, name FROM genres ORDER BY genre_id").fetchall()


def _labels_v3(conn: sqlite3.Connection) -> tuple:
    """版3のジャンル（版4のタグになるもの）と，その付け方．予約の tags が空でなければ中止する．"""
    if conn.execute("SELECT (SELECT COUNT(*) FROM tags) + (SELECT COUNT(*) FROM video_tags)"
                    ).fetchone()[0]:
        raise DbError("版3では使わないはずの tags 表に内容があります．")
    return (conn.execute("SELECT genre_id, name, position FROM genres ORDER BY genre_id").fetchall(),
            conn.execute("SELECT video_id, genre_id FROM video_genres ORDER BY 1, 2").fetchall(),
            conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0])


def _labels_v4(conn: sqlite3.Connection) -> tuple:
    return (conn.execute("SELECT tag_id, name, position FROM tags ORDER BY tag_id").fetchall(),
            conn.execute("SELECT video_id, tag_id FROM video_tags ORDER BY 1, 2").fetchall(),
            conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0])


# 移行元の版 → (移行手順, 移行前に数えるもの, 移行後に数えるもの)．前後の値が一致しなければ取り消す．
_MIGRATIONS = {
    "1": ("migrate_v1_to_v2.sql", _counts_v1, _counts_v2),
    "2": ("migrate_v2_to_v3.sql", _genres, _genres),
    "3": ("migrate_v3_to_v4.sql", _labels_v3, _labels_v4),
}


def migrate(path: str | Path) -> Path:
    """古い版のDBを現在の版にする．移行前の状態を backups に残し，その場所を返す．

    バックアップを作れなければ移行しない．版を1つ上げるごとに1つのトランザクションで行い，
    途中で失敗したり検査に通らなかったりしたら，その段階を取り消して元のまま残す．
    """
    path = Path(path)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    saved = path.parent / "backups" / f"{path.stem}-before-v{SCHEMA_VERSION}-{stamp}.sqlite3"
    try:
        backup(path, saved)
    except (OSError, sqlite3.Error) as exc:
        raise DbError(
            f"DBを新しい版へ移行する前のバックアップを作れませんでした（{exc}）．"
            "DBは変更していません．") from exc
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        while True:
            row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            step = _MIGRATIONS.get(row[0] if row else None)
            if step is None:
                break
            name, count_before, count_after = step
            script = (_SCHEMA_DIR / name).read_text(encoding="utf-8")
            before = count_before(conn)
            try:
                conn.executescript("BEGIN IMMEDIATE;\n" + script)
                if count_after(conn) != before:
                    raise DbError("移行後の内容が移行前と一致しません．")
                if conn.execute("PRAGMA foreign_key_check").fetchall():
                    raise DbError("移行後の参照関係に不整合があります．")
                conn.execute("COMMIT")
            except (sqlite3.Error, DbError) as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise DbError(
                    f"DBを新しい版へ移行できませんでした（{exc}）．DBは元のままです．") from exc
    finally:
        conn.close()
    return saved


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
                    ("created_by", "VideoRank"),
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
