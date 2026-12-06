"""走査・再走査，欠損，再対応付け（A01，A04，A07，A12，A13）．"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from pathlib import Path

import make_videos


def digest(folder: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.iterdir()) if p.is_file()}


def rate(client, video_id, **body):
    r = client.http.put(f"/api/videos/{video_id}/evaluation", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_a01_thousand_videos(tmp_path, make_client):
    folder = tmp_path / "videos"
    make_videos.many(folder, 1000)
    client = make_client()
    state = client.setup(folder, tmp_path / "r.sqlite3")
    assert state["counts"]["total"] == 1000
    assert state["scan"]["result"]["added"] == 1000

    videos = client.videos()
    assert len(videos) == 1000
    assert len({v["video_id"] for v in videos}) == 1000
    rated = {}
    for i, v in enumerate(videos[:20]):
        rate(client, v["video_id"], score=60 + i * 2, memo=f"メモ{i}")
        rated[v["video_id"]] = 60 + i * 2

    state = client.scan()
    assert state["counts"]["total"] == 1000
    assert state["scan"]["result"]["added"] == 0
    assert state["scan"]["result"]["unchanged"] == 1000

    shutil.copy(folder / "動画_0000.mp4", folder / "追加.mp4")
    with open(folder / "追加.mp4", "ab") as f:
        f.write(make_videos.distinct_copy(b"", 99999))
    state = client.scan()
    assert state["counts"]["total"] == 1001
    assert state["scan"]["result"]["added"] == 1
    after = {v["video_id"]: v for v in client.videos()}
    assert len(after) == 1001
    assert all(after[i]["score"] == s for i, s in rated.items())
    new = [v for v in after.values() if v["title"] == "追加"]
    assert len(new) == 1 and new[0]["score"] is None

    # 一覧と検索の応答（暫定目標2秒）．サムネイル生成中でも測る．
    for params in ({}, {"q": "動画_09"}, {"rated": "unrated", "sort": "score"}):
        start = time.perf_counter()
        client.videos(**params)
        assert time.perf_counter() - start < 2.0


def test_rescan_keeps_ids_and_touch_is_not_a_new_video(client, library):
    before = {v["relative_path"]: v["video_id"] for v in client.videos()}
    os.utime(library / "四色.mp4", (1_600_000_000, 1_600_000_000))
    state = client.scan()
    assert state["scan"]["result"]["updated"] == 1
    assert state["scan"]["result"]["added"] == 0
    assert {v["relative_path"]: v["video_id"] for v in client.videos()} == before


def test_symlink_and_non_video_are_ignored(client, library, tmp_path, sources):
    outside = tmp_path / "outside.mp4"
    shutil.copy(sources["short"], outside)
    os.symlink(outside, library / "link.mp4")
    (library / "notes.txt").write_text("x")
    (library / ".hidden.mp4").write_bytes(b"x")
    (library / "sub").mkdir()
    shutil.copy(sources["short"], library / "sub" / "inner.mp4")
    state = client.scan()
    assert state["scan"]["result"]["added"] == 0
    assert state["counts"]["total"] == 5


def test_a04_rename_then_relink(client, library):
    video = client.by_title("四色")
    old_id = video["video_id"]
    rate(client, old_id, score=85, memo="名前を変える前の評価")
    (library / "四色.mp4").rename(library / "改名後.mp4")
    state = client.scan()
    assert state["scan"]["result"]["missing"] == 1
    assert state["counts"]["missing"] == 1

    lost = client.http.get(f"/api/videos/{old_id}").json()
    assert lost["file_status"] == "missing"
    assert (lost["score"], lost["memo"]) == (85, "名前を変える前の評価")
    assert [v["video_id"] for v in client.videos(status="missing")] == [old_id]
    assert client.http.get(f"/media/video/{old_id}").status_code == 404

    new = client.by_title("改名後")
    assert new["score"] is None  # 自動では評価を移さない
    candidates = client.http.get(f"/api/videos/{old_id}/relink-candidates").json()
    assert candidates[0]["video_id"] == new["video_id"]
    assert candidates[0]["same_content"] is True

    r = client.http.post(f"/api/videos/{old_id}/relink",
                         json={"target_video_id": new["video_id"]})
    assert r.status_code == 200, r.text
    linked = r.json()
    assert linked["file_status"] == "present"
    assert linked["relative_path"] == "改名後.mp4"
    assert (linked["score"], linked["memo"], linked["title"]) == (
        85, "名前を変える前の評価", "四色")
    assert client.http.get(f"/media/video/{old_id}").status_code == 200
    assert client.http.get(f"/api/videos/{new['video_id']}").status_code == 404
    assert client.scan()["counts"] == {"total": 5, "present": 5, "missing": 0,
                                       "unrated": 4}


def test_a12_same_name_different_content(client, library, sources):
    old = client.by_title("短い")
    rate(client, old["video_id"], score=60, memo="差し替え前")
    shutil.copy(sources["tall"], library / "短い.mp4")
    state = client.scan()
    assert state["scan"]["result"]["replaced"] == 1
    assert state["scan"]["result"]["added"] == 1

    kept = client.http.get(f"/api/videos/{old['video_id']}").json()
    assert kept["file_status"] == "replaced"
    assert (kept["score"], kept["memo"]) == (60, "差し替え前")
    current = [v for v in client.videos() if v["relative_path"] == "短い.mp4"]
    assert len(current) == 1
    assert current[0]["video_id"] != old["video_id"]
    assert current[0]["score"] is None and current[0]["has_memo"] is False

    # 元の内容を同じ名前で戻すと，元のIDと評価に戻る
    shutil.copy(sources["short"], library / "短い.mp4")
    client.scan()
    assert client.http.get(f"/api/videos/{old['video_id']}").json()["file_status"] == "present"


def test_a13_ambiguous_cases_are_not_auto_resolved(client, library, tmp_path):
    video = client.by_title("other")
    rate(client, video["video_id"], score=63)
    other = client.by_title("縦")
    rate(client, other["video_id"], score=64)

    # 同一内容の重複は統合しない
    shutil.copy(library / "other.mp4", library / "other_copy.mp4")
    state = client.scan()
    assert state["counts"]["total"] == 6
    copy = client.by_title("other_copy")
    assert copy["video_id"] != video["video_id"] and copy["score"] is None

    # 評価のある動画へは再対応付けしない
    r = client.http.post(f"/api/videos/{video['video_id']}/relink",
                         json={"target_video_id": other["video_id"]})
    assert r.status_code == 409

    # フォルダ未接続は，個別ファイルの消失として扱わない
    moved = tmp_path / "away"
    library.rename(moved)
    assert client.http.get("/api/state").json()["folder_available"] is False
    assert client.http.post("/api/scan").status_code == 409
    state = client.http.get("/api/state").json()
    assert state["counts"]["missing"] == 0 and state["counts"]["total"] == 6
    moved.rename(library)
    assert client.scan()["counts"]["missing"] == 0


def test_a07_cache_removed_and_folder_moved(tmp_path, make_client, library):
    originals = digest(library)
    db_path = tmp_path / "r.sqlite3"
    client = make_client()
    client.setup(library, db_path)
    for i, v in enumerate(client.videos()):
        rate(client, v["video_id"], score=60 + i * 5, memo=f"評価{i}\n2行目")
    before = {v["video_id"]: (v["relative_path"], v["score"]) for v in client.videos()}
    client.wait_media()
    cache = client.config.cache_root
    assert list(cache.rglob("*.jpg"))
    client.close()

    shutil.rmtree(cache)
    new_place = tmp_path / "moved" / "videos2"
    new_place.parent.mkdir()
    library.rename(new_place)

    again = make_client()
    state = again.http.get("/api/state").json()
    assert state["folder_available"] is False
    assert state["counts"]["total"] == 5  # 評価は全件保持
    assert again.http.post("/api/scan").status_code == 409

    again.setup(new_place, db_path, create=False)
    after = {v["video_id"]: (v["relative_path"], v["score"]) for v in again.videos()}
    assert after == before
    media = again.wait_media()
    assert media["posters_ready"] == 5 and media["previews_ready"] == 5
    assert all(v["poster"] and v["preview"] for v in again.videos())
    assert digest(new_place) == originals  # 原本は変化しない


def test_unrated_videos_leave_no_trace_when_removed_or_renamed(client, library, sources):
    rated = client.by_title("四色")
    rate(client, rated["video_id"], memo="メモだけでも評価として残す")
    (library / "縦.mp4").rename(library / "縦2.mp4")       # 未採点を改名
    (library / "other.mp4").unlink()                        # 未採点を削除
    shutil.copy(sources["tall"], library / "短い.mp4")       # 未採点を同名で差し替え
    (library / "四色.mp4").rename(library / "四色2.mp4")   # 評価ありを改名
    state = client.scan()
    result = state["scan"]["result"]
    assert (result["removed"], result["missing"], result["replaced"]) == (3, 1, 0)
    assert state["counts"] == {"total": 5, "present": 4, "missing": 1, "unrated": 4}
    assert [v["video_id"] for v in client.videos(status="missing")] == [rated["video_id"]]
