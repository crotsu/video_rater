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
    assert meta["schema_version"] == "4"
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
        conn.execute("INSERT INTO video_tags VALUES ('v1', 999)")
    conn.execute("INSERT INTO tags (tag_id, name) VALUES (1, 'a'), (2, 'b')")
    conn.execute("INSERT INTO video_tags VALUES ('v1', 1), ('v1', 2)")  # 複数付けられる
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO video_tags VALUES ('v1', 1)")          # 同じものは1回だけ
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM tags WHERE tag_id = 1")                # 使用中は消せない
    # ジャンルは1本に1つ（evaluations.genre_id）
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE evaluations SET genre_id = 999")
    conn.execute("INSERT INTO genres (genre_id, name) VALUES (5, '映画')")
    conn.execute("UPDATE evaluations SET genre_id = 5")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM genres WHERE genre_id = 5")            # 使用中は消せない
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
    c.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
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
    assert dbm.inspect_db(snapshot)["schema_version"] == "4"


# ---- 古い版からの移行（版2：ジャンルを複数付けられる．版3：ジャンルの表示順） ----

V1_DDL = Path(dbm.__file__).parent / "schema" / "v1.sql"


def make_v1_db(path: Path, videos: list[tuple[str, str]]) -> None:
    """版1のアプリが作ったのと同じ形のDBを作る．videos は (video_id, ファイル名)．"""
    c = sqlite3.connect(path)
    c.executescript(V1_DDL.read_text(encoding="utf-8"))
    c.executemany("INSERT INTO meta VALUES (?, ?)", [
        ("schema_version", "1"), ("db_id", "11111111-2222-3333-4444-555555555555"),
        ("score_min", "0"), ("score_max", "100"),
        ("created_at", "2026-12-05T00:00:00Z"), ("created_by", "VideoRank")])
    c.execute("INSERT INTO genres (genre_id, name) VALUES (1, '映画'), (2, '音楽')")
    for video_id, name in videos:
        c.execute("INSERT INTO videos VALUES (?,?,?,1.0,2,2,10,1,'h','present','t','t')",
                  (video_id, name, Path(name).stem))
    c.commit()
    c.close()


def test_migration_from_v1_keeps_everything(tmp_path):
    path = tmp_path / "old.sqlite3"
    make_v1_db(path, [("a", "a.mp4"), ("b", "b.mp4"), ("c", "c.mp4"), ("d", "d.mp4")])
    c = sqlite3.connect(path)
    c.executemany("INSERT INTO evaluations VALUES (?,?,?,?,?)", [
        ("a", 1, 85, "一行目\n二行目", "2026-12-05T01:00:00Z"),
        ("b", 2, 0, "", "2026-12-05T02:00:00Z"),      # 0点
        ("c", None, None, "メモだけ", "2026-12-05T03:00:00Z"),
        ("d", None, None, "", "2026-12-05T04:00:00Z")])
    c.commit()
    c.close()
    original = sha(path)

    meta = dbm.prepare_db(path)
    assert meta["schema_version"] == "4"
    assert meta["db_id"] == "11111111-2222-3333-4444-555555555555"  # キャッシュを引き継げる

    c = dbm.connect(path)
    assert [tuple(r) for r in c.execute(
        "SELECT video_id, score, memo, updated_at FROM evaluations ORDER BY video_id")] == [
        ("a", 85, "一行目\n二行目", "2026-12-05T01:00:00Z"),
        ("b", 0, "", "2026-12-05T02:00:00Z"),
        ("c", None, "メモだけ", "2026-12-05T03:00:00Z"),
        ("d", None, "", "2026-12-05T04:00:00Z")]
    assert [tuple(r) for r in c.execute(
        "SELECT video_id, tag_id FROM video_tags ORDER BY video_id")] == [("a", 1), ("b", 2)]
    # 版1のジャンルは，版4ではタグになる．新しいジャンルは空で，どの動画にも付いていない
    assert [tuple(r) for r in c.execute("SELECT tag_id, name FROM tags ORDER BY tag_id")] == [
        (1, "映画"), (2, "音楽")]
    assert c.execute("SELECT COUNT(*) FROM genres").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM evaluations WHERE genre_id IS NOT NULL").fetchone()[0] == 0
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # 移行後も制約が働く
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("UPDATE evaluations SET score = 101")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("DELETE FROM tags WHERE tag_id = 1")
    c.execute("DELETE FROM videos WHERE video_id = 'a'")  # 動画を消すと評価とタグも消える
    assert c.execute("SELECT COUNT(*) FROM video_tags WHERE video_id='a'").fetchone()[0] == 0
    c.close()

    # 移行前の状態が backups に残る
    saved = list((tmp_path / "backups").glob("old-before-v4-*.sqlite3"))
    assert len(saved) == 1
    c = sqlite3.connect(saved[0])
    assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "1"
    assert c.execute("SELECT genre_id, score FROM evaluations WHERE video_id='a'").fetchone() == (1, 85)
    c.close()
    assert sha(path) != original
    # 2回目は何もしない
    before = sha(path)
    dbm.prepare_db(path)
    assert sha(path) == before and len(list((tmp_path / "backups").iterdir())) == 1


