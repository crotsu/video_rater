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
    (65, [(0, 2), (20, 2), (40, 2), (60, 2)]),
    (600, [(t, 2) for t in range(0, 600, 20)]),
    (20, [(0, 2)]),
    (8, [(0, 2)]),
    (1, [(0, 1)]),
    (60.1, [(0, 2), (20, 2), (40, 2)]),
    (61, [(0, 2), (20, 2), (40, 2), (60, 1)]),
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
    assert int(v["nb_read_packets"]) == 96
    assert abs(float(info["format"]["duration"]) - 8.0) < 0.01
    # 0，20，40，60秒からの各2秒が，この順に並ぶ
    assert [color_at(preview, t) for t in (1, 3, 5, 7)] == ["赤", "緑", "青", "黄"]
    assert [color_at(preview, t) for t in (0.1, 1.9, 2.1, 3.9, 4.1, 5.9, 6.1, 7.8)] == [
        "赤", "赤", "緑", "緑", "青", "青", "黄", "黄"]
    meta = cache.read_meta("preview", video["video_id"])
    assert meta["segments"] == [
        {"preview_start": 0.0, "source_start": 0.0, "length": 2.0},
        {"preview_start": 2.0, "source_start": 20.0, "length": 2.0},
        {"preview_start": 4.0, "source_start": 40.0, "length": 2.0},
        {"preview_start": 6.0, "source_start": 60.0, "length": 2.0},
    ]

    r = client.http.get(f"/media/preview/{video['video_id']}")
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert r.content == preview.read_bytes()
    part = client.http.get(f"/media/preview/{video['video_id']}",
                           headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100
    poster = client.http.get(f"/media/poster/{video['video_id']}")
    assert poster.status_code == 200 and poster.content[:2] == b"\xff\xd8"


def test_preview_shapes(client):
    client.wait_media()
    cache = client.app.state.rt.cache
    expect = {
        "縦": (180, 320, 4.0),      # 30秒 → 0秒と20秒．縦横比を維持
        "短い": (320, 180, 2.0),    # 20秒以下 → 冒頭2秒
        "音声なし": (320, 180, 6.0),
        "other": (160, 90, 2.0),    # 拡大はしない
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
                        json={"score": 0, "memo": "再生できない"})
    assert r.status_code == 200
    # 失敗を覚えているので，同じ原本で作り直しを繰り返さない
    client.app.state.rt.worker.wake()
    assert client.wait_media()["previews_failed"] == 1
