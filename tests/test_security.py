"""端末内限定動作（A06の自動化できる部分，A16）．"""

from __future__ import annotations

import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from conftest import BASE_URL, HEADERS, PORT, ROOT


def test_a16_host_and_origin_are_checked(client):
    ok = client.http.get("/api/state")
    assert ok.status_code == 200
    assert "default-src 'self'" in ok.headers["content-security-policy"]
    assert ok.headers["x-content-type-options"] == "nosniff"
    for host in ("evil.example", f"192.168.1.5:{PORT}", "127.0.0.1:9999", "127.0.0.1"):
        assert client.http.get("/api/state", headers={"Host": host}).status_code == 403
    assert client.http.get(
        "/api/state", headers={"Host": f"localhost:{PORT}"}).status_code == 200
    for origin in ("https://evil.example", "http://127.0.0.1:9999", "null"):
        r = client.http.post("/api/scan", headers={"Origin": origin})
        assert r.status_code == 403
    r = client.http.post("/api/scan", headers={"Origin": BASE_URL})
    assert r.status_code == 200
    client.wait_scan()


def test_a16_session_token_is_required(client):
    video = client.videos()[0]
    token = client.config.token()
    cookie = f"vr_session_{PORT}"
    paths = ["/api/state", "/api/videos", f"/media/video/{video['video_id']}",
             f"/media/poster/{video['video_id']}"]
    client.http.cookies.clear()
    try:
        for path in paths:
            assert client.http.get(path).status_code == 401
        assert client.http.get("/").status_code == 401
        client.http.cookies.set(cookie, "x" * len(token))
        assert client.http.get("/api/state").status_code == 401
        client.http.cookies.clear()
        assert client.http.get("/?token=wrong").status_code == 401
        # 正しい合言葉でだけCookieが発行される
        r = client.http.get(f"/?token={token}")
        assert r.status_code == 200
        set_cookie = r.headers["set-cookie"]
        assert "HttpOnly" in set_cookie and "SameSite=strict" in set_cookie
        assert token not in r.text
        assert client.http.get("/api/state").status_code == 200
    finally:
        client.http.cookies.clear()
        client.http.cookies.set(cookie, token)

    # 状態を変える操作は，画面が付ける専用ヘッダがなければ拒否する
    r = client.http.put(f"/api/videos/{video['video_id']}/evaluation",
                        json={"score": 1, "memo": ""},
                        headers={"X-Requested-With": "other"})
    assert r.status_code == 403
    assert client.http.get(f"/api/videos/{video['video_id']}").json()["score"] is None


def test_a16_only_registered_videos_inside_folder_are_served(client, library, tmp_path):
    secret = tmp_path / "secret.mp4"
    shutil.copy(library / "other.mp4", secret)
    for bad in ("../secret.mp4", "..%2Fsecret.mp4", "%2e%2e%2fsecret.mp4",
                str(secret), "other.mp4", "ratings.sqlite3"):
        assert client.http.get(f"/media/video/{bad}").status_code == 404
    for path in ("/media/", "/media/video/", "/api/../../etc/passwd",
                 "/..%2F..%2Fetc%2Fpasswd", "/r.sqlite3", "/data/ratings.sqlite3"):
        assert client.http.get(path).status_code in (401, 404)

    # DBが書き換えられて領域外を指していても配信しない
    video = client.by_title("other")
    db_path = client.config.db_path
    for rel in ("../secret.mp4", str(secret), "sub/../../secret.mp4"):
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE videos SET relative_path = ? WHERE video_id = ?",
                     (rel, video["video_id"]))
        conn.commit()
        conn.close()
        assert client.http.get(f"/media/video/{video['video_id']}").status_code == 404

    # 登録後にシンボリックリンクへ差し替えられても，領域外は配信しない
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE videos SET relative_path = 'other.mp4' WHERE video_id = ?",
                 (video["video_id"],))
    conn.commit()
    conn.close()
    assert client.http.get(f"/media/video/{video['video_id']}").status_code == 200
    (library / "other.mp4").unlink()
    os.symlink(secret, library / "other.mp4")
    assert client.http.get(f"/media/video/{video['video_id']}").status_code == 404


