"""評価の保存，検索，絞り込み，配信（A02，A03）．"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MEMO = "一行目：とても良い。\n二行目：もう一度見る\n\n四行目（空行のあと）"


def put(client, video_id, **body):
    return client.http.put(f"/api/videos/{video_id}/evaluation", json=body)


def test_a02_scores_genre_memo_survive_restart(make_client, library, tmp_path):
    client = make_client()
    client.setup(library, tmp_path / "r.sqlite3")
    genre = client.http.post("/api/genres", json={"name": "ドキュメンタリー"}).json()
    zero, high, memo_only, untouched = (
        client.by_title(t) for t in ("四色", "縦", "短い", "other"))
    second = client.http.post("/api/genres", json={"name": "旅行"}).json()
    both = sorted([genre["genre_id"], second["genre_id"]])
    assert put(client, zero["video_id"], score=0, genre_ids=both,
               memo=MEMO).status_code == 200
    assert put(client, high["video_id"], score=85, memo="").status_code == 200
    # 得点なしでジャンルとメモだけ保存できる
    assert put(client, memo_only["video_id"], score=None,
               genre_ids=[genre["genre_id"]], memo="あとで採点").status_code == 200
    client.close()

    again = make_client()
    saved = again.http.get(f"/api/videos/{zero['video_id']}").json()
    assert saved["score"] == 0
    assert saved["memo"] == MEMO
    assert saved["genre_ids"] == both  # 複数のジャンル
    assert [v["genre_ids"] for v in again.videos() if v["video_id"] == zero["video_id"]] == [both]
    assert again.http.get(f"/api/videos/{high['video_id']}").json()["score"] == 85
    pending = again.http.get(f"/api/videos/{memo_only['video_id']}").json()
    assert pending["score"] is None and pending["memo"] == "あとで採点"

    unrated = {v["video_id"] for v in again.videos(rated="unrated")}
    assert zero["video_id"] not in unrated  # 0点は未採点ではない
    assert high["video_id"] not in unrated
    assert {memo_only["video_id"], untouched["video_id"]} <= unrated
    assert len(unrated) == 3
    assert {v["video_id"] for v in again.videos(rated="rated")} == {
        zero["video_id"], high["video_id"]}

    # 保存して次へ：未採点の一覧は同じ順序を保ち，採点すると1本減る
    order = [v["video_id"] for v in again.videos(rated="unrated")]
    assert put(again, order[0], score=50, memo="").status_code == 200
    assert [v["video_id"] for v in again.videos(rated="unrated")] == order[1:]

    # 編集して保存し直せる
    assert put(again, zero["video_id"], score=10, memo="書き直し").status_code == 200
    assert again.http.get(f"/api/videos/{zero['video_id']}").json()["memo"] == "書き直し"


@pytest.mark.parametrize("score", [101, -1, 85.5, "85", True])
def test_invalid_score_is_rejected(client, score):
    video = client.videos()[0]
    r = put(client, video["video_id"], score=score, memo="x")
    assert r.status_code == 422
    assert client.http.get(f"/api/videos/{video['video_id']}").json()["score"] is None


def test_unknown_genre_or_video(client):
    video = client.videos()[0]
    assert put(client, video["video_id"], genre_ids=[12345], memo="").status_code == 400
    assert put(client, video["video_id"], genre_ids="x", memo="").status_code == 422
    assert put(client, "no-such-id", score=1, memo="").status_code == 404
    assert client.http.get("/api/videos/no-such-id").status_code == 404


def test_genres(client):
    a = client.http.post("/api/genres", json={"name": "映画"}).json()
    assert client.http.post("/api/genres", json={"name": "映画"}).status_code == 409
    assert client.http.post("/api/genres", json={"name": "  "}).status_code == 400
    assert client.http.put(f"/api/genres/{a['genre_id']}",
                           json={"name": "洋画"}).status_code == 200
    video = client.videos()[0]
    b = client.http.post("/api/genres", json={"name": "邦画"}).json()
    put(client, video["video_id"], genre_ids=[a["genre_id"], b["genre_id"], a["genre_id"]], memo="")
    other = client.videos()[1]
    put(client, other["video_id"], genre_ids=[b["genre_id"]], memo="")
    assert [v["video_id"] for v in client.videos(genre=str(b["genre_id"]))] == [
        video["video_id"], other["video_id"]]
    put(client, other["video_id"], genre_ids=[], memo="")
    put(client, video["video_id"], genre_ids=[a["genre_id"]], memo="")  # 付け外しは置き換え
    assert client.http.delete(f"/api/genres/{b['genre_id']}").status_code == 200
    listed = client.http.get("/api/genres").json()
    assert listed == [{"genre_id": a["genre_id"], "name": "洋画", "video_count": 1}]

    # 並べ替え：新しいジャンルは末尾に付き，指定した順に並ぶ
    ids = [a["genre_id"]] + [
        client.http.post("/api/genres", json={"name": n}).json()["genre_id"] for n in ("あ", "Z", "い")]
    order = lambda: [g["genre_id"] for g in client.http.get("/api/genres").json()]  # noqa: E731
    assert order() == ids
    wanted = [ids[2], ids[0], ids[3], ids[1]]
    r = client.http.put("/api/genres/order", json={"ids": wanted})
    assert r.status_code == 200 and [g["genre_id"] for g in r.json()] == wanted
    assert order() == wanted
    last = client.http.post("/api/genres", json={"name": "末尾"}).json()["genre_id"]
    assert order() == wanted + [last]
    # 過不足や重複のある並びは受け付けず，順は変わらない
    for bad in (wanted, wanted + [last, last], wanted + [last, 99999], []):
        assert client.http.put("/api/genres/order", json={"ids": bad}).status_code == 409
    assert order() == wanted + [last]
    for g in ids[1:] + [last]:
        assert client.http.delete(f"/api/genres/{g}").status_code == 200
    assert [v["video_id"] for v in client.videos(genre=str(a["genre_id"]))] == [
        video["video_id"]]
    assert len(client.videos(genre="none")) == 4
    assert client.http.delete(f"/api/genres/{a['genre_id']}").status_code == 409
    put(client, video["video_id"], genre_ids=[], memo="")
    assert client.http.delete(f"/api/genres/{a['genre_id']}").status_code == 200


def test_search_filter_sort(client):
    four, tall, short = (client.by_title(t) for t in ("四色", "縦", "短い"))
    put(client, four["video_id"], score=90, memo="夕焼けの場面が良い")
    put(client, tall["video_id"], score=20, memo="100%おすすめ")
    put(client, short["video_id"], score=55, memo="", title="改題した短編")

    assert [v["title"] for v in client.videos(q="夕焼け")] == ["四色"]
    assert [v["title"] for v in client.videos(q="短編")] == ["改題した短編"]
    assert [v["title"] for v in client.videos(q="短い")] == ["改題した短編"]  # ファイル名
    assert [v["title"] for v in client.videos(q="100%")] == ["縦"]
    assert client.videos(q="%") == [v for v in client.videos() if v["title"] == "縦"]
    assert client.videos(q="_") == []
    assert [v["title"] for v in client.videos(q="音声 なし")] == ["音声なし"]

    by_score = client.videos(sort="score", order="desc")
    assert [v["score"] for v in by_score] == [90, 55, 20, None, None]
    assert [v["score"] for v in client.videos(sort="score")][:3] == [20, 55, 90]
    assert sorted(v["score"] for v in client.videos(score_min=50)) == [55, 90]
    assert [v["score"] for v in client.videos(score_min=30, score_max=60)] == [55]


def test_title_edit_does_not_rename_file(client, library):
    names = sorted(p.name for p in library.iterdir())
    video = client.by_title("四色")
    r = put(client, video["video_id"], title="新しい表示名", memo="")
    assert r.json()["title"] == "新しい表示名"
    assert r.json()["relative_path"] == "四色.mp4"
    assert sorted(p.name for p in library.iterdir()) == names
    assert put(client, video["video_id"], title="  ", memo="").status_code == 400


def test_video_stream_supports_range(client, library):
    video = client.by_title("四色")
    size = (library / "四色.mp4").stat().st_size
    full = client.http.get(f"/media/video/{video['video_id']}")
    assert full.status_code == 200
    assert full.headers["content-type"] == "video/mp4"
    assert len(full.content) == size
    part = client.http.get(f"/media/video/{video['video_id']}",
                           headers={"Range": "bytes=100-199"})
    assert part.status_code == 206
    assert part.headers["content-range"] == f"bytes 100-199/{size}"
    assert part.content == (library / "四色.mp4").read_bytes()[100:200]


def test_a03_handover_with_folder_and_db_only(make_client, library, tmp_path):
    client = make_client()
    client.setup(library, tmp_path / "r.sqlite3")
    genre = client.http.post("/api/genres", json={"name": "テスト用"}).json()
    extra = client.http.post("/api/genres", json={"name": "二つ目"}).json()
    person = client.http.post("/api/names", json={"name": "山田 太郎"}).json()
    second = client.http.post("/api/names", json={"name": "Alice"}).json()
    people = {person["name_id"]: "山田 太郎", second["name_id"]: "Alice"}
    for i, v in enumerate(client.videos()):
        if i:  # 1本は未採点のまま
            put(client, v["video_id"], score=i * 20, memo=f"評価{i}\n改行つき",
                genre_ids=[genre["genre_id"], extra["genre_id"]][: i % 3],
                name_ids=[person["name_id"], second["name_id"]][: (i + 1) % 3])
    genres = {g["genre_id"]: g["name"] for g in client.http.get("/api/genres").json()}
    expected = []
    for v in client.videos(status="all"):
        d = client.http.get(f"/api/videos/{v['video_id']}").json()
        expected.append({"video_id": d["video_id"], "relative_path": d["relative_path"],
                         "score": d["score"], "memo": d["memo"],
                         "genres": sorted(genres[g] for g in d["genre_ids"]),
                         "names": sorted(people[n] for n in d["name_ids"])})
    snapshot = Path(client.http.post("/api/backup").json()["path"])
    client.close()  # 旧アプリは動かさない

    # 動画フォルダとDBの2点だけを，別の場所に置く（設定・キャッシュは持ち込まない）
    new_home = tmp_path / "new_system"
    new_home.mkdir()
    shutil.copytree(library, new_home / "引っ越し先の動画")
    shutil.copy(snapshot, new_home / "handover.sqlite3")
    (new_home / "expected.json").write_text(
        json.dumps(expected, ensure_ascii=False), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-I", str(ROOT / "tools" / "verify_handover.py"),
         "--videos", str(new_home / "引っ越し先の動画"),
         "--db", str(new_home / "handover.sqlite3"),
         "--expect", str(new_home / "expected.json"), "--edit"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report == {"ok": True, "problems": [], "schema_version": "3", "videos": 5,
                      "located": 5, "matched": True, "played": True, "edited": True}

    # 検証プログラムが編集したDBを，このアプリでも引き続き開いて採点できる
    again = make_client(tmp_path / "config2")
    again.setup(new_home / "引っ越し先の動画", new_home / "handover.sqlite3", create=False)
    assert again.http.get("/api/state").json()["counts"]["present"] == 5
    edited = [v for v in again.videos() if v["score"] == 42]
    assert len(edited) == 1
    detail = again.http.get(f"/api/videos/{edited[0]['video_id']}").json()
    assert detail["memo"] == "引継ぎ後に編集\n2行目"


def test_names_work_like_genres(make_client, library, tmp_path):
    client = make_client()
    client.setup(library, tmp_path / "r.sqlite3")
    a = client.http.post("/api/names", json={"name": "山田 太郎"}).json()
    b = client.http.post("/api/names", json={"name": "Alice"}).json()
    assert client.http.post("/api/names", json={"name": "Alice"}).status_code == 409
    assert client.http.post("/api/names", json={"name": " "}).status_code == 400
    genre = client.http.post("/api/genres", json={"name": "Alice"}).json()  # ジャンルとは別の一覧
    one, two, three = client.videos()[:3]

    # 名前だけでも評価として保存できる．複数付けられる．ジャンルとは独立
    assert put(client, one["video_id"], name_ids=[a["name_id"], b["name_id"]], memo="").status_code == 200
    assert put(client, two["video_id"], name_ids=[b["name_id"]],
               genre_ids=[genre["genre_id"]], score=50, memo="").status_code == 200
    assert put(client, three["video_id"], name_ids=[9999], memo="").status_code == 400
    client.close()

    again = make_client()
    saved = again.http.get(f"/api/videos/{one['video_id']}").json()
    assert saved["name_ids"] == sorted([a["name_id"], b["name_id"]]) and saved["genre_ids"] == []
    saved = again.http.get(f"/api/videos/{two['video_id']}").json()
    assert (saved["name_ids"], saved["genre_ids"], saved["score"]) == (
        [b["name_id"]], [genre["genre_id"]], 50)
    assert again.http.get("/api/names").json() == [
        {"name_id": a["name_id"], "name": "山田 太郎", "video_count": 1},
        {"name_id": b["name_id"], "name": "Alice", "video_count": 2}]

    # 絞り込みと検索
    ids = lambda **kw: {v["video_id"] for v in again.videos(**kw)}  # noqa: E731
    assert ids(name=str(b["name_id"])) == {one["video_id"], two["video_id"]}
    assert ids(name=str(a["name_id"])) == {one["video_id"]}
    assert len(ids(name="none")) == 3
    assert ids(name=str(b["name_id"]), genre=str(genre["genre_id"])) == {two["video_id"]}
    assert ids(q="山田") == {one["video_id"]}
    assert ids(q="alice") == {one["video_id"], two["video_id"]}
    assert again.http.get("/api/videos", params={"name": "x"}).status_code == 400

    # 並べ替え，名前の変更，削除
    r = again.http.put("/api/names/order", json={"ids": [b["name_id"], a["name_id"]]})
    assert [n["name"] for n in r.json()] == ["Alice", "山田 太郎"]
    assert again.http.put(f"/api/names/{a['name_id']}", json={"name": "山田 花子"}).status_code == 200
    assert ids(q="花子") == {one["video_id"]}
    assert again.http.delete(f"/api/names/{a['name_id']}").status_code == 409  # 使用中
    # force を付けると，動画から外して削除する．得点などは変わらない
    extra = again.http.post("/api/names", json={"name": "外して消す"}).json()
    before = again.http.get(f"/api/videos/{two['video_id']}").json()
    put(again, two["video_id"], name_ids=before["name_ids"] + [extra["name_id"]],
        genre_ids=before["genre_ids"], score=before["score"], memo=before["memo"])
    assert again.http.delete(f"/api/names/{extra['name_id']}").status_code == 409
    assert again.http.delete(
        f"/api/names/{extra['name_id']}", params={"force": "true"}).status_code == 200
    after = again.http.get(f"/api/videos/{two['video_id']}").json()
    assert after["name_ids"] == before["name_ids"]
    assert (after["score"], after["memo"], after["genre_ids"]) == (
        before["score"], before["memo"], before["genre_ids"])
    put(again, one["video_id"], name_ids=[b["name_id"]], memo="")
    assert again.http.delete(f"/api/names/{a['name_id']}").status_code == 200

    # 名前だけが付いた動画も，ファイルが消えたら評価を保持する
    put(again, one["video_id"], name_ids=[b["name_id"]], genre_ids=[], score=None, memo="")
    (library / one["relative_path"]).unlink()
    again.scan()
    kept = again.http.get(f"/api/videos/{one['video_id']}").json()
    assert kept["file_status"] == "missing" and kept["name_ids"] == [b["name_id"]]


def test_rename_file(client, library):
    """ファイル名の変更：動画IDと評価を保ったまま，実際のファイルの名前が変わる．"""
    video = client.by_title("短い")
    vid = video["video_id"]
    put(client, vid, score=80, memo="覚え書き")
    before = (library / "短い.mp4").read_bytes()

    def rename(name: str, target: str = vid):
        return client.http.put(f"/api/videos/{target}/file-name", json={"name": name})

    r = rename("  改名した短編  ")
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["video_id"], d["relative_path"], d["title"]) == (vid, "改名した短編.mp4", "改名した短編")
    assert (d["score"], d["memo"], d["file_status"]) == (80, "覚え書き", "present")
    assert not (library / "短い.mp4").exists()
    assert (library / "改名した短編.mp4").read_bytes() == before  # 内容は同じ
    assert client.http.get(f"/media/video/{vid}").status_code == 200

    # 再走査しても，別の動画として登録し直されない
    result = client.scan()["scan"]["result"]
    assert (result["added"], result["missing"], result["unchanged"]) == (0, 0, 5)
    assert client.by_title("改名した短編")["video_id"] == vid

    # 既にあるファイルは上書きしない（登録済みの動画，未登録のファイル，大文字小文字だけの違い）
    names = sorted(p.name for p in library.iterdir())
    (library / "まだ走査していない.mp4").write_bytes(b"x")
    for taken in ("四色", "まだ走査していない", "OTHER"):
        r = rename(taken)
        assert r.status_code == 409 and "既に" in r.json()["detail"], taken
    (library / "まだ走査していない.mp4").unlink()
    assert sorted(p.name for p in library.iterdir()) == names
    assert (library / "四色.mp4").stat().st_size > 1000

    # 使えない名前
    for bad in ("", "   ", ".隠す", "a/b", "a\\b", "a:b", "改\n行", "長" * 90):
        assert rename(bad).status_code == 409, bad
    assert client.http.get(f"/api/videos/{vid}").json()["relative_path"] == "改名した短編.mp4"

    # 大文字小文字だけを変える，同じ名前にする，はできる
    other = client.by_title("other")["video_id"]
    assert rename("Other", other).json()["relative_path"] == "Other.mp4"
    assert "Other.mp4" in {p.name for p in library.iterdir()}
    assert rename("Other", other).status_code == 200

    # 所在不明の動画は変えられない
    (library / "改名した短編.mp4").unlink()
    client.scan()
    assert client.http.get(f"/api/videos/{vid}").json()["file_status"] == "missing"
    assert rename("もう一度").status_code == 409
    assert rename("x", "no-such-id").status_code == 409
