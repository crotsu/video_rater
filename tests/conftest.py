"""試験の共通部品．すべて合成動画と架空の評価で行う．"""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tests"))

import make_videos  # noqa: E402
from app.config import ConfigStore  # noqa: E402
from app.main import create_app  # noqa: E402

PORT = 8765
BASE_URL = f"http://127.0.0.1:{PORT}"
HEADERS = {"X-Requested-With": "VideoRank"}


@pytest.fixture(scope="session", autouse=True)
def _trash_dir(tmp_path_factory):
    """削除の試験で，合成動画を利用者のゴミ箱に入れない．一時フォルダへ移させる．"""
    import os

    folder = tmp_path_factory.mktemp("trash")
    os.environ["VIDEORANK_TRASH_DIR"] = str(folder)
    yield folder
    os.environ.pop("VIDEORANK_TRASH_DIR", None)


@pytest.fixture(scope="session")
def sources(tmp_path_factory) -> dict[str, Path]:
    """合成動画の原型．各試験はここから複製して使う．"""
    d = tmp_path_factory.mktemp("sources")
    out = {
        "four": d / "four.mp4", "tall": d / "tall.mp4",
        "short": d / "short.mp4", "silent": d / "silent.mp4",
        "other": d / "other.mp4",
    }
    make_videos.four_color(out["four"])
    make_videos.pattern(out["tall"], 30, size="180x320")
    make_videos.pattern(out["short"], 8)
    make_videos.pattern(out["silent"], 45, audio=False)
    make_videos.pattern(out["other"], 5, size="160x90", rate=24)
    return out


@pytest.fixture
def library(tmp_path, sources) -> Path:
    """動画5本の入った動画フォルダ．"""
    folder = tmp_path / "videos"
    folder.mkdir()
    shutil.copy(sources["four"], folder / "四色.mp4")
    shutil.copy(sources["tall"], folder / "縦.mp4")
    shutil.copy(sources["short"], folder / "短い.mp4")
    shutil.copy(sources["silent"], folder / "音声なし.mp4")
    shutil.copy(sources["other"], folder / "other.mp4")
    return folder


class Client:
    """起動したアプリと，合言葉を持ったHTTPクライアント．"""

    def __init__(self, config_dir: Path, port: int = PORT):
        from fastapi.testclient import TestClient

        self.config = ConfigStore(config_dir)
        self.app = create_app(self.config, port)
        self.http = TestClient(self.app, base_url=f"http://127.0.0.1:{port}",
                               headers=HEADERS)
        self.http.__enter__()
        self.http.cookies.set(f"vr_session_{port}", self.config.token())

    def close(self) -> None:
        if self.http is not None:
            self.http.__exit__(None, None, None)
            self.http = None

    def setup(self, video_dir: Path, db_path: Path, create: bool = True) -> dict:
        r = self.http.post("/api/settings", json={
            "video_dir": str(video_dir), "db_path": str(db_path), "create_db": create})
        assert r.status_code == 200, r.text
        return self.wait_scan()

    def scan(self) -> dict:
        r = self.http.post("/api/scan")
        assert r.status_code == 200, r.text
        return self.wait_scan()

    def wait_scan(self, timeout: float = 300) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            state = self.http.get("/api/state").json()
            if not state["scan"]["running"]:
                return state
            time.sleep(0.05)
        raise AssertionError("走査が終わりません")

    def wait_media(self, timeout: float = 300) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            m = self.http.get("/api/state").json()["media"]
            total = m["videos"]
            if (m["state"] == "idle"
                    and m["posters_ready"] + m["posters_failed"] >= total
                    and m["previews_ready"] + m["previews_failed"] >= total):
                return m
            time.sleep(0.1)
        raise AssertionError(f"サムネイル・プレビューの生成が終わりません：{m}")

    def videos(self, **params) -> list[dict]:
        r = self.http.get("/api/videos", params=params)
        assert r.status_code == 200, r.text
        return r.json()

    def by_title(self, title: str) -> dict:
        return next(v for v in self.videos(status="all") if v["title"] == title)


@pytest.fixture
def make_client(tmp_path):
    clients: list[Client] = []

    def factory(config_dir: Path | None = None) -> Client:
        c = Client(config_dir or tmp_path / "config")
        clients.append(c)
        return c

    yield factory
    for c in clients:
        c.close()


@pytest.fixture
def client(make_client, library, tmp_path) -> Client:
    """動画5本を走査済みのアプリ．"""
    (tmp_path / "data").mkdir()
    c = make_client()
    c.setup(library, tmp_path / "data" / "ratings.sqlite3")
    return c