def test_no_api_docs_or_file_listing(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.http.get(path).status_code == 404


def _lan_address() -> str | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # UDPなので実際には何も送らない
        address = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if address.startswith("127.") else address


def _sockets(pid: int) -> list[str]:
    pids = [str(pid)]
    children = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True)
    pids += children.stdout.split()
    out = subprocess.run(["lsof", "-nP", "-a", "-i", "-p", ",".join(pids)],
                         capture_output=True, text=True).stdout
    return [line for line in out.splitlines()[1:] if line.strip()]


def test_a06_listens_on_loopback_only_and_makes_no_outbound_connection(library, tmp_path):
    """実際に起動し，待受がループバックだけで，外向きの接続を持たないことを確かめる．"""
    port = 18765
    env = dict(os.environ, VIDEO_RATER_CONFIG_DIR=str(tmp_path / "config"),
               VIDEO_RATER_PORT=str(port), VIDEO_RATER_NO_BROWSER="1")
    proc = subprocess.Popen([sys.executable, "-m", "app"], cwd=ROOT / "backend", env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        url = None
        for _ in range(3):
            line = proc.stdout.readline()
            found = re.search(r"http://127\.0\.0\.1:\d+/\?token=\S+", line)
            if found:
                url = found.group(0)
                break
        assert url, "起動時のURLが表示されない"
        base = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=base, headers=HEADERS) as http:
            for _ in range(100):
                try:
                    if http.get(url).status_code == 200:
                        break
                except httpx.TransportError:
                    time.sleep(0.1)
            r = http.post("/api/settings", json={
                "video_dir": str(library), "db_path": str(tmp_path / "r.sqlite3"),
                "create_db": True})
            assert r.status_code == 200, r.text

            seen: set[str] = set()
            deadline = time.time() + 120
            while time.time() < deadline:
                seen.update(_sockets(proc.pid))
                state = http.get("/api/state").json()
                m = state["media"]
                if (not state["scan"]["running"] and m["state"] == "idle"
                        and m["previews_ready"] + m["previews_failed"] >= 5):
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("生成が終わらない")
            video = http.get("/api/videos").json()[0]
            assert http.get(f"/media/video/{video['video_id']}").status_code == 200
            assert http.put(f"/api/videos/{video['video_id']}/evaluation",
                            json={"score": 5, "memo": "通信の確認"}).status_code == 200
            assert http.get("/media/video/none").status_code == 404  # エラー発生時
            seen.update(_sockets(proc.pid))

        # 観測したソケットは，すべてループバックの待受かループバック同士の接続
        assert seen, "待受ソケットを観測できない"
        for line in seen:
            name = line.split()[8]
            assert "TCP" in line and name.startswith(f"127.0.0.1:{port}"), line
            if "->" in name:
                assert name.split("->")[1].startswith("127.0.0.1:"), line

        lan = _lan_address()
        if lan:
            with pytest.raises(OSError):
                socket.create_connection((lan, port), timeout=2).close()
        for address in ("::1",):
            with pytest.raises(OSError):
                socket.create_connection((address, port), timeout=2).close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_frontend_bundle_has_no_external_resources():
    """同梱した画面が，外部のスクリプト・フォント・画像などを参照しない．"""
    dist = ROOT / "frontend" / "dist"
    if not dist.is_dir():
        pytest.skip("frontend/dist がまだない")
    html = (dist / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"""(?:src|href)\s*=\s*["'](?:https?:)?//""", html)
    # ライブラリ内の文字列として含まれるだけで，読み込みには使われないもの
    harmless = ("http://www.w3.org/", "https://react.dev/", "https://reactjs.org/")
    for path in dist.rglob("*"):
        if path.suffix not in (".js", ".css", ".html"):
            continue
        text = path.read_text(encoding="utf-8")
        for url in re.findall(r"https?://[^\s\"'`)<>\\]+", text):
            assert url.startswith(harmless), f"{path.name}: {url}"
        assert "@import" not in text or path.suffix != ".css"


