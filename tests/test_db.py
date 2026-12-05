"""DB層：制約，版の確認（A08），スナップショット（F13）．"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from app import db as dbm


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "r.sqlite3"
    dbm.create_db(path)
    c = dbm.connect(path)
    c.execute(
        "INSERT INTO videos VALUES ('v1','a.mp4','a',1.0,2,2,10,1,'h','present','t','t')")
    c.execute("INSERT INTO evaluations (video_id, updated_at) VALUES ('v1','t')")
    c.commit()
    yield c
    c.close()


def test_create_and_inspect(tmp_path):
    path = tmp_path / "r.sqlite3"
    dbm.create_db(path)
    meta = dbm.inspect_db(path)
    assert meta["schema_version"] == "1"
    assert (meta["score_min"], meta["score_max"]) == ("0", "100")
    with pytest.raises(dbm.DbError):
        dbm.create_db(path)  # 既存のDBを上書きしない


def test_unrated_is_null_and_zero_is_zero(conn):
    assert conn.execute("SELECT score FROM evaluations").fetchone()[0] is None
    conn.execute("UPDATE evaluations SET score = 0")
    assert conn.execute("SELECT score FROM evaluations").fetchone()[0] == 0


@pytest.mark.parametrize("bad", [101, -1, 85.5, "abc"])
def test_score_constraint(conn, bad):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE evaluations SET score = ?", (bad,))


def test_foreign_keys(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE evaluations SET genre_id = 999")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO evaluations (video_id, updated_at) VALUES ('none','t')")


def test_present_path_is_unique(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO videos VALUES"
            " ('v2','a.mp4','a',1.0,2,2,10,1,'h','present','t','t')")
    # 所在不明の履歴は同じパスで残せる
    conn.execute(
        "INSERT INTO videos VALUES ('v3','a.mp4','a',1.0,2,2,10,1,'h','missing','t','t')")


def test_a08_unsupported_schema_is_refused_unchanged(tmp_path, make_client, library):
    future = tmp_path / "future.sqlite3"
    dbm.create_db(future)
    c = sqlite3.connect(future)
    c.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
    c.commit()
    c.close()
    not_db = tmp_path / "memo.sqlite3"
    not_db.write_text("これはDBではありません")
    other = tmp_path / "other.sqlite3"
    c = sqlite3.connect(other)
    c.execute("CREATE TABLE t (x)")
    c.commit()
    c.close()

    client = make_client()
    for path, word in ((future, "スキーマ版"), (not_db, "DB"), (other, "管理DBではありません")):
        before = sha(path)
        r = client.http.post("/api/settings", json={
            "video_dir": str(library), "db_path": str(path), "create_db": True})
        assert r.status_code == 409
        assert word in r.json()["detail"]
        assert sha(path) == before
        assert sorted(p.name for p in tmp_path.glob(path.name + "*")) == [path.name]
    assert client.http.get("/api/state").json()["configured"] is False


def test_a08_unsupported_schema_at_startup(tmp_path, make_client, library):
    """設定済みのDBが後から未対応の版になっていた場合も，理由を示して触らない．"""
    client = make_client()
    db_path = tmp_path / "r.sqlite3"
    client.setup(library, db_path)
    client.close()
    c = sqlite3.connect(db_path)
    c.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    c.commit()
    c.close()
    before = sha(db_path)
    again = make_client()
    state = again.http.get("/api/state").json()
    assert state["ready"] is False and "スキーマ版" in state["db_error"]
    assert again.http.get("/api/videos").status_code == 409
    assert again.http.post("/api/scan").status_code == 409
    again.close()
    assert sha(db_path) == before


def test_missing_db_is_not_created_silently(tmp_path, make_client, library):
    client = make_client()
    r = client.http.post("/api/settings", json={
        "video_dir": str(library), "db_path": str(tmp_path / "none.sqlite3")})
    assert r.status_code == 400
    assert not (tmp_path / "none.sqlite3").exists()


def test_f13_backup_is_standalone(client):
    video = client.videos()[0]
    client.http.put(f"/api/videos/{video['video_id']}/evaluation",
                    json={"score": 70, "memo": "バックアップ前"})
    r = client.http.post("/api/backup")
    assert r.status_code == 200, r.text
    snapshot = Path(r.json()["path"])
    assert snapshot.is_file()
    assert not list(snapshot.parent.glob(snapshot.name + "-*"))  # 付随ファイルなし
    c = sqlite3.connect(snapshot)
    row = c.execute("SELECT score, memo FROM evaluations WHERE video_id = ?",
                    (video["video_id"],)).fetchone()
    c.close()
    assert row == (70, "バックアップ前")
    assert dbm.inspect_db(snapshot)["schema_version"] == "1"
