"""サムネイルとホバー用プレビューの生成（A09の生成部分，A11，A14）．"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.media import plan_segments


def ffprobe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-count_packets", "-show_streams", "-show_format",
         "-of", "json", str(path)], capture_output=True, check=True).stdout
    return json.loads(out)


def color_at(path: Path, second: float) -> str:
    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-ss", str(second), "-i", str(path),
         "-frames:v", "1", "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True).stdout
    r, g, b = raw[0] > 128, raw[1] > 128, raw[2] > 128
    return {(True, False, False): "赤", (False, True, False): "緑",
            (False, False, True): "青", (True, True, False): "黄"}.get((r, g, b), "?")


@pytest.mark.parametrize("duration, expected", [
    (65, [(i * 6.5, 2) for i in range(10)]),
    (600, [(t, 2) for t in range(0, 600, 60)]),
    (7200, [(t, 2) for t in range(0, 7200, 720)]),
    (30, [(t, 2) for t in range(0, 30, 3)]),
    (20, [(0, 20)]),   # 1区間が2秒以下なら全長と同じ
    (8, [(0, 8)]),
    (1, [(0, 1)]),
    (None, []),
    (0, []),
])
def test_plan_segments(duration, expected):
    got = [(round(s, 3), round(l, 3)) for s, l in plan_segments(duration)]
    assert got == [(float(s), float(l)) for s, l in expected]


def test_a09_preview_of_four_color_video(client):
    client.wait_media()
    video = client.by_title("四色")
    assert video["poster"] and video["preview"]
    cache = client.app.state.rt.cache
    preview = cache.media_path("preview", video["video_id"])
    info = ffprobe(preview)
    streams = info["streams"]
    assert [s["codec_type"] for s in streams] == ["video"]  # 音声トラックは0本
    v = streams[0]
    assert v["codec_name"] == "h264"
    assert (v["width"], v["height"]) == (320, 180)
    assert v["r_frame_rate"] == "12/1"
    assert int(v["nb_read_packets"]) == 240
    assert abs(float(info["format"]["duration"]) - 20.0) < 0.01
    # 65秒を10等分した 0，6.5，13，…，58.5秒からの各2秒が，この順に並ぶ．
    # 原本は 0〜20秒が赤，20〜40秒が緑，40〜60秒が青，60秒〜が黄
    assert [color_at(preview, t) for t in (1, 3, 5, 9, 11, 15, 17)] == [
        "赤", "赤", "赤", "緑", "緑", "青", "青"]
    # 区間の途中で色が変わる場面：19.5秒〜，39秒〜，58.5秒〜
    assert [color_at(preview, t) for t in (6.2, 7.0, 12.4, 13.5, 18.5, 19.8)] == [
        "赤", "緑", "緑", "青", "青", "黄"]
    meta = cache.read_meta("preview", video["video_id"])
    assert meta["segments"] == [
        {"preview_start": 2.0 * i, "source_start": 6.5 * i, "length": 2.0} for i in range(10)]

    r = client.http.get(f"/media/preview/{video['video_id']}")
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert r.content == preview.read_bytes()
    part = client.http.get(f"/media/preview/{video['video_id']}",
                           headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100
    poster = client.http.get(f"/media/poster/{video['video_id']}")
    assert poster.status_code == 200 and poster.content[:2] == b"\xff\xd8"


def test_regenerate_rebuilds_previews_and_keeps_everything_else(client, library):
    client.wait_media()
    cache = client.app.state.rt.cache
    video = client.by_title("四色")
    r = client.http.put(f"/api/videos/{video['video_id']}/evaluation",
                        json={"score": 70, "memo": "作り直しても残る"})
    assert r.status_code == 200
    originals = {p.name: p.read_bytes() for p in library.iterdir()}
    posters = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in cache.posters.glob("*.jpg")}
    previews = {p.name: p.stat().st_ino for p in cache.previews.glob("*.mp4")}
    assert len(posters) == 5 and len(previews) == 5
    # 壊れた記録（失敗扱い）も作り直しの対象になる
    broken = cache.meta_path("preview", video["video_id"])
    broken.write_text('{"status": "failed"}')

    # プレビューだけ：静止画は同じファイルのまま
    r = client.http.post("/api/media/regenerate", json={"kind": "preview"})
    assert r.status_code == 200 and r.json() == {"removed": 5}
    media = client.wait_media()
    assert media["previews_ready"] == 5 and media["previews_failed"] == 0
    after = {p.name: p.stat().st_ino for p in cache.previews.glob("*.mp4")}
    assert after.keys() == previews.keys()
    assert all(after[name] != previews[name] for name in previews)  # 新しく作ったファイル
    assert {p.name: (p.stat().st_mtime_ns, p.read_bytes())
            for p in cache.posters.glob("*.jpg")} == posters
    assert all(v["poster"] and v["preview"] for v in client.videos())

    # 両方
    r = client.http.post("/api/media/regenerate", json={"kind": "all"})
    assert r.json() == {"removed": 10}
    media = client.wait_media()
    assert media["posters_ready"] == 5 and media["previews_ready"] == 5
    assert all(p.stat().st_mtime_ns != posters[p.name][0] for p in cache.posters.glob("*.jpg"))

    # 原本と評価は変わらない
    assert {p.name: p.read_bytes() for p in library.iterdir()} == originals
    kept = client.http.get(f"/api/videos/{video['video_id']}").json()
    assert (kept["score"], kept["memo"]) == (70, "作り直しても残る")
    assert client.http.post("/api/media/regenerate", json={"kind": "x"}).status_code == 422
    assert not list(cache.tmp.iterdir())


def test_cache_location_can_be_chosen_and_existing_cache_moves(make_client, library, tmp_path):
    client = make_client()
    db_path = tmp_path / "r.sqlite3"
    client.setup(library, db_path)
    client.wait_media()
    state = client.http.get("/api/state").json()
    default_root = client.config.default_cache_root
    assert state["cache_dir_is_default"] is True and state["cache_dir"] == str(default_root)
    video = client.by_title("四色")
    old_preview = client.app.state.rt.cache.media_path("preview", video["video_id"])
    inode = old_preview.stat().st_ino
    evaluation = {"score": 65, "memo": "場所を変えても残る"}
    client.http.put(f"/api/videos/{video['video_id']}/evaluation", json=evaluation)

    def apply(cache_dir):
        return client.http.post("/api/settings", json={
            "video_dir": str(library), "db_path": str(db_path), "cache_dir": cache_dir})

    # 使えない場所は理由を示して断り，設定を変えない
    (tmp_path / "file.txt").write_text("x")
    for bad, word in ((str(library), "動画フォルダの外"), (str(library / "sub"), "動画フォルダの外"),
                      ("relative/dir", "絶対パス"), (str(tmp_path / "file.txt"), "フォルダを指定"),
                      (str(tmp_path / "no" / "such"), "親フォルダ")):
        r = apply(bad)
        assert r.status_code == 400 and word in r.json()["detail"], bad
    assert client.http.get("/api/state").json()["cache_dir_is_default"] is True
    assert not (library / "sub").exists()

    # 指定した場所へ，作成済みのサムネイルとプレビューを移す（作り直さない）
    chosen = tmp_path / "自分で決めた場所"
    assert apply(str(chosen)).status_code == 200
    client.wait_scan()
    media = client.wait_media()
    state = client.http.get("/api/state").json()
    assert (state["cache_dir"], state["cache_dir_is_default"]) == (str(chosen), False)
    assert media["posters_ready"] == 5 and media["previews_ready"] == 5
    new_preview = client.app.state.rt.cache.media_path("preview", video["video_id"])
    assert chosen in new_preview.parents and new_preview.stat().st_ino == inode
    assert not old_preview.exists() and not list(default_root.glob("*/previews/*.mp4"))
    assert len(list(chosen.glob("*/posters/*.jpg"))) == 5
    assert client.http.get(f"/media/preview/{video['video_id']}").status_code == 200
    saved = client.http.get(f"/api/videos/{video['video_id']}").json()
    assert (saved["score"], saved["memo"]) == (65, "場所を変えても残る")
    client.close()

    # 再起動後も同じ場所を使う．cache_dir を送らない要求では場所を変えない
    again = make_client()
    assert again.http.get("/api/state").json()["cache_dir"] == str(chosen)
    again.setup(library, db_path, create=False)
    assert again.http.get("/api/state").json()["cache_dir"] == str(chosen)
    assert again.wait_media()["previews_ready"] == 5

    # 空欄で既定の場所に戻すと，また移す
    r = again.http.post("/api/settings", json={
        "video_dir": str(library), "db_path": str(db_path), "cache_dir": ""})
    assert r.status_code == 200
    again.wait_scan()
    again.wait_media()
    assert again.http.get("/api/state").json()["cache_dir_is_default"] is True
    assert len(list(default_root.glob("*/previews/*.mp4"))) == 5
    assert not list(chosen.glob("*/previews/*.mp4"))


def test_preview_shapes(client):
    client.wait_media()
    cache = client.app.state.rt.cache
    expect = {
        "縦": (180, 320, 20.0),     # 30秒 → 3秒ごとに2秒ずつ．縦横比を維持
        "短い": (320, 180, 8.0),    # 20秒以下 → 全長
        "音声なし": (320, 180, 20.0),
        "other": (160, 90, 5.0),    # 拡大はしない
    }
    for title, (w, h, seconds) in expect.items():
        video = client.by_title(title)
        info = ffprobe(cache.media_path("preview", video["video_id"]))
        v = info["streams"][0]
        assert len(info["streams"]) == 1
        assert (v["width"], v["height"]) == (w, h), title
        assert abs(float(info["format"]["duration"]) - seconds) < 0.05, title
        assert v["r_frame_rate"] == "12/1"
    assert not list(cache.tmp.iterdir())  # 一時ファイルを残さない


def test_a11_usable_while_generating_and_counts_match(make_client, library, tmp_path):
    client = make_client()
    client.setup(library, tmp_path / "r.sqlite3")
    # 生成完了を待たずに，一覧・採点・本編の配信を使える
    videos = client.videos()
    assert len(videos) == 5
    r = client.http.put(f"/api/videos/{videos[0]['video_id']}/evaluation",
                        json={"score": 77, "memo": "生成中に採点"})
    assert r.status_code == 200
    assert client.http.get(f"/media/video/{videos[0]['video_id']}").status_code == 200
    media = client.wait_media()
    assert (media["videos"], media["posters_ready"], media["previews_ready"]) == (5, 5, 5)
    after = client.videos()
    assert [v["video_id"] for v in after] == [v["video_id"] for v in videos]
    assert after[0]["score"] == 77


def test_a14_incomplete_or_failed_generation_is_never_served(client, library):
    client.wait_media()
    cache = client.app.state.rt.cache
    video = client.by_title("短い")
    vid = video["video_id"]

    # 完了の記録がない生成物（中断を想定）は完成品として扱わない
    cache.meta_path("preview", vid).unlink()
    cache.forget(vid)
    assert client.http.get(f"/media/preview/{vid}").status_code == 404
    assert client.by_title("短い")["preview"] is False
    # 次の機会に作り直される
    client.app.state.rt.worker.wake()
    client.wait_media()
    assert client.by_title("短い")["preview"] is True

    # 壊れた動画：登録はされ，静止画のまま一覧と採点を続けられる
    (library / "壊れている.mp4").write_bytes(b"this is not a video" * 100)
    client.scan()
    media = client.wait_media()
    assert media["posters_failed"] == 1 and media["previews_failed"] == 1
    broken = client.by_title("壊れている")
    assert broken["poster"] is False and broken["preview"] is False
    assert broken["duration_seconds"] is None
    assert client.http.get(f"/media/preview/{broken['video_id']}").status_code == 404
    r = client.http.put(f"/api/videos/{broken['video_id']}/evaluation",
                        json={"score": 60, "memo": "再生できない"})
    assert r.status_code == 200
    # 失敗を覚えているので，同じ原本で作り直しを繰り返さない
    client.app.state.rt.worker.wake()
    assert client.wait_media()["previews_failed"] == 1