SANDBOX_PROFILE = """(version 1)
(allow default)
(deny network*)
(allow network-bind (local ip "localhost:*"))
(allow network-inbound (local ip "localhost:*"))
(allow network-outbound (remote ip "localhost:*"))
"""


def test_a05_everything_works_with_external_network_denied(library, tmp_path):
    """OSのサンドボックスでループバック以外の通信を禁止した状態で，
    新規起動・初回走査・生成・再生・採点・再起動・引継ぎまで完了することを確かめる．"""
    if sys.platform != "darwin" or not shutil.which("sandbox-exec"):
        pytest.skip("sandbox-exec がない")
    sandbox = ["sandbox-exec", "-p", SANDBOX_PROFILE]
    blocked = subprocess.run(
        sandbox + [sys.executable, "-c",
                   "import socket; socket.create_connection(('1.1.1.1', 53), 3)"],
        capture_output=True, text=True)
    assert blocked.returncode != 0, "サンドボックスが外向き通信を止めていない"

    port = 18767
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, VIDEO_RATER_CONFIG_DIR=str(tmp_path / "config"),
               VIDEO_RATER_PORT=str(port), VIDEO_RATER_NO_BROWSER="1")
    db_path = tmp_path / "r.sqlite3"

    def launch():
        proc = subprocess.Popen(sandbox + [sys.executable, "-m", "app"],
                                cwd=ROOT / "backend", env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        url = None
        for _ in range(3):
            found = re.search(r"http://\S+token=\S+", proc.stdout.readline())
            if found:
                url = found.group(0)
                break
        assert url, "起動しない"
        http = httpx.Client(base_url=base, headers=HEADERS, timeout=30)
        for _ in range(100):
            try:
                if http.get(url).status_code == 200:
                    break
            except httpx.TransportError:
                time.sleep(0.1)
        return proc, http

    def stop(proc, http):
        http.close()
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()

    def wait_ready(http):
        deadline = time.time() + 180
        while time.time() < deadline:
            state = http.get("/api/state").json()
            m = state["media"]
            if (not state["scan"]["running"] and m["state"] == "idle"
                    and m["posters_ready"] == 5 and m["previews_ready"] == 5):
                return state
            time.sleep(0.1)
        raise AssertionError("生成が終わらない")

    proc, http = launch()
    try:
        r = http.post("/api/settings", json={
            "video_dir": str(library), "db_path": str(db_path), "create_db": True})
        assert r.status_code == 200, r.text
        assert wait_ready(http)["counts"]["total"] == 5
        ui = http.get("/")
        if (ROOT / "frontend" / "dist").is_dir():
            assert ui.status_code == 200 and "video_rater" in ui.text
        video = http.get("/api/videos").json()[0]
        vid = video["video_id"]
        assert http.get(f"/media/video/{vid}",
                        headers={"Range": "bytes=0-999"}).status_code == 206
        assert http.get(f"/media/preview/{vid}").status_code == 200
        assert http.put(f"/api/videos/{vid}/evaluation",
                        json={"score": 64, "memo": "オフラインで採点"}).status_code == 200
    finally:
        stop(proc, http)

    proc, http = launch()  # 再起動
    try:
        wait_ready(http)
        saved = http.get(f"/api/videos/{vid}").json()
        assert (saved["score"], saved["memo"]) == (64, "オフラインで採点")
        snapshot = http.post("/api/backup").json()["path"]
    finally:
        stop(proc, http)

    # 引継ぎの検証も，外部通信なしで完了する
    result = subprocess.run(
        sandbox + [sys.executable, "-I", str(ROOT / "tools" / "verify_handover.py"),
                   "--videos", str(library), "--db", snapshot, "--edit"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