def test_migrated_db_has_same_structure_as_new_db(tmp_path):
    old, new = tmp_path / "old.sqlite3", tmp_path / "new.sqlite3"
    make_v1_db(old, [])
    dbm.prepare_db(old)
    dbm.create_db(new)

    def structure(path):
        c = sqlite3.connect(path)
        tables = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        out = {t: ([tuple(r[1:]) for r in c.execute(f"PRAGMA table_info({t})")],
                   sorted(tuple(r[2:]) for r in c.execute(f"PRAGMA foreign_key_list({t})")))
               for t in tables}
        out["indexes"] = sorted(r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"))
        c.close()
        return out

    assert structure(old) == structure(new)


def test_migration_failure_leaves_db_unchanged(tmp_path, monkeypatch):
    path = tmp_path / "old.sqlite3"
    make_v1_db(path, [("a", "a.mp4")])
    c = sqlite3.connect(path)
    c.execute("INSERT INTO evaluations VALUES ('a', 1, 50, 'm', 't')")
    c.commit()
    c.close()
    before = sha(path)

    # バックアップを作れなければ，移行を始めない
    (tmp_path / "backups").write_text("フォルダを作れないようにする")
    with pytest.raises(dbm.DbError, match="バックアップ"):
        dbm.prepare_db(path)
    assert sha(path) == before
    (tmp_path / "backups").unlink()

    # 移行の途中で失敗したら，全体を取り消す
    broken = tmp_path / "schema"
    broken.mkdir()
    script = (Path(dbm.__file__).parent / "schema" / "migrate_v1_to_v2.sql").read_text("utf-8")
    (broken / "migrate_v1_to_v2.sql").write_text(
        script.replace("UPDATE meta SET", "INSERT INTO no_such_table VALUES (1);\nUPDATE meta SET"),
        encoding="utf-8")
    monkeypatch.setattr(dbm, "_SCHEMA_DIR", broken)
    with pytest.raises(dbm.DbError, match="元のまま"):
        dbm.prepare_db(path)
    c = sqlite3.connect(path)
    assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "1"
    assert c.execute("SELECT genre_id, score, memo FROM evaluations").fetchall() == [(1, 50, "m")]
    assert c.execute("SELECT name FROM sqlite_master WHERE name='video_genres'").fetchall() == []
    c.close()


def test_app_opens_v1_db_and_migrates_it(tmp_path, make_client, library):
    """版1のアプリで使っていたDBを，新しいアプリで開く（起動時と，設定で指定したとき）．"""
    client = make_client()
    db_path = tmp_path / "r.sqlite3"
    client.setup(library, db_path)
    ids = {v["title"]: v["video_id"] for v in client.videos()}
    client.close()

    # このDBを版1の形に作り直す（版1のアプリが保存した状態を再現する）
    old = tmp_path / "v1.sqlite3"
    c = sqlite3.connect(old)
    c.executescript(V1_DDL.read_text(encoding="utf-8"))
    c.execute("ATTACH DATABASE ? AS cur", (str(db_path),))
    c.execute("INSERT INTO meta SELECT * FROM cur.meta")
    c.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
    c.execute("INSERT INTO videos SELECT * FROM cur.videos")
    c.execute("INSERT INTO genres (genre_id, name) VALUES (7, '旅行')")
    c.execute("INSERT INTO evaluations SELECT video_id, NULL, NULL, '', updated_at FROM cur.evaluations")
    c.execute("UPDATE evaluations SET genre_id=7, score=90, memo='版1で付けた評価' WHERE video_id=?",
              (ids["四色"],))
    c.commit()
    c.execute("DETACH DATABASE cur")
    c.close()
    db_path.unlink()
    old.rename(db_path)

    again = make_client()  # 起動時に移行される
    state = again.http.get("/api/state").json()
    assert state["ready"] is True and state["db_error"] is None
    video = again.http.get(f"/api/videos/{ids['四色']}").json()
    assert (video["score"], video["memo"], video["tag_ids"], video["genre_id"]) == (
        90, "版1で付けた評価", [7], None)
    assert again.scan()["counts"]["total"] == 5
    assert len(list((tmp_path / "backups").glob("r-before-v4-*.sqlite3"))) == 1


def test_migration_v2_to_v3_keeps_genres_in_name_order(tmp_path):
    path = tmp_path / "v2.sqlite3"
    c = sqlite3.connect(path)
    c.executescript((Path(dbm.__file__).parent / "schema" / "v2.sql").read_text("utf-8"))
    c.executemany("INSERT INTO meta VALUES (?, ?)", [
        ("schema_version", "2"), ("db_id", "11111111-2222-3333-4444-555555555555"),
        ("score_min", "0"), ("score_max", "100"),
        ("created_at", "2026-12-05T00:00:00Z"), ("created_by", "VideoRank")])
    c.execute("INSERT INTO genres (genre_id, name) VALUES (1, '旅行'), (2, 'b'), (3, 'A'), (4, 'あ')")
    c.execute("INSERT INTO videos VALUES ('a','a.mp4','a',1.0,2,2,10,1,'h','present','t','t')")
    c.execute("INSERT INTO evaluations VALUES ('a', 85, 'メモ', 't')")
    c.execute("INSERT INTO video_genres VALUES ('a', 1), ('a', 3)")
    c.commit()
    name_order = [r[0] for r in c.execute("SELECT genre_id FROM genres ORDER BY name COLLATE NOCASE")]
    c.close()

    assert dbm.prepare_db(path)["schema_version"] == "4"  # 版3を経て版4になる
    c = dbm.connect(path)
    rows = c.execute("SELECT tag_id, position FROM tags ORDER BY position").fetchall()
    assert [r[0] for r in rows] == name_order          # これまでの表示順のまま
    assert [r[1] for r in rows] == [1, 2, 3, 4]
    assert c.execute("SELECT score, memo FROM evaluations").fetchall()[0][:] == (85, "メモ")
    assert [tuple(r) for r in c.execute("SELECT * FROM video_tags ORDER BY tag_id")] == [
        ("a", 1), ("a", 3)]
    # 「名前」の表が増える（中身は空）．制約も働く
    assert c.execute("SELECT COUNT(*) FROM names").fetchone()[0] == 0
    c.execute("INSERT INTO names (name_id, name, position) VALUES (1, '山田', 1)")
    c.execute("INSERT INTO video_names VALUES ('a', 1)")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("DELETE FROM names WHERE name_id = 1")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO video_names VALUES ('a', 2)")
    c.rollback()
    c.close()
    saved = list((tmp_path / "backups").glob("v2-before-v4-*.sqlite3"))
    assert len(saved) == 1
    c = sqlite3.connect(saved[0])
    assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "2"
    c.close()


def test_old_config_folder_is_adopted_after_rename(tmp_path):
    """改称前の設定フォルダ（video_rater）を，新しい名前で引き継ぐ．"""
    from app.config import ConfigStore, adopt_old_dir

    old, new = tmp_path / "video_rater", tmp_path / "VideoRank"
    store = ConfigStore(old)
    store.save("/videos", "/db.sqlite3")
    token = store.token()
    (old / "cache" / "x").mkdir(parents=True)
    (old / "cache" / "x" / "a.jpg").write_bytes(b"jpg")

    adopt_old_dir(new, old)
    assert not old.exists()
    moved = ConfigStore(new)
    assert (moved.video_dir, moved.db_path, moved.token()) == ("/videos", "/db.sqlite3", token)
    assert (moved.cache_root / "x" / "a.jpg").read_bytes() == b"jpg"

    # 新しい名前のフォルダが既にあれば，古い方には触らない
    old.mkdir()
    (old / "config.json").write_text("{}")
    adopt_old_dir(new, old)
    assert old.is_dir() and ConfigStore(new).video_dir == "/videos"


def _make_v3(path: Path) -> None:
    c = sqlite3.connect(path)
    c.executescript((Path(dbm.__file__).parent / "schema" / "v3.sql").read_text("utf-8"))
    c.executemany("INSERT INTO meta VALUES (?, ?)", [
        ("schema_version", "3"), ("db_id", "11111111-2222-3333-4444-555555555555"),
        ("score_min", "0"), ("score_max", "100"),
        ("created_at", "2026-12-05T00:00:00Z"), ("created_by", "VideoRank")])
    c.execute("INSERT INTO genres (genre_id, name, position) VALUES (1, '旅行', 2), (3, '料理', 1), (9, '未使用', 3)")
    c.execute("INSERT INTO names (name_id, name, position) VALUES (1, '山田', 1)")
    c.executemany("INSERT INTO videos VALUES (?,?,?,1.0,2,2,10,1,'h','present','t','t')",
                  [("a", "a.mp4", "a"), ("b", "b.mp4", "b")])
    c.executemany("INSERT INTO evaluations VALUES (?, ?, ?, 't')", [("a", 85, "メモ"), ("b", None, "")])
    c.execute("INSERT INTO video_genres VALUES ('a', 1), ('a', 3), ('b', 3)")
    c.execute("INSERT INTO video_names VALUES ('a', 1)")
    c.commit()
    c.close()


def test_migration_v3_to_v4_turns_genres_into_tags(tmp_path):
    """版3のジャンル（複数）は，番号・名前・順・付け方を保ってタグになる．新しいジャンルは空．"""
    path = tmp_path / "v3.sqlite3"
    _make_v3(path)
    assert dbm.prepare_db(path)["schema_version"] == "4"
    c = dbm.connect(path)
    assert [tuple(r) for r in c.execute("SELECT tag_id, name, position FROM tags ORDER BY tag_id")] == [
        (1, "旅行", 2), (3, "料理", 1), (9, "未使用", 3)]
    assert [tuple(r) for r in c.execute("SELECT * FROM video_tags ORDER BY 1, 2")] == [
        ("a", 1), ("a", 3), ("b", 3)]
    assert c.execute("SELECT COUNT(*) FROM genres").fetchone()[0] == 0
    assert [tuple(r) for r in c.execute(
        "SELECT video_id, score, memo, genre_id FROM evaluations ORDER BY 1")] == [
        ("a", 85, "メモ", None), ("b", None, "", None)]
    assert [tuple(r) for r in c.execute("SELECT * FROM video_names")] == [("a", 1)]
    assert c.execute("SELECT name FROM sqlite_master WHERE name='video_genres'").fetchall() == []
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # 移行後も制約が働く
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("DELETE FROM tags WHERE tag_id = 1")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("UPDATE evaluations SET genre_id = 1")  # ジャンルは空なので，付けられない
    c.execute("INSERT INTO genres (genre_id, name) VALUES (1, '映画')")
    c.execute("UPDATE evaluations SET genre_id = 1 WHERE video_id = 'a'")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("DELETE FROM genres WHERE genre_id = 1")
    c.rollback()
    c.close()
    saved = list((tmp_path / "backups").glob("v3-before-v4-*.sqlite3"))
    assert len(saved) == 1
    c = sqlite3.connect(saved[0])
    assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "3"
    assert c.execute("SELECT COUNT(*) FROM video_genres").fetchone()[0] == 3
    c.close()


def test_migration_v3_to_v4_refuses_unexpected_tags(tmp_path):
    """版3では空のはずの tags 表に内容があれば，移行せず，DBを変えない．"""
    path = tmp_path / "v3.sqlite3"
    _make_v3(path)
    c = sqlite3.connect(path)
    c.execute("INSERT INTO tags (tag_id, name) VALUES (1, '想定外')")
    c.commit()
    c.close()
    original = sha(path)
    with pytest.raises(dbm.DbError):
        dbm.prepare_db(path)
    assert sha(path) == original
