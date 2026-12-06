"""画面の試験（A09，A10，連続採点）．実際に起動したアプリを，Chromeで操作する．

合成動画1,005本を登録した一覧で行う．
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time

import httpx
import pytest

import make_videos
from conftest import HEADERS, ROOT

PORT = 18766
BASE = f"http://127.0.0.1:{PORT}"
MEDIA = re.compile(r"/media/(video|preview)/([^?]+)")

pytestmark = pytest.mark.skipif(
    not (ROOT / "frontend" / "dist").is_dir(), reason="frontend/dist がまだない")


@pytest.fixture(scope="module")
def server(tmp_path_factory, sources):
    tmp = tmp_path_factory.mktemp("ui")
    library = tmp / "videos"
    make_videos.many(library, 1000)
    # 名前順で先頭に来るようにして，プレビューが先に作られるようにする
    for key, name in (("four", "0_四色"), ("tall", "0_縦"), ("short", "0_短い"),
                      ("silent", "0_音声なし"), ("other", "0_other")):
        shutil.copy(sources[key], library / f"{name}.mp4")
    env = dict(os.environ, VIDEORANK_CONFIG_DIR=str(tmp / "config"),
               VIDEORANK_PORT=str(PORT), VIDEORANK_NO_BROWSER="1")
    proc = subprocess.Popen([sys.executable, "-m", "app"], cwd=ROOT / "backend", env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        url = None
        for _ in range(3):
            found = re.search(r"http://\S+token=\S+", proc.stdout.readline())
            if found:
                url = found.group(0)
                break
        assert url
        http = httpx.Client(base_url=BASE, headers=HEADERS, timeout=30)
        for _ in range(100):
            try:
                if http.get(url).status_code == 200:
                    break
            except httpx.TransportError:
                time.sleep(0.1)
        r = http.post("/api/settings", json={
            "video_dir": str(library), "db_path": str(tmp / "r.sqlite3"), "create_db": True})
        assert r.status_code == 200, r.text
        deadline = time.time() + 600
        while time.time() < deadline:
            state = http.get("/api/state").json()
            if not state["scan"]["running"]:
                head = http.get("/api/videos", params={"q": "0_"}).json()
                if len(head) == 5 and all(v["preview"] for v in head):
                    break
            time.sleep(0.5)
        else:
            raise AssertionError("プレビューの生成が終わらない")
        assert state["counts"]["total"] == 1005
        yield {"url": url, "http": http}
        http.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # Chromeがない環境
            pytest.skip(f"Chromeを起動できない: {exc}")
        yield b
        b.close()


@pytest.fixture
def page(server, browser):
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    requests: list[str] = []
    page.on("request", lambda r: requests.append(r.url))
    page.requests = requests
    page.goto(server["url"])
    page.wait_for_selector("[data-testid=card]")
    yield page
    # 画面が出した要求は，すべてこのPCのアプリ宛て
    outside = [u for u in requests if not u.startswith((BASE + "/", "data:", "blob:"))]
    context.close()
    assert outside == []


def media_requests(page) -> list[tuple[str, str]]:
    return [m.groups() for m in map(MEDIA.search, page.requests) if m]


def center(locator) -> tuple[float, float]:
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 3


def previews(page) -> int:
    return page.locator("video").count()


def test_a10_thousand_cards_no_video_loading_until_hover_settles(page):
    start = time.perf_counter()
    page.reload()
    page.wait_for_selector("[data-testid=card]")
    assert time.perf_counter() - start < 2.0  # 一覧の初期表示（暫定目標）
    assert page.get_by_test_id("count").inner_text() == "1005 件"
    cards = page.get_by_test_id("card")
    assert 10 <= cards.count() < 80  # 表示範囲だけを描画している
    page.wait_for_timeout(500)
    assert previews(page) == 0
    assert media_requests(page) == []

    # 複数のカード上を素早く通過する
    points = [center(cards.nth(i)) for i in range(5)]
    for _ in range(3):
        for x, y in points:
            page.mouse.move(x, y, steps=2)
            page.wait_for_timeout(60)
    page.mouse.move(600, 5)  # カードの外へ
    page.wait_for_timeout(700)
    assert previews(page) == 0
    assert media_requests(page) == []

    # 1枚で静止する
    first = cards.nth(0)
    first_id = first.get_attribute("data-video-id")
    page.mouse.move(*center(first))
    page.wait_for_selector("video.preview.shown")
    assert previews(page) == 1
    info = page.evaluate(
        "() => { const v = document.querySelector('video');"
        " return {muted: v.muted, loop: v.loop, paused: v.paused, controls: v.controls}; }")
    assert info == {"muted": True, "loop": True, "paused": False, "controls": False}
    assert set(media_requests(page)) == {("preview", first_id)}

    # 別のカードへ移ると，前のプレビューはすぐ消え，同時再生は1本まで
    second = cards.nth(1)
    second_id = second.get_attribute("data-video-id")
    page.mouse.move(*center(second), steps=3)
    page.wait_for_timeout(100)
    assert previews(page) == 0
    page.wait_for_selector("video.preview.shown")
    assert previews(page) == 1
    assert set(media_requests(page)) == {("preview", first_id), ("preview", second_id)}

    # スクロールしても，離れても，止まる
    page.mouse.wheel(0, 1500)
    page.wait_for_timeout(150)
    assert previews(page) == 0
    page.mouse.move(600, 5)
    page.wait_for_timeout(600)
    assert previews(page) == 0
    assert not [m for m in media_requests(page) if m[0] == "video"]


SAMPLE = """() => {
  const v = document.querySelector('video[data-testid=preview]');
  if (!v || v.readyState < 2) return null;
  const c = document.createElement('canvas'); c.width = 8; c.height = 8;
  const g = c.getContext('2d'); g.drawImage(v, 0, 0, 8, 8);
  const d = g.getImageData(4, 4, 1, 1).data;
  const name = {'100': '赤', '010': '緑', '001': '青', '110': '黄'}[
    [d[0], d[1], d[2]].map(x => x > 128 ? 1 : 0).join('')] || '?';
  return {t: v.currentTime, color: name, duration: v.duration, muted: v.muted,
          audio: v.webkitAudioDecodedByteCount || 0};
}"""


def test_a09_hover_plays_ten_sections_then_stops(page):
    page.get_by_test_id("search").fill("0_四色")
    page.wait_for_function(
        "() => document.querySelector('[data-testid=count]').innerText === '1 件'")
    card = page.get_by_test_id("card").first
    video_id = card.get_attribute("data-video-id")
    assert previews(page) == 0
    page.mouse.move(*center(card))
    page.wait_for_selector("video.preview.shown")

    samples = []
    started = time.perf_counter()
    while time.perf_counter() - started < 24:
        s = page.evaluate(SAMPLE)
        if s:
            samples.append((time.perf_counter(), s))
        page.wait_for_timeout(80)
    first = samples[0][1]
    assert abs(first["duration"] - 20.0) < 0.1
    assert all(s["muted"] and s["audio"] == 0 for _, s in samples)  # 無音
    # 65秒を10等分した各区間の先頭2秒．プレビュー内の時刻から原本の時刻を求め，その色と比べる
    def source_color(t: float) -> str:
        src = int(t // 2) * 6.5 + t % 2
        return "赤" if src < 20 else "緑" if src < 40 else "青" if src < 60 else "黄"

    checked = 0
    for _, s in samples:
        t = s["t"] % 20
        near_cut = min(t % 2, 2 - t % 2) < 0.25           # 場面の切り替わり付近は除く
        near_color_change = source_color(t - 0.25) != source_color(t + 0.25)
        if not near_cut and not near_color_change:
            assert s["color"] == source_color(t), s
            checked += 1
    assert checked > 100
    order = []
    for _, s in samples:
        if s["color"] != "?" and (not order or order[-1] != s["color"]):
            order.append(s["color"])
    assert order[:5] == ["赤", "緑", "青", "黄", "赤"]  # 最後まで進んだら冒頭に戻る
    # 10場面を約20秒で一巡する
    wraps = [(a[0], b[0]) for a, b in zip(samples, samples[1:]) if b[1]["t"] < a[1]["t"]]
    assert wraps
    first_wrap = wraps[0][1] - (samples[0][0] - samples[0][1]["t"])
    assert 19.0 < first_wrap < 21.5
    assert "〜" in page.locator(".time-in-source").inner_text()  # 原本での時刻を表示

    # マウスを外すと止まる
    page.mouse.move(600, 5)
    page.wait_for_timeout(200)
    assert previews(page) == 0

    # クリックで本編を開く．プレビューで見た位置は本編に持ち込まない
    page.mouse.move(*center(card))
    page.wait_for_selector("video.preview.shown")
    page.wait_for_timeout(2500)
    card.click()
    player = page.get_by_test_id("player")
    player.wait_for()
    assert page.locator("video").count() == 1
    assert f"/media/video/{video_id}" in player.get_attribute("src")
    page.wait_for_function(
        "() => document.querySelector('[data-testid=player]').readyState >= 2")
    state = page.evaluate(
        "() => { const v = document.querySelector('[data-testid=player]');"
        " return {t: v.currentTime, duration: v.duration, controls: v.controls}; }")
    assert state["t"] < 1.5 and abs(state["duration"] - 65) < 0.5 and state["controls"]
    # ホバーだけでは何も記録されない（欄の80は初めから入る既定の点で，保存はされていない）
    assert page.get_by_test_id("score").input_value() == "80"
    assert page.get_by_test_id("save-state").inner_text() == ""


def test_scoring_flow_save_and_next_keeps_list_state(page, server):
    http = server["http"]
    page.get_by_test_id("filter-rated").select_option("unrated")
    page.get_by_test_id("sort").select_option("duration")
    page.wait_for_function(
        "() => document.querySelector('[data-testid=count]').innerText === '1005 件'")
    grid = page.get_by_test_id("grid")
    grid.evaluate("el => el.scrollTop = 2400")
    page.wait_for_timeout(300)
    card = page.get_by_test_id("card").nth(8)
    first_id = card.get_attribute("data-video-id")
    order = [v["video_id"] for v in http.get(
        "/api/videos", params={"rated": "unrated", "sort": "duration"}).json()]
    index = order.index(first_id)
    card.click()
    page.get_by_test_id("watch").wait_for()
    assert page.locator(".position").inner_text() == f"{index + 1} / 1005"
    left_at = grid.evaluate("el => el.scrollTop")  # クリック時の位置
    assert left_at > 2000

    # 範囲外の得点は保存されず，入力は残る
    page.get_by_test_id("score").fill("101")
    page.get_by_test_id("memo").fill("一行目\n二行目：日本語のメモ")
    page.get_by_test_id("save-error").wait_for()  # 自動保存が働き，範囲外なので保存されない
    assert "60〜100" in page.get_by_test_id("save-error").inner_text()
    page.get_by_test_id("score").fill("59")  # 60点未満も付けられない
    page.get_by_test_id("save-error").wait_for()
    assert "60〜100" in page.get_by_test_id("save-error").inner_text()
    assert page.get_by_test_id("save").count() == 0       # 保存のボタンはない
    assert page.get_by_test_id("save-next").count() == 0
    slider = page.get_by_label("得点スライダー")
    assert (slider.get_attribute("min"), slider.get_attribute("max")) == ("60", "100")
    assert page.get_by_test_id("memo").input_value() == "一行目\n二行目：日本語のメモ"
    unsaved = http.get(f"/api/videos/{first_id}").json()
    assert (unsaved["score"], unsaved["memo"]) == (None, "")

    # 保存できない入力のまま戻ろうとすると確認が出る．やめれば入力は残る
    page.get_by_test_id("back").click()
    page.get_by_test_id("dialog").wait_for()
    page.get_by_test_id("dialog-cancel").click()
    assert page.get_by_test_id("memo").input_value() == "一行目\n二行目：日本語のメモ"

    # タグを追加して，次へ（操作のあと自動で保存される）
    page.get_by_test_id("open-new-tag").click()
    page.get_by_test_id("new-tag").fill("試験タグ")
    page.get_by_test_id("add-tag").click()
    page.wait_for_function(
        "() => [...document.querySelectorAll('[data-testid=tag-toggle][aria-pressed=true]')]"
        ".map(b => b.innerText).join() === '試験タグ'")
    # 2つ目のタグを足して両方付け，1つ目を外して付け直す（押すたびに付け外し）
    page.get_by_test_id("open-new-tag").click()
    page.get_by_test_id("new-tag").fill("試験タグ2")
    page.get_by_test_id("add-tag").click()
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=tag-toggle][aria-pressed=true]').length === 2")
    first_toggle = page.get_by_test_id("tag-toggle").filter(has_text=re.compile("^試験タグ$"))
    first_toggle.click()
    assert first_toggle.get_attribute("aria-pressed") == "false"
    first_toggle.click()
    assert first_toggle.get_attribute("aria-pressed") == "true"
    # 名前も同じ操作で付けられる
    page.get_by_test_id("open-new-name").click()
    page.get_by_test_id("new-name").fill("試験 太郎")
    page.get_by_test_id("new-name").press("Enter")
    page.wait_for_function(
        "() => [...document.querySelectorAll('[data-testid=name-toggle][aria-pressed=true]')]"
        ".map(b => b.innerText).join() === '試験 太郎'")
    page.get_by_test_id("score").fill("85")
    page.get_by_test_id("skip").click()  # 待たずに次へ進んでも，移る前に保存される
    page.wait_for_function(
        f"() => document.querySelector('.position').innerText === '{index + 2} / 1005'")
    saved = http.get(f"/api/videos/{first_id}").json()
    assert (saved["score"], saved["memo"]) == (85, "一行目\n二行目：日本語のメモ")
    assert len(saved["tag_ids"]) == 2
    assert len(saved["name_ids"]) == 1
    assert page.get_by_test_id("score").input_value() == "80"  # 次の動画は未採点（既定の点が入る）

    # 最低点の60点も保存できる（未採点とは別）
    second_id = order[index + 1]
    page.get_by_test_id("score").fill("60")
    page.wait_for_function(
        "() => document.querySelector('[data-testid=save-state]').innerText === '保存しました．'")
    assert http.get(f"/api/videos/{second_id}").json()["score"] == 60

    # 何も操作せずに次へ進むと，未採点のまま（初めから入っている80は保存されない）
    third_id = order[index + 2]
    page.get_by_test_id("skip").click()
    page.wait_for_function(
        f"() => document.querySelector('.position').innerText === '{index + 3} / 1005'")
    page.get_by_test_id("skip").click()
    assert http.get(f"/api/videos/{third_id}").json()["score"] is None

    # 一覧へ戻ると，条件と位置が残り，採点した2本は未採点の一覧から外れている
    page.get_by_test_id("back").click()
    page.wait_for_function(
        "() => document.querySelector('[data-testid=count]').innerText === '1003 件'")
    assert page.get_by_test_id("filter-rated").input_value() == "unrated"
    assert page.get_by_test_id("sort").input_value() == "duration"
    assert grid.evaluate("el => el.scrollTop") == left_at
    assert page.locator("video").count() == 0

    # 再読み込みしても，保存した値を確認・編集できる
    page.reload()
    page.wait_for_selector("[data-testid=card]")
    page.get_by_test_id("filter-rated").select_option("rated")
    page.wait_for_function(
        "() => document.querySelector('[data-testid=count]').innerText === '2 件'")
    page.locator(f"[data-video-id='{first_id}']").click()
    page.get_by_test_id("watch").wait_for()
    assert page.get_by_test_id("score").input_value() == "85"
    assert page.get_by_test_id("memo").input_value() == "一行目\n二行目：日本語のメモ"
    page.get_by_test_id("memo").fill("書き直したメモ")
    page.wait_for_function(
        "() => document.querySelector('[data-testid=save-state]').innerText === '保存しました．'")
    assert http.get(f"/api/videos/{first_id}").json()["memo"] == "書き直したメモ"

    # タグの付け外しも，押すだけで保存される
    toggle = page.get_by_test_id("tag-toggle").filter(has_text=re.compile("^試験タグ$"))
    toggle.click()
    page.wait_for_function(
        "id => fetch(`/api/videos/${id}`).then(r => r.json()).then(d => d.tag_ids.length === 1)",
        arg=first_id)
    assert http.get(f"/api/videos/{first_id}").json()["score"] == 85


def test_seek_keys_move_playback_position_only_outside_inputs(page):
    page.get_by_test_id("search").fill("0_四色")
    card = page.locator("[data-testid=card]", has_text="0_四色").first
    card.click()
    page.get_by_test_id("player").wait_for()
    page.wait_for_function(
        "() => document.querySelector('[data-testid=player]').readyState >= 2")
    page.evaluate("() => document.querySelector('[data-testid=player]').pause()")

    def position() -> float:
        return page.evaluate("() => document.querySelector('[data-testid=player]').currentTime")

    def set_position(t: float) -> None:
        page.evaluate("t => { document.querySelector('[data-testid=player]').currentTime = t; }", t)

    page.locator("body").click(position={"x": 5, "y": 5})  # 入力欄の外
    for key, delta in (("z", 1), ("x", 3), ("c", 10), ("v", 30),
                       ("a", -1), ("s", -3), ("d", -10), ("f", -30)):
        set_position(32.0)
        page.keyboard.press(key)
        assert abs(position() - (32.0 + delta)) < 0.05, key

    # 端を越えない
    set_position(2.0)
    page.keyboard.press("f")
    assert position() == 0
    set_position(60.0)
    page.keyboard.press("v")
    assert abs(position() - 65) < 0.5

    # G・B は5分．65秒の合成動画では端まで動く（F・V の30秒より遠くへ動くことで確かめる）
    set_position(62.0)
    page.keyboard.press("g")
    assert position() == 0
    set_position(2.0)
    page.keyboard.press("b")
    assert abs(position() - 65) < 0.5

    # メモの入力中は文字として入り，再生位置は動かない
    set_position(32.0)
    memo = page.get_by_test_id("memo")
    memo.click()
    page.keyboard.type("asdfzxcv")
    assert memo.input_value().endswith("asdfzxcv")
    assert abs(position() - 32.0) < 0.05
    # Esc でメモから抜けると，すぐ効く
    page.keyboard.press("Escape")
    assert page.evaluate("() => document.activeElement === document.body")
    page.keyboard.press("z")
    assert abs(position() - 33.0) < 0.05

    # ファイル名の欄でも文字として入る．Esc で書きかけを捨てて抜ける（改名しない）
    set_position(32.0)
    name = page.get_by_test_id("file-name")
    original = name.input_value()
    name.click()
    page.keyboard.press("v")
    assert name.input_value() != original and abs(position() - 32.0) < 0.05
    page.keyboard.press("Escape")
    assert name.input_value() == original
    assert page.evaluate("() => document.activeElement === document.body")

    # 得点の数字の欄と再生速度の選択では，英字のキーが効く（欄の値は変わらない）
    score = page.get_by_test_id("score")
    before = score.input_value()
    score.click()
    page.keyboard.press("v")
    assert abs(position() - 62.0) < 0.05 and score.input_value() == before
    page.keyboard.press("f")
    assert abs(position() - 32.0) < 0.05
    speed = page.locator(".player-meta select")
    assert speed.bounding_box()["y"] > page.get_by_test_id("memo").bounding_box()["y"]  # メモの下にある
    speed.focus()
    page.keyboard.press("c")
    assert abs(position() - 42.0) < 0.05 and speed.input_value() == "1"
    page.keyboard.press("d")
    assert abs(position() - 32.0) < 0.05

    # 追加欄：文字として入る．Esc で欄が閉じて，効くようになる
    page.get_by_test_id("open-new-tag").click()
    page.keyboard.type("zx")
    assert page.get_by_test_id("new-tag").input_value() == "zx"
    assert abs(position() - 32.0) < 0.05
    page.keyboard.press("Escape")
    assert page.get_by_test_id("new-tag").count() == 0
    page.keyboard.press("x")
    assert abs(position() - 35.0) < 0.05
    set_position(32.0)

    # 修飾キー付きは対象外（⌘/Ctrl+S は保存のまま）
    page.locator("body").click(position={"x": 5, "y": 5})
    page.keyboard.press("Shift+v")
    assert abs(position() - 32.0) < 0.05


def test_manage_view_shows_counts_and_backup(page, server):
    page.get_by_test_id("nav-manage").click()
    page.get_by_test_id("manage").wait_for()
    assert page.get_by_test_id("count-total").inner_text() == "1005"
    assert "動画 1005 本" in page.get_by_test_id("scan-result").inner_text()
    # 説明は実際の動作に合っている（名前は視聴画面で変えられる．issue 16）
    text = page.get_by_test_id("manage").inner_text()
    assert "移動はしません" in text and "視聴画面で指示したときだけ" in text and "ゴミ箱" in text
    assert "改名・削除はしません" not in text
    page.get_by_test_id("backup").click()
    page.get_by_test_id("manage-message").wait_for()
    assert "バックアップを作りました" in page.get_by_test_id("manage-message").inner_text()

    # タグの並べ替え（↑↓）．採点画面のボタンも同じ順になる
    def names() -> list[str]:
        return page.locator("[data-testid=tag-row] .name").all_inner_texts()

    start = names()
    assert len(start) >= 2
    page.get_by_test_id("tag-down").first.click()
    page.wait_for_function(
        "want => [...document.querySelectorAll('[data-testid=tag-row] .name')]"
        ".map(e => e.innerText).join('|') === want",
        arg="|".join([start[1], start[0]] + start[2:]))
    assert page.get_by_test_id("tag-up").first.is_disabled()
    assert page.get_by_test_id("tag-down").last.is_disabled()

    # マウスで掴んで移動：タグを足して3つにし，末尾の行を先頭へ，先頭の行を末尾へ
    http = server["http"]
    assert http.post("/api/tags", json={"name": "掴んで動かす"}).status_code == 200
    page.reload()
    page.get_by_test_id("nav-manage").click()
    page.wait_for_function("() => document.querySelectorAll('[data-testid=tag-row]').length >= 3")

    def wait_order(want: list[str]) -> None:
        page.wait_for_function(
            "want => [...document.querySelectorAll('[data-testid=tag-row] .name')]"
            ".map(e => e.innerText).join('|') === want", arg="|".join(want))

    rows = page.get_by_test_id("tag-row")
    now = names()
    rows.last.locator(".grip").drag_to(rows.first, target_position={"x": 60, "y": 2})
    now = [now[-1]] + now[:-1]
    wait_order(now)
    box = rows.last.bounding_box()
    rows.first.locator(".grip").drag_to(
        rows.last, target_position={"x": 60, "y": box["height"] - 2})
    now = now[1:] + [now[0]]
    wait_order(now)
    # 同じ場所に落としても変わらない
    rows.nth(1).locator(".grip").drag_to(rows.nth(1), target_position={"x": 60, "y": 2})
    page.wait_for_timeout(300)
    assert names() == now
    assert [g["name"] for g in http.get("/api/tags").json()] == now  # 保存されている

    # 作り直しは確認を挟む．やめれば何も起きない
    page.get_by_test_id("regenerate-preview").click()
    page.get_by_test_id("dialog-cancel").click()
    assert page.get_by_test_id("dialog").count() == 0
    assert page.get_by_test_id("manage-message").count() == 0
    page.get_by_test_id("regenerate-preview").click()
    page.get_by_test_id("dialog-confirm").click()
    page.wait_for_function(
        "() => (document.querySelector('[data-testid=manage-message]')?.innerText || '').includes('作り直しを始めました')")
    page.get_by_test_id("nav-list").click()
    page.wait_for_selector("[data-testid=card]")
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("tags").wait_for()
    assert page.get_by_test_id("tag-toggle").all_inner_texts() == now


def test_manage_view_deletes_labels(page, server):
    """削除ボタン：未使用はすぐ消え，使用中は確かめてから動画から外して消える．"""
    http = server["http"]
    free = http.post("/api/names", json={"name": "消す未使用"}).json()
    used = http.post("/api/names", json={"name": "消す使用中"}).json()
    video = http.get("/api/videos").json()[0]["video_id"]
    assert http.put(f"/api/videos/{video}/evaluation",
                    json={"name_ids": [used["name_id"]], "memo": ""}).status_code == 200
    page.reload()
    page.get_by_test_id("nav-manage").click()

    def row(name: str):
        return page.get_by_test_id("name-row").filter(has_text=name)

    row("消す未使用").get_by_test_id("name-delete").click()
    row("消す未使用").wait_for(state="detached")

    row("消す使用中").get_by_test_id("name-delete").click()
    page.get_by_test_id("dialog").wait_for()
    page.get_by_test_id("dialog-cancel").click()
    assert row("消す使用中").count() == 1  # やめれば残る
    row("消す使用中").get_by_test_id("name-delete").click()
    page.get_by_test_id("dialog-confirm").click()
    row("消す使用中").wait_for(state="detached")

    left = {n["name_id"] for n in http.get("/api/names").json()}
    assert free["name_id"] not in left and used["name_id"] not in left
    assert http.get(f"/api/videos/{video}").json()["name_ids"] == []


def test_file_name_is_edited_under_the_player(page, server):
    """プレーヤーの上の欄でファイル名を書き換えて保存する．長い名前も全部見える（issue 3．のちに下から上へ移した）．"""
    http = server["http"]
    video = http.get("/api/videos").json()[-1]
    old = video["relative_path"]
    stem, ext = old.rsplit(".", 1)
    long = "とても長いなまえ" * 8
    page.get_by_test_id("search").fill(video["title"])
    page.wait_for_function(
        "id => document.querySelector(`[data-video-id='${id}']`) !== null", arg=video["video_id"])
    page.locator(f"[data-video-id='{video['video_id']}']").click()
    box = page.get_by_test_id("file-name")
    box.wait_for()
    assert box.input_value() == stem
    assert page.locator(".file-name .ext").inner_text() == "." + ext
    assert page.get_by_test_id("title").count() == 0  # 右の欄のタイトルはなくなった
    try:
        box.fill(long)
        assert "未保存" in page.get_by_test_id("save-state").inner_text()
        box.press("Enter")
        page.wait_for_function(
            "() => document.querySelector('[data-testid=save-state]').innerText.includes('保存しました')")
        saved = http.get(f"/api/videos/{video['video_id']}").json()
        assert saved["relative_path"] == f"{long}.{ext}" and saved["title"] == long
        assert box.evaluate("e => e.scrollHeight <= e.clientHeight + 2")  # 全部見えている
        # 使えない名前は保存されず，入力は残る
        box.fill("だめ/な名前")
        box.press("Enter")
        page.get_by_test_id("save-error").wait_for()
        assert box.input_value() == "だめ/な名前"
        assert http.get(f"/api/videos/{video['video_id']}").json()["relative_path"] == f"{long}.{ext}"

        # 一覧のタイトルは3行まで
        page.get_by_test_id("back").click()
        page.get_by_test_id("dialog-confirm").click()  # 未保存の変更を捨てる
        page.get_by_test_id("search").fill("とても長いなまえ")
        card = page.locator(".card", has_text="とても長いなまえ").first
        card.wait_for()
        size = card.locator(".title").evaluate(
            "e => ({h: e.clientHeight, line: parseFloat(getComputedStyle(e).lineHeight)})")
        assert abs(size["h"] - 3 * size["line"]) < 2  # 欄は3行分
        lines = card.locator(".title").evaluate(
            "e => { const r = document.createRange(); r.selectNodeContents(e);"
            " const box = e.getBoundingClientRect();"  # 欄の中に見えている行だけを数える
            " return new Set([...r.getClientRects()].filter(b => b.bottom <= box.bottom + 1)"
            ".map(b => Math.round(b.top))).size; }")
        assert lines == 3  # 文字が実際に3行に折り返している
        assert page.evaluate(
            "() => { const i = document.querySelector('.card .info');"
            " return i.scrollHeight <= i.clientHeight + 1; }")  # 得点などの行がはみ出していない
    finally:
        assert http.put(f"/api/videos/{video['video_id']}/file-name",
                        json={"name": stem}).status_code == 200  # ほかの試験のために戻す


def test_player_takes_most_of_the_width(page, server):
    """視聴画面：右の欄は狭く，プレーヤーが幅の大半を占める（issue 1）．"""
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("player").wait_for()
    size = page.evaluate(
        "() => ({player: document.querySelector('.player').clientWidth,"
        " side: document.querySelector('.rating').offsetWidth, all: window.innerWidth})")
    assert size["side"] <= 232
    assert size["player"] >= size["all"] - 232 - 30
    # 右の欄の中身が横にはみ出していない
    assert page.evaluate(
        "() => { const r = document.querySelector('.rating'); return r.scrollWidth <= r.clientWidth; }")


def test_genre_is_picked_one_at_a_time(page, server):
    """採点画面のジャンルは1つだけ選べる．一覧で絞り込め，管理画面で編集できる（issue 4）．"""
    http = server["http"]
    for name in ("試験ジャンルA", "試験ジャンルB"):
        assert http.post("/api/genres", json={"name": name}).status_code == 200
    video = http.get("/api/videos").json()[3]
    page.reload()
    page.get_by_test_id("search").fill(video["title"])
    page.locator(f"[data-video-id='{video['video_id']}']").click()
    page.get_by_test_id("file-name").wait_for()

    def pressed() -> list[str]:
        return page.locator("[data-testid=genre-toggle][aria-pressed=true]").all_inner_texts()

    toggles = page.get_by_test_id("genre-toggle")
    toggles.filter(has_text="試験ジャンルA").click()
    assert pressed() == ["試験ジャンルA"]
    toggles.filter(has_text="試験ジャンルB").click()
    assert pressed() == ["試験ジャンルB"]  # 入れ替わる
    toggles.filter(has_text="試験ジャンルB").click()
    assert pressed() == []  # もう一度押すと外れる
    toggles.filter(has_text="試験ジャンルA").click()
    # その場で追加すると，それがこの動画のジャンルになる
    page.get_by_test_id("open-new-genre").click()
    page.get_by_test_id("new-genre").fill("試験ジャンルC")
    page.get_by_test_id("add-genre").click()
    page.wait_for_function(
        "() => [...document.querySelectorAll('[data-testid=genre-toggle][aria-pressed=true]')]"
        ".map(e => e.innerText).join() === '試験ジャンルC'")
    page.wait_for_function(
        "() => document.querySelector('[data-testid=save-state]').innerText.includes('保存しました')")
    genres = {g["name"]: g["genre_id"] for g in http.get("/api/genres").json()}
    assert http.get(f"/api/videos/{video['video_id']}").json()["genre_id"] == genres["試験ジャンルC"]

    # 一覧：カードに出て，ジャンルで絞り込める
    page.get_by_test_id("back").click()
    page.get_by_test_id("search").fill("")
    page.get_by_test_id("filter-genre").select_option(str(genres["試験ジャンルC"]))
    page.wait_for_function("() => document.querySelectorAll('[data-testid=card]').length === 1")
    assert "試験ジャンルC" in page.get_by_test_id("card").first.inner_text()
    page.get_by_test_id("filter-genre").select_option("")

    # 管理・設定：ジャンルとタグは別の一覧
    page.get_by_test_id("nav-manage").click()
    page.get_by_test_id("genre-row").first.wait_for()
    names = page.locator("[data-testid=genre-row] .name").all_inner_texts()
    assert names == ["試験ジャンルA", "試験ジャンルB", "試験ジャンルC"]
    assert "試験ジャンルA" not in page.locator("[data-testid=tag-row] .name").all_inner_texts()
    # あと片付け（ほかの試験のため）
    for genre_id in genres.values():
        assert http.delete(f"/api/genres/{genre_id}", params={"force": "true"}).status_code == 200


def test_arrow_keys_seek_right_after_opening(page, server):
    """一覧から開いた直後，どこもクリックしなくても ← → で30秒動く（issue 5）．"""
    page.get_by_test_id("search").fill("0_四色")
    page.wait_for_function("() => document.querySelectorAll('[data-testid=card]').length === 1")
    page.get_by_test_id("card").first.click()
    page.wait_for_function(
        "() => { const v = document.querySelector('[data-testid=player]');"
        " return v && v.readyState >= 2; }")
    player = "document.querySelector('[data-testid=player]')"

    def position() -> float:
        return page.evaluate(f"() => {player}.currentTime")

    # 開いた直後．画面のどこも触っていない
    page.evaluate(f"() => {{ {player}.pause(); {player}.currentTime = 2; }}")
    page.keyboard.press("ArrowRight")
    assert abs(position() - 32) < 0.05
    page.keyboard.press("ArrowLeft")
    assert abs(position() - 2) < 0.05

    # プレーヤーにフォーカスがあっても，ちょうど30秒（プレーヤー自身の数秒移動と重ならない）
    page.evaluate(f"() => {player}.focus()")
    page.keyboard.press("ArrowRight")
    assert abs(position() - 32) < 0.05
    page.evaluate(f"() => {player}.pause()")

    # 得点のスライダーでは得点が変わり，再生位置は動かない
    slider = page.get_by_label("得点スライダー")
    slider.focus()
    page.keyboard.press("ArrowRight")
    assert page.get_by_test_id("score").input_value() != ""
    assert abs(position() - 32) < 0.05
    # 文字の入力欄では，カーソルの移動に使う
    page.get_by_test_id("memo").click()
    page.keyboard.press("ArrowLeft")
    assert abs(position() - 32) < 0.05


def test_unrate_button_is_below_the_slider(page, server):
    """「未採点に戻す」は，得点のスライダーの下にある（issue 6）．"""
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("file-name").wait_for()
    slider = page.get_by_label("得点スライダー").bounding_box()
    button = page.get_by_test_id("unrate")
    box = button.bounding_box()
    assert box["y"] >= slider["y"] + slider["height"]  # スライダーより下
    memo = page.get_by_test_id("memo").bounding_box()
    assert box["y"] + box["height"] <= memo["y"]  # メモより上
    page.get_by_test_id("score").fill("77")
    assert button.is_enabled()
    button.click()
    assert page.get_by_test_id("score").input_value() == ""
    assert button.is_disabled()


def test_default_score_is_80(page, server):
    """未採点の動画を開くと，得点の欄に初めから80が入っている（issue 8）．"""
    http = server["http"]
    ids = [v["video_id"] for v in http.get("/api/videos", params={"rated": "unrated"}).json()][:3]
    page.get_by_test_id("filter-rated").select_option("unrated")
    page.wait_for_function(
        "id => document.querySelector('[data-testid=card]')?.dataset.videoId === id", arg=ids[0])
    page.get_by_test_id("card").first.click()
    score = page.get_by_test_id("score")
    score.wait_for()
    assert score.input_value() == "80"
    assert page.get_by_label("得点スライダー").input_value() == "80"
    # 入っているだけで，保存はされていない．そのまま次へ進んでも確認は出ず，未採点のまま
    assert page.get_by_test_id("save-state").inner_text() == ""
    page.get_by_test_id("skip").click()
    page.wait_for_function("() => document.querySelector('.position').innerText.startsWith('2 /')")
    assert page.get_by_test_id("dialog").count() == 0
    assert http.get(f"/api/videos/{ids[0]}").json()["score"] is None

    # スライダーの80の位置を押す（値は変わらない）と，80点で確定して保存される
    assert score.input_value() == "80"
    page.get_by_label("得点スライダー").click()
    page.wait_for_function(
        "() => document.querySelector('[data-testid=save-state]').innerText === '保存しました．'")
    assert score.input_value() == "80"
    assert http.get(f"/api/videos/{ids[1]}").json()["score"] == 80

    # 「未採点に戻す」を押すと未採点で保存され，80は入り直さない
    page.get_by_test_id("unrate").click()
    page.wait_for_function(
        "id => fetch(`/api/videos/${id}`, {credentials: 'same-origin'})"
        ".then(r => r.json()).then(d => d.score === null)", arg=ids[1])
    assert score.input_value() == ""

    # 採点済みの動画は，その点が出る
    assert http.put(f"/api/videos/{ids[2]}/evaluation", json={"score": 95, "memo": ""}).status_code == 200
    page.get_by_test_id("skip").click()
    page.wait_for_function("() => document.querySelector('.position').innerText.startsWith('3 /')")
    page.wait_for_function("() => document.querySelector('[data-testid=score]').value === '95'")

    # ⌘/Ctrl + Enter：入っている80点で確定して，次へ進む
    page.get_by_test_id("skip").click()
    page.wait_for_function("() => document.querySelector('.position').innerText.startsWith('4 /')")
    fourth = page.evaluate("() => document.querySelector('[data-testid=player]')?.src ?? ''").split("/media/video/")[1].split("?")[0]
    assert http.get(f"/api/videos/{fourth}").json()["score"] is None
    page.locator("body").click(position={"x": 5, "y": 5})
    page.keyboard.press("Control+Enter")
    page.wait_for_function("() => document.querySelector('.position').innerText.startsWith('5 /')")
    assert http.get(f"/api/videos/{fourth}").json()["score"] == 80


def test_headings_are_short(page, server):
    """採点欄の見出しは「名前」「ジャンル」「タグ」「得点」だけ（issue 9）．"""
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("file-name").wait_for()
    got = [page.get_by_test_id(f"{k}-heading").inner_text() for k in ("name", "genre", "tag", "score")]
    assert got == ["名前", "ジャンル", "タグ", "得点"]
    text = page.locator(".rating").inner_text()
    for removed in ("複数選べます", "1つだけ", "空欄は未採点", "60〜100"):
        assert removed not in text


def test_shortcuts_work_after_using_the_seek_bar(page, server):
    """プレーヤーのシークバーを動かしたあとも，キー操作が効く．"""
    page.get_by_test_id("search").fill("0_四色")
    page.wait_for_function("() => document.querySelectorAll('[data-testid=card]').length === 1")
    page.get_by_test_id("card").first.click()
    page.wait_for_function(
        "() => { const v = document.querySelector('[data-testid=player]');"
        " return v && v.readyState >= 2; }")
    player = "document.querySelector('[data-testid=player]')"
    page.evaluate(f"() => {player}.pause()")

    def position() -> float:
        return page.evaluate(f"() => {player}.currentTime")

    # シークバー（プレーヤー下端の時間のバー）を，マウスで掴んで動かす
    box = page.get_by_test_id("player").bounding_box()
    y = box["y"] + box["height"] - 14
    page.mouse.move(box["x"] + box["width"] * 0.3, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.5, y, steps=5)
    page.mouse.up()
    page.wait_for_timeout(600)
    moved = position()
    assert 5 < moved < 60  # バーで実際に位置が動いた

    page.keyboard.press("z")
    assert abs(position() - (moved + 1)) < 0.05
    page.keyboard.press("a")
    assert abs(position() - moved) < 0.05
    page.keyboard.press("ArrowRight")
    assert abs(position() - min(65, moved + 30)) < 0.5

    # ゆっくり掴んで動かしても（途中でフォーカスが外れても），最後まで掴んだまま動かせる
    page.mouse.move(box["x"] + box["width"] * 0.3, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.4, y, steps=3)
    page.wait_for_timeout(700)
    page.mouse.move(box["x"] + box["width"] * 0.7, y, steps=3)
    page.mouse.up()
    page.wait_for_timeout(600)
    slow = position()
    assert slow > 38  # 待ったあとの移動も反映されている
    page.keyboard.press("s")
    assert abs(position() - (slow - 3)) < 0.05

    # 空白キーで再生・一時停止
    assert page.evaluate(f"() => {player}.paused")
    page.keyboard.press("Space")
    page.wait_for_function(f"() => !{player}.paused")
    page.keyboard.press("Space")
    page.wait_for_function(f"() => {player}.paused")


def test_key_hint_line_is_not_shown(page, server):
    """視聴画面に「キー操作」の説明の行は出さない（issue 12）．キー操作そのものは効く．"""
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("file-name").wait_for()
    assert page.get_by_test_id("player-keys").count() == 0
    assert "キー操作" not in page.get_by_test_id("watch").inner_text()


def test_watch_view_has_no_top_bar(page, server):
    """視聴画面：上の帯はなく，アプリ名や画面の切り替えは右の欄の上にある．メモは小さい（issue 13）．"""
    assert page.locator("header").count() == 1  # 一覧では，これまでどおり上に帯がある
    page.get_by_test_id("search").fill("0_四色")
    page.wait_for_function("() => document.querySelectorAll('[data-testid=card]').length === 1")
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("player").wait_for()
    assert page.locator("header").count() == 0
    player = page.get_by_test_id("player").bounding_box()
    name = page.get_by_test_id("file-name").bounding_box()
    assert name["y"] <= 10  # 上の帯はなく，ファイル名が画面の上端から始まる
    assert abs(player["y"] - (name["y"] + name["height"])) < 12  # そのすぐ下がプレーヤー
    side = page.get_by_test_id("side-top")
    box = side.bounding_box()
    assert box["x"] >= player["x"] + player["width"] and box["y"] <= 10  # 右の欄の上
    text = side.inner_text()
    for word in ("VideoRank", "動画一覧", "管理・設定", "一覧へ戻る", "前へ", "次へ"):
        assert word in text
    assert page.evaluate(
        "() => { const s = document.querySelector('.side'); return s.scrollWidth <= s.clientWidth + 1; }")
    memo = page.get_by_test_id("memo").bounding_box()
    assert memo["height"] < 90  # メモは3行ほど
    import os
    shot = os.environ.get("VR_SHOT")
    if shot:
        page.screenshot(path=shot)
    # 右の欄の「動画一覧」で一覧へ戻れる．戻ると上の帯が出る
    page.get_by_test_id("nav-list").click()
    page.wait_for_function("() => document.querySelector('header') !== null")
    assert page.get_by_test_id("player").count() == 0


def test_playback_info_is_below_the_memo(page, server):
    """再生速度・長さ・解像度・容量は，右の欄のメモの下にある．プレーヤーの下には何も置かない（issue 14．ファイル名はのちに上へ移した）．"""
    page.get_by_test_id("search").fill("0_四色")
    page.wait_for_function("() => document.querySelectorAll('[data-testid=card]').length === 1")
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("player").wait_for()
    meta = page.locator(".rating .player-meta")
    box = meta.bounding_box()
    memo = page.get_by_test_id("memo").bounding_box()
    player = page.get_by_test_id("player").bounding_box()
    assert box["y"] >= memo["y"] + memo["height"] and box["x"] > player["x"] + player["width"]
    text = meta.inner_text()
    assert "再生速度" in text and "1:05" in text and "320×180" in text and "kB" in text
    assert page.locator(".player .player-meta").count() == 0
    name = page.get_by_test_id("file-name").bounding_box()
    assert abs(player["y"] - (name["y"] + name["height"])) < 12  # ファイル名のすぐ下がプレーヤー
    assert player["y"] + player["height"] >= 800 - 12  # プレーヤーは画面の下端まで
    assert page.evaluate(
        "() => { const s = document.querySelector('.side'); return s.scrollWidth <= s.clientWidth + 1; }")
    import os
    if os.environ.get("VR_SHOT"):
        page.screenshot(path=os.environ["VR_SHOT"])


def test_tab_key_hides_the_side_panel(page, server):
    """Tab キーで右の欄を出し入れする．隠すとプレーヤーが横幅いっぱいになる（issue 15）．"""
    http = server["http"]
    page.get_by_test_id("search").fill("0_四色")
    page.wait_for_function("() => document.querySelectorAll('[data-testid=card]').length === 1")
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("player").wait_for()
    page.wait_for_function(
        "() => document.querySelector('[data-testid=player]').readyState >= 2")
    player = "document.querySelector('[data-testid=player]')"
    page.evaluate(f"() => {player}.pause()")
    video_id = page.evaluate(f"() => {player}.src").split("/media/video/")[1].split("?")[0]
    width = lambda: page.get_by_test_id("player").bounding_box()["width"]  # noqa: E731
    window = page.evaluate("() => window.innerWidth")
    side = page.get_by_test_id("side")
    try:
        shown = width()
        assert side.is_visible() and shown < window - 200

        # メモを書いている途中で Tab：欄が隠れ，書いた内容は保存される
        memo = page.get_by_test_id("memo")
        memo.fill("隠す前に書いたメモ")
        page.keyboard.press("Tab")
        page.wait_for_function("() => document.querySelector('[data-testid=side]').offsetWidth === 0")
        assert width() > window - 30  # 横幅いっぱい
        page.wait_for_function(
            "id => fetch(`/api/videos/${id}`).then(r => r.json()).then(d => d.memo === '隠す前に書いたメモ')",
            arg=video_id)

        # 隠している間も，再生位置のキー操作は効く
        page.evaluate(f"() => {{ {player}.currentTime = 10; }}")
        page.keyboard.press("c")
        assert abs(page.evaluate(f"() => {player}.currentTime") - 20) < 0.05

        # 再読み込みしても，別の動画を開いても，隠したまま
        page.reload()
        page.get_by_test_id("search").fill("0_四色")
        page.wait_for_function("() => document.querySelectorAll('[data-testid=card]').length === 1")
        page.get_by_test_id("card").first.click()
        page.get_by_test_id("player").wait_for()
        assert not side.is_visible()

        # Tab でも，ボタンでも戻せる．入力は残っている
        page.keyboard.press("Tab")
        page.wait_for_function("() => document.querySelector('[data-testid=side]').offsetWidth > 0")
        assert abs(width() - shown) < 2
        assert page.get_by_test_id("memo").input_value() == "隠す前に書いたメモ"
        page.get_by_test_id("hide-side").click()
        assert not side.is_visible()
        page.get_by_test_id("show-side").click()
        assert side.is_visible()
    finally:
        page.evaluate("() => window.localStorage.removeItem('videorank.sideHidden')")
        http.put(f"/api/videos/{video_id}/evaluation", json={"memo": ""})


def test_q_key_toggles_fullscreen(page, server):
    """Q キーで映像を全画面にし，もう一度押すと戻る．全画面の間もキー操作は効く．"""
    page.get_by_test_id("search").fill("0_四色")
    page.wait_for_function("() => document.querySelectorAll('[data-testid=card]').length === 1")
    page.get_by_test_id("card").first.click()
    page.wait_for_function(
        "() => { const v = document.querySelector('[data-testid=player]'); return v && v.readyState >= 2; }")
    player = "document.querySelector('[data-testid=player]')"
    page.evaluate(f"() => {{ {player}.pause(); {player}.currentTime = 10; }}")
    full = f"() => document.fullscreenElement === {player}"
    assert not page.evaluate(full)
    page.keyboard.press("q")
    page.wait_for_function(full)
    page.keyboard.press("c")  # 全画面の間も，再生位置のキーが効く
    assert abs(page.evaluate(f"() => {player}.currentTime") - 20) < 0.05
    page.keyboard.press("q")
    page.wait_for_function("() => document.fullscreenElement === null")
    # メモを書いている間は，文字として入る
    memo = page.get_by_test_id("memo")
    memo.click()
    page.keyboard.type("q")
    assert memo.input_value().endswith("q") and page.evaluate("() => document.fullscreenElement === null")
    memo.fill("")


def test_side_panel_order(page, server):
    """右の欄は，上から 得点・タグ・ジャンル・名前・メモ の順．"""
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("file-name").wait_for()
    tops = [page.get_by_test_id(t).bounding_box()["y"] for t in (
        "score-heading", "unrate", "tag-heading", "genre-heading", "name-heading", "memo")]
    assert tops == sorted(tops) and len(set(tops)) == len(tops)


def test_delete_video_from_watch_view(page, server):
    """視聴画面の「この動画を削除」：確かめてからゴミ箱へ移し，次の動画へ進む（issue 17）．

    登録の本数が減るので，この試験はファイルの最後に置く．
    """
    http = server["http"]
    page.get_by_test_id("search").fill("動画_099")
    page.wait_for_function(
        "() => document.querySelector('[data-testid=count]').innerText === '10 件'")
    ids = [c.get_attribute("data-video-id") for c in page.get_by_test_id("card").all()]
    first, second = ids[0], ids[1]
    name = http.get(f"/api/videos/{first}").json()["relative_path"]
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("file-name").wait_for()
    assert page.locator(".position").inner_text() == "1 / 10"

    # 右の欄のいちばん下にある．メモや保存状態より下
    button = page.get_by_test_id("delete-video")
    assert button.bounding_box()["y"] > page.get_by_test_id("memo").bounding_box()["y"]
    assert button.bounding_box()["y"] >= page.get_by_test_id("save-state").bounding_box()["y"]

    # 評価のない動画：やめれば何も変わらない
    button.click()
    dialog = page.get_by_test_id("dialog")
    text = dialog.inner_text()
    assert name in text and "ゴミ箱" in text and "メモも消えます" not in text
    page.get_by_test_id("dialog-cancel").click()
    assert http.get(f"/api/videos/{first}").status_code == 200

    # 評価を付けると，それも消えることを知らせる
    page.get_by_test_id("memo").fill("架空のメモ")
    page.wait_for_function(
        "() => document.querySelector('[data-testid=save-state]').innerText.includes('保存しました')")
    button.click()
    assert "メモも消えます" in dialog.inner_text()
    page.get_by_test_id("dialog-confirm").click()

    # 次の動画へ進み，並びから消した動画が外れる
    page.wait_for_function("() => document.querySelector('.position').innerText === '1 / 9'")
    page.wait_for_function(
        "name => document.querySelector('[data-testid=file-name]').value !== name.replace(/\\.mp4$/, '')",
        arg=name)
    assert http.get(f"/api/videos/{first}").status_code == 404
    assert http.get(f"/api/videos/{second}").status_code == 200
    assert page.get_by_test_id("save-error").count() == 0
    assert http.get("/api/state").json()["counts"]["total"] == 1004
    trash = os.environ["VIDEORANK_TRASH_DIR"]
    assert os.path.isfile(os.path.join(trash, name))

    # 一覧へ戻ると，消した動画はない
    page.get_by_test_id("back").click()
    page.wait_for_function(
        "() => document.querySelector('[data-testid=count]').innerText === '9 件'")


def test_side_headings_are_easy_to_tell_apart(page, server):
    """右の欄の見出しは同じ形で，色の帯と区切り線で見分けられる．選んだボタンは見出しと同じ色になる．"""
    http = server["http"]
    for kind, word in (("tags", "見分けタグ"), ("genres", "見分けジャンル"), ("names", "見分け名前")):
        assert http.post(f"/api/{kind}", json={"name": word}).status_code == 200
    page.reload()
    page.wait_for_selector("[data-testid=card]")
    page.get_by_test_id("card").first.click()
    page.get_by_test_id("file-name").wait_for()
    kinds = ("score", "tag", "genre", "name", "memo")
    style = page.evaluate("""kinds => kinds.map(k => {
        const h = document.querySelector(`[data-testid=${k}-heading]`);
        const s = getComputedStyle(h);
        return [h.innerText, s.fontSize, s.fontWeight, getComputedStyle(h, '::before').backgroundColor,
                getComputedStyle(h.parentElement).borderTopWidth];
    })""", list(kinds))
    assert [s[0] for s in style] == ["得点", "タグ", "ジャンル", "名前", "メモ"]
    assert len({(s[1], s[2]) for s in style}) == 1          # 大きさと太さは同じ
    assert len({s[3] for s in style}) == 5                   # 帯の色は見出しごとに違う
    assert [s[4] for s in style] == ["0px", "1px", "1px", "1px", "1px"]  # 2つ目からは区切り線
    # 選んだボタンは，その見出しの帯と同じ色
    for i, (kind, word) in enumerate((("tag", "見分けタグ"), ("genre", "見分けジャンル"), ("name", "見分け名前")), 1):
        button = page.get_by_test_id(f"{kind}-toggle").filter(has_text=word)
        button.click()
        assert button.evaluate("b => getComputedStyle(b).backgroundColor") == style[i][3]
    shot = os.environ.get("VR_SHOT")
    if shot:
        page.screenshot(path=shot)
    for kind, word in (("tag", "見分けタグ"), ("genre", "見分けジャンル"), ("name", "見分け名前")):
        page.get_by_test_id(f"{kind}-toggle").filter(has_text=word).click()


def test_watch_nav_is_two_rows(page, server):
    """右の欄の上：1行目に「一覧へ戻る」と位置，2行目に「前へ」「次へ」「隠す」．"""
    page.get_by_test_id("card").nth(1).click()
    page.get_by_test_id("file-name").wait_for()
    top = lambda box: round(box.bounding_box()["y"] + box.bounding_box()["height"] / 2)  # noqa: E731
    left = lambda box: box.bounding_box()["x"]  # noqa: E731
    back, position = page.get_by_test_id("back"), page.locator(".position")
    row2 = [page.get_by_test_id(t) for t in ("previous", "skip", "hide-side")]
    assert abs(top(back) - top(position)) <= 3
    assert len({top(b) for b in row2}) == 1 or max(top(b) for b in row2) - min(top(b) for b in row2) <= 3
    assert top(row2[0]) > top(back) + 10                      # 2行目は1行目の下
    assert [left(b) for b in row2] == sorted(left(b) for b in row2)  # 前へ，次へ，隠すの順
    assert [b.inner_text() for b in row2] == ["前へ", "次へ", "隠す"]
    shot = os.environ.get("VR_SHOT")
    if shot:
        page.screenshot(path=shot)
