"""ローカル専用のWebアプリ本体（API，動画配信，画面の配信）．"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictInt
from starlette.datastructures import MutableHeaders
from starlette.requests import Request

from . import db as dbm
from . import scanner
from .config import ConfigStore
from .media import MediaCache, MediaWorker

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "VideoRank"
CSP = (
    "default-src 'self'; img-src 'self' data:; media-src 'self'; "
    "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
MIME = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
    ".webm": "video/webm", ".mkv": "video/x-matroska", ".avi": "video/x-msvideo",
    ".wmv": "video/x-ms-wmv", ".flv": "video/x-flv", ".ts": "video/mp2t",
    ".mpg": "video/mpeg", ".mpeg": "video/mpeg",
}
SORTS = {
    "title": "v.title COLLATE NOCASE {o}",
    "score": "(e.score IS NULL), e.score {o}",
    "created": "v.created_at {o}",
    "duration": "(v.duration_seconds IS NULL), v.duration_seconds {o}",
    "evaluated": "e.updated_at {o}",
}


class Runtime:
    """設定・DB・走査・生成ワーカーの現在の状態．"""

    def __init__(self, config: ConfigStore, port: int):
        self.config = config
        self.port = port
        self.token = config.token()
        self.cookie = f"vr_session_{port}"
        self.lock = threading.RLock()
        self.ready = False
        self.db_error: str | None = None
        self.cache: MediaCache | None = None
        self.worker: MediaWorker | None = None
        self.scan_thread: threading.Thread | None = None
        self.scan = {"running": False, "done": 0, "total": 0, "result": None,
                     "error": None, "finished_at": None}

    def open(self) -> None:
        with self.lock:
            self.ready, self.db_error = False, None
            if not self.config.configured:
                return
            try:
                meta = dbm.prepare_db(self.config.db_path)
            except dbm.DbError as exc:
                self.db_error = str(exc)
                return
            try:
                self.cache = MediaCache(self.config.cache_root / _cache_key(meta))
            except OSError:
                self.db_error = ("サムネイル・プレビューの保存場所を使えません．"
                                 "場所を確認するか，指定し直してください．")
                return
            self.worker = MediaWorker(
                self.config.db_path, self.config.video_dir, self.cache)
            self.worker.start()
            self.ready = True

    def close(self) -> None:
        with self.lock:
            thread = self.scan_thread
        if thread and thread.is_alive():
            thread.join(timeout=120)
        with self.lock:
            if self.worker:
                self.worker.stop()
                self.worker.join(timeout=15)
            self.worker, self.cache, self.ready = None, None, False

    def folder_available(self) -> bool:
        return bool(self.config.video_dir) and Path(self.config.video_dir).is_dir()

    def start_scan(self) -> bool:
        with self.lock:
            if not self.ready or self.scan["running"]:
                return False
            self.scan.update(running=True, done=0, total=0, error=None)
            self.scan_thread = threading.Thread(
                target=self._scan_job, daemon=True, name="scan")
            self.scan_thread.start()
            return True

    def _scan_job(self) -> None:
        def progress(done: int, total: int) -> None:
            self.scan["done"], self.scan["total"] = done, total

        result, error = None, None
        try:
            conn = dbm.connect(self.config.db_path)
            try:
                scanned = scanner.scan(conn, self.config.video_dir, progress)
                result = scanned.as_dict()
                if self.cache:
                    for video_id in scanned.removed_ids:
                        self.cache.remove(video_id)
            finally:
                conn.close()
        except scanner.FolderUnavailable as exc:
            error = str(exc)
        except Exception as exc:  # 走査の失敗でアプリを止めない
            error = f"走査に失敗しました（{type(exc).__name__}）．"
        with self.lock:
            self.scan.update(running=False, error=error,
                             finished_at=dbm.now_iso())
            if result is not None:
                self.scan["result"] = result
            if self.worker:
                self.worker.wake()


class SettingsIn(BaseModel):
    video_dir: str
    db_path: str
    create_db: bool = False
    # サムネイル・プレビューの保存場所．None は今のまま，空文字は既定の場所に戻す
    cache_dir: str | None = None


def _cache_key(meta: dict[str, str]) -> str:
    """DBごとのキャッシュのフォルダ名．"""
    db_id = meta.get("db_id", "")
    if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", db_id):
        db_id = hashlib.sha256(db_id.encode()).hexdigest()[:32]
    return db_id


def _inside(child: Path, parent: Path) -> bool:
    child, parent = child.resolve(), parent.resolve()
    return child == parent or parent in child.parents


class EvaluationIn(BaseModel):
    title: str | None = Field(default=None, max_length=500)
    tag_ids: list[StrictInt] = Field(default_factory=list, max_length=200)
    genre_id: StrictInt | None = None  # ジャンルは1つだけ．None は「なし」
    name_ids: list[StrictInt] = Field(default_factory=list, max_length=200)
    score: StrictInt | None = Field(default=None, ge=dbm.SCORE_MIN, le=dbm.SCORE_MAX)
    memo: str = Field(default="", max_length=100_000)


class TagIn(BaseModel):
    name: str = Field(max_length=100)


class FileNameIn(BaseModel):
    name: str = Field(max_length=500)  # 拡張子を除いた新しい名前


class RelinkIn(BaseModel):
    target_video_id: str


class OrderIn(BaseModel):
    ids: list[StrictInt] = Field(max_length=100_000)


class RegenerateIn(BaseModel):
    kind: Literal["preview", "all"]


class PickIn(BaseModel):
    kind: Literal["folder", "cache_folder", "db_open", "db_new"]


def _unauthorized_page() -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><meta charset='utf-8'><title>VideoRank</title>"
        "<body style='font-family:sans-serif;margin:3em'>"
        "<h1>VideoRank</h1><p>この画面は，アプリの起動時に開かれるURLからだけ利用できます．"
        "アプリを起動し直してください．</p></body>",
        status_code=401)


class Guard:
    """許可したローカル画面以外からの要求を拒否し，応答に安全用のヘッダを付ける．"""

    def __init__(self, app, rt: Runtime):
        self.app = app
        self.rt = rt
        self.hosts = {f"127.0.0.1:{rt.port}", f"localhost:{rt.port}"}
        self.origins = {f"http://{h}" for h in self.hosts}

    def _check(self, request: Request):
        if request.headers.get("host") not in self.hosts:
            return PlainTextResponse("forbidden host", status_code=403)
        origin = request.headers.get("origin")
        if origin is not None and origin not in self.origins:
            return PlainTextResponse("forbidden origin", status_code=403)
        path = request.url.path
        given = request.query_params.get("token")
        if path == "/" and given is not None:
            if not hmac.compare_digest(given, self.rt.token):
                return _unauthorized_page()
            # 合言葉をCookieに移し，URLから消す．
            resp = HTMLResponse(
                "<!doctype html><meta charset='utf-8'>"
                "<meta http-equiv='refresh' content='0;url=/'><title>VideoRank</title>")
            resp.set_cookie(self.rt.cookie, self.rt.token, max_age=365 * 86400,
                            httponly=True, samesite="strict", path="/")
            return resp
        cookie = request.cookies.get(self.rt.cookie, "")
        if not hmac.compare_digest(cookie, self.rt.token):
            if path.startswith(("/api/", "/media/")):
                return JSONResponse({"detail": "認証されていません．"}, status_code=401)
            return _unauthorized_page()
        if request.method not in ("GET", "HEAD"):
            if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
                return JSONResponse({"detail": "許可されていない操作です．"},
                                    status_code=403)
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return  # WebSocketなどは受け付けない
        denied = self._check(Request(scope))

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = CSP
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Cross-Origin-Resource-Policy"] = "same-origin"
            await send(message)

        target = denied if denied is not None else self.app
        await target(scope, receive, send_with_headers)


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def create_app(config: ConfigStore, port: int, scan_on_start: bool = False) -> FastAPI:
    rt = Runtime(config, port)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        rt.open()
        if scan_on_start and rt.ready and rt.folder_available():
            rt.start_scan()
        yield
        rt.close()

    # FastAPIのテレメトリ（OpenTelemetry連携）は，環境変数の指定があっても使わない．
    app = FastAPI(title="VideoRank", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None,
                  telemetry={"tracing": False, "metrics": False, "logs": False,
                             "operation_spans": False, "auto_configure": False})
    app.state.rt = rt

    @contextmanager
    def database():
        if not rt.ready:
            raise HTTPException(409, rt.db_error or "動画フォルダとDBが設定されていません．")
        conn = dbm.connect(rt.config.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def to_item(row: sqlite3.Row) -> dict:
        d = dict(row)
        source = [d.pop("size_bytes_raw"), d.pop("mtime_ns")]
        present = d["file_status"] == "present"
        d["size_bytes"] = source[0]
        d["has_memo"] = bool(d["has_memo"])
        for column, out in (("tag_list", "tag_ids"), ("name_list", "name_ids")):
            text = d.pop(column)
            d[out] = sorted(int(g) for g in text.split(",")) if text else []
        d["poster"] = present and rt.cache.status("poster", d["video_id"], source) == "ok"
        d["preview"] = present and rt.cache.status("preview", d["video_id"], source) == "ok"
        d["media_key"] = f"{source[0]}-{source[1]}"
        return d

    select_item = (
        "SELECT v.video_id, v.title, v.relative_path, v.duration_seconds, v.width,"
        " v.height, v.size_bytes AS size_bytes_raw, v.mtime_ns, v.file_status,"
        " v.created_at, e.score, e.genre_id, (e.memo <> '') AS has_memo,"
        " (SELECT group_concat(g.tag_id) FROM video_tags g"
        "  WHERE g.video_id = v.video_id) AS tag_list,"
        " (SELECT group_concat(n.name_id) FROM video_names n"
        "  WHERE n.video_id = v.video_id) AS name_list,"
        " e.updated_at AS evaluated_at"
        " FROM videos v JOIN evaluations e USING (video_id)")

    # ---- 状態と設定 -------------------------------------------------

    @app.get("/api/state")
    def get_state():
        state = {
            "configured": rt.config.configured,
            "ready": rt.ready,
            "db_error": rt.db_error,
            "video_dir": rt.config.video_dir,
            "db_path": rt.config.db_path,
            "cache_dir": str(rt.config.cache_root),
            "cache_dir_is_default": rt.config.cache_dir is None,
            "folder_available": rt.folder_available(),
            "schema_version": dbm.SCHEMA_VERSION,
            "score_min": dbm.INPUT_SCORE_MIN,
            "score_max": dbm.SCORE_MAX,
            "can_pick": sys.platform == "darwin",
            "scan": dict(rt.scan),
            "media": rt.worker.status() if rt.worker else None,
            "counts": None,
        }
        if rt.ready:
            with database() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS total,"
                    " SUM(v.file_status='present') AS present,"
                    " SUM(v.file_status<>'present') AS missing,"
                    " SUM(v.file_status='present' AND e.score IS NULL) AS unrated"
                    " FROM videos v JOIN evaluations e USING (video_id)").fetchone()
                state["counts"] = {k: row[k] or 0 for k in row.keys()}
        return state

    @app.post("/api/settings")
    def post_settings(body: SettingsIn):
        video_dir = Path(body.video_dir.strip()).expanduser()
        db_path = Path(body.db_path.strip()).expanduser()
        if not video_dir.is_absolute() or not db_path.is_absolute():
            raise HTTPException(400, "場所は「/」から始まる絶対パスで指定してください．")
        if not video_dir.is_dir():
            raise HTTPException(400, "動画フォルダが見つかりません．")
        if db_path.is_dir():
            raise HTTPException(
                400, "DBにはフォルダではなくファイルを指定してください（例：ratings.sqlite3）．")
        # サムネイル・プレビューの保存場所
        cache_dir = rt.config.cache_dir
        if body.cache_dir is not None:
            text = body.cache_dir.strip()
            chosen = Path(text).expanduser() if text else None
            if chosen is not None and chosen.resolve() == rt.config.default_cache_root.resolve():
                chosen = None
            if chosen is not None:
                if not chosen.is_absolute():
                    raise HTTPException(400, "場所は「/」から始まる絶対パスで指定してください．")
                if _inside(chosen, video_dir):
                    raise HTTPException(
                        400, "サムネイル・プレビューの保存場所は，動画フォルダの外にしてください．")
                if chosen.exists() and not chosen.is_dir():
                    raise HTTPException(
                        400, "サムネイル・プレビューの保存場所には，フォルダを指定してください．")
                if not chosen.exists() and not chosen.parent.is_dir():
                    raise HTTPException(
                        400, "サムネイル・プレビューの保存場所の，親フォルダが見つかりません．")
            cache_dir = str(chosen) if chosen is not None else None
        if rt.scan["running"]:
            raise HTTPException(409, "走査中です．終わってから変更してください．")
        try:
            if db_path.exists():
                meta = dbm.prepare_db(db_path)
            elif body.create_db:
                dbm.create_db(db_path)
                meta = dbm.inspect_db(db_path)
            else:
                raise HTTPException(
                    400, "その場所にDBがありません．新しく作る場合は「新規作成」を選んでください．")
        except dbm.DbError as exc:
            raise HTTPException(409, str(exc)) from exc
        old_root = rt.config.cache_root
        new_root = Path(cache_dir) if cache_dir else rt.config.default_cache_root
        if cache_dir:
            try:
                new_root.mkdir(exist_ok=True)
                probe = new_root / f".write-test-{os.getpid()}"
                probe.write_bytes(b"")
                probe.unlink()
            except OSError as exc:
                raise HTTPException(
                    400, "サムネイル・プレビューの保存場所に書き込めません．") from exc
        rt.close()
        if old_root.resolve() != new_root.resolve():
            # 作成済みのサムネイルとプレビューを新しい場所へ移す．できなければ作り直しになるだけ．
            key = _cache_key(meta)
            src, dest = old_root / key, new_root / key
            if src.is_dir() and not dest.exists():
                try:
                    shutil.move(str(src), str(dest))
                except OSError:
                    pass
        rt.config.save(str(video_dir), str(db_path), cache_dir)
        rt.scan.update(result=None, error=None, finished_at=None, done=0, total=0)
        rt.open()
        rt.start_scan()
        return get_state()

    @app.post("/api/pick")
    def post_pick(body: PickIn):
        """この端末の画面で場所を選ぶ（macOSのみ）．"""
        if sys.platform != "darwin":
            raise HTTPException(501, "この環境では選択画面を使えません．パスを入力してください．")
        script = {
            "folder": 'POSIX path of (choose folder with prompt "動画フォルダを選択")',
            "cache_folder": 'POSIX path of (choose folder with prompt'
                            ' "サムネイル・プレビューを保存するフォルダを選択")',
            "db_open": 'POSIX path of (choose file with prompt "管理DBを選択")',
            "db_new": 'POSIX path of (choose file name with prompt "新しい管理DBの保存先"'
                      ' default name "ratings.sqlite3")',
        }[body.kind]
        try:
            out = subprocess.run(["osascript", "-e", script], capture_output=True,
                                 timeout=600, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return {"path": None}
        if out.returncode != 0:
            return {"path": None}
        path = out.stdout.decode("utf-8", "replace").strip()
        if len(path) > 1:
            path = path.rstrip("/")
        return {"path": path or None}

    @app.post("/api/scan")
    def post_scan():
        if not rt.ready:
            raise HTTPException(409, rt.db_error or "動画フォルダとDBが設定されていません．")
        if not rt.folder_available():
            raise HTTPException(409, "動画フォルダを参照できません．接続を確認するか，場所を指定し直してください．")
        if not rt.start_scan():
            raise HTTPException(409, "走査は既に実行中です．")
        return {"started": True}

    @app.post("/api/backup")
    def post_backup():
        if not rt.ready:
            raise HTTPException(409, "DBが設定されていません．")
        src = Path(rt.config.db_path)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = src.parent / "backups" / f"{src.stem}-backup-{stamp}.sqlite3"
        try:
            dbm.backup(src, dest)
        except (dbm.DbError, OSError, sqlite3.Error) as exc:
            raise HTTPException(500, f"バックアップに失敗しました（{exc}）．") from exc
        return {"path": str(dest)}

    @app.post("/api/media/regenerate")
    def post_regenerate(body: RegenerateIn):
        """サムネイル・プレビューを消して作り直す．原本と評価には触れない．"""
        if not rt.ready or not rt.cache or not rt.worker:
            raise HTTPException(409, "DBが設定されていません．")
        kinds = ("preview",) if body.kind == "preview" else ("poster", "preview")
        removed = rt.cache.reset(kinds)
        rt.worker.wake()
        return {"removed": removed}

    # ---- タグと名前（どちらも，動画に複数付けられる選択式の分類） ----

    def register_labels(kind: str, table: str, key: str, link: str, word: str,
                        unlink: str | None = None) -> None:
        """link は，動画との結び付きを持つ表．unlink は，結び付きを外すSQL（省略時は行を消す）．"""
        unlink = unlink or f"DELETE FROM {link} WHERE {key}=?"
        def listing(conn: sqlite3.Connection) -> list[dict]:
            return [dict(r) for r in conn.execute(
                f"SELECT t.{key}, t.name, COUNT(l.video_id) AS video_count"
                f" FROM {table} t LEFT JOIN {link} l USING ({key})"
                f" GROUP BY t.{key} ORDER BY t.position, t.{key}")]

        def clean(body: TagIn) -> str:
            name = body.name.strip()
            if not name:
                raise HTTPException(400, f"{word}を入力してください．")
            return name

        @app.get(f"/api/{kind}", name=f"list_{kind}")
        def get_labels():
            with database() as conn:
                return listing(conn)

        @app.post(f"/api/{kind}", name=f"add_{kind}")
        def post_label(body: TagIn):
            name = clean(body)
            with database() as conn:
                try:
                    with conn:
                        cur = conn.execute(  # 新しいものは末尾に置く
                            f"INSERT INTO {table} (name, position) VALUES"
                            f" (?, (SELECT COALESCE(MAX(position), 0) + 1 FROM {table}))",
                            (name,))
                except sqlite3.IntegrityError as exc:
                    raise HTTPException(409, f"同じ{word}が既にあります．") from exc
                return {key: cur.lastrowid, "name": name, "video_count": 0}

        @app.put(f"/api/{kind}/order", name=f"order_{kind}")
        def put_order(body: OrderIn):
            """表示順を，渡された並びにする．全件を過不足なく渡すこと．"""
            with database() as conn:
                with conn:
                    current = {r[0] for r in conn.execute(f"SELECT {key} FROM {table}")}
                    if len(set(body.ids)) != len(body.ids) or set(body.ids) != current:
                        raise HTTPException(
                            409, "一覧が変わっています．画面を更新してからやり直してください．")
                    conn.executemany(
                        f"UPDATE {table} SET position=? WHERE {key}=?",
                        [(i + 1, g) for i, g in enumerate(body.ids)])
                return listing(conn)

        @app.put(f"/api/{kind}/{{label_id}}", name=f"rename_{kind}")
        def put_label(label_id: int, body: TagIn):
            name = clean(body)
            with database() as conn:
                try:
                    with conn:
                        cur = conn.execute(
                            f"UPDATE {table} SET name=? WHERE {key}=?", (name, label_id))
                except sqlite3.IntegrityError as exc:
                    raise HTTPException(409, f"同じ{word}が既にあります．") from exc
                if cur.rowcount == 0:
                    raise HTTPException(404, f"{word}が見つかりません．")
            return {key: label_id, "name": name}

        @app.delete(f"/api/{kind}/{{label_id}}", name=f"delete_{kind}")
        def delete_label(label_id: int, force: bool = False):
            """force を付けると，使っている動画から外してから削除する．"""
            with database() as conn:
                try:
                    with conn:
                        if force:
                            conn.execute(unlink, (label_id,))
                        conn.execute(f"DELETE FROM {table} WHERE {key}=?", (label_id,))
                except sqlite3.IntegrityError as exc:
                    raise HTTPException(
                        409, "使っている動画があるため削除できません．") from exc
            return {"deleted": True}

    register_labels("tags", "tags", "tag_id", "video_tags", "タグ名")
    # ジャンルは1本に1つで，evaluations.genre_id に持つ．外すときは行を消さず NULL にする
    register_labels("genres", "genres", "genre_id", "evaluations", "ジャンル名",
                    unlink="UPDATE evaluations SET genre_id=NULL WHERE genre_id=?")
    register_labels("names", "names", "name_id", "video_names", "名前")

    # ---- 動画と評価 -------------------------------------------------

    @app.get("/api/videos")
    def get_videos(
        q: str = "",
        rated: Literal["all", "rated", "unrated"] = "all",
        status: Literal["present", "missing", "all"] = "present",
        tag: str = "",
        genre: str = "",
        name: str = "",
        score_min: int | None = Query(default=None, ge=0, le=100),
        score_max: int | None = Query(default=None, ge=0, le=100),
        sort: Literal["title", "score", "created", "duration", "evaluated"] = "title",
        order: Literal["asc", "desc"] = "asc",
    ):
        where, args = [], []
        for term in q.split():
            where.append(
                "(v.title LIKE ? ESCAPE '\\' OR v.relative_path LIKE ? ESCAPE '\\'"
                " OR e.memo LIKE ? ESCAPE '\\'"
                " OR EXISTS (SELECT 1 FROM video_names vn JOIN names n USING (name_id)"
                "  WHERE vn.video_id = v.video_id AND n.name LIKE ? ESCAPE '\\'))")
            args += [_like(term)] * 4
        if rated == "rated":
            where.append("e.score IS NOT NULL")
        elif rated == "unrated":
            where.append("e.score IS NULL")
        if status == "present":
            where.append("v.file_status = 'present'")
        elif status == "missing":
            where.append("v.file_status <> 'present'")
        for value, link, key, word in ((tag, "video_tags", "tag_id", "タグ"),
                                       (name, "video_names", "name_id", "名前")):
            if value == "none":
                where.append(f"NOT EXISTS (SELECT 1 FROM {link} l"
                             " WHERE l.video_id = v.video_id)")
            elif value:
                if not value.isdigit():
                    raise HTTPException(400, f"{word}の指定が正しくありません．")
                where.append(f"EXISTS (SELECT 1 FROM {link} l"
                             f" WHERE l.video_id = v.video_id AND l.{key} = ?)")
                args.append(int(value))
        if genre == "none":
            where.append("e.genre_id IS NULL")
        elif genre:
            if not genre.isdigit():
                raise HTTPException(400, "ジャンルの指定が正しくありません．")
            where.append("e.genre_id = ?")
            args.append(int(genre))
        if score_min is not None:
            where.append("e.score >= ?")
            args.append(score_min)
        if score_max is not None:
            where.append("e.score <= ?")
            args.append(score_max)
        sql = select_item
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY " + SORTS[sort].format(o=order.upper())
        sql += ", v.title COLLATE NOCASE, v.video_id"
        with database() as conn:
            return [to_item(r) for r in conn.execute(sql, args)]

    def _detail(conn: sqlite3.Connection, video_id: str) -> dict:
        row = conn.execute(select_item + " WHERE v.video_id = ?", (video_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "動画が見つかりません．")
        d = to_item(row)
        d["memo"] = conn.execute(
            "SELECT memo FROM evaluations WHERE video_id=?", (video_id,)).fetchone()[0]
        return d

    @app.get("/api/videos/{video_id}")
    def get_video(video_id: str):
        with database() as conn:
            return _detail(conn, video_id)

    @app.put("/api/videos/{video_id}/evaluation")
    def put_evaluation(video_id: str, body: EvaluationIn):
        with database() as conn:
            if conn.execute("SELECT 1 FROM videos WHERE video_id=?",
                            (video_id,)).fetchone() is None:
                raise HTTPException(404, "動画が見つかりません．")
            if body.score is not None and body.score < dbm.INPUT_SCORE_MIN:
                # 以前に付けた60点未満の得点は，変えずに保存し直すことだけ認める
                current = conn.execute(
                    "SELECT score FROM evaluations WHERE video_id=?", (video_id,)).fetchone()
                if current is None or current[0] != body.score:
                    raise HTTPException(
                        400, f"得点は {dbm.INPUT_SCORE_MIN}〜{dbm.SCORE_MAX} の整数で入力してください．")
            now = dbm.now_iso()
            try:
                with conn:
                    conn.execute(
                        "UPDATE evaluations SET score=?, memo=?, genre_id=?,"
                        " updated_at=? WHERE video_id=?",
                        (body.score, body.memo, body.genre_id, now, video_id))
                    conn.execute("DELETE FROM video_tags WHERE video_id=?", (video_id,))
                    conn.executemany(
                        "INSERT INTO video_tags (video_id, tag_id) VALUES (?, ?)",
                        [(video_id, g) for g in sorted(set(body.tag_ids))])
                    conn.execute("DELETE FROM video_names WHERE video_id=?", (video_id,))
                    conn.executemany(
                        "INSERT INTO video_names (video_id, name_id) VALUES (?, ?)",
                        [(video_id, n) for n in sorted(set(body.name_ids))])
                    if body.title is not None:
                        title = body.title.strip()
                        if not title:
                            raise HTTPException(400, "タイトルを入力してください．")
                        conn.execute(
                            "UPDATE videos SET title=?, updated_at=? WHERE video_id=?",
                            (title, now, video_id))
            except sqlite3.IntegrityError as exc:
                raise HTTPException(400, "保存できない値です（ジャンル，タグ，名前，または得点）．") from exc
            return _detail(conn, video_id)

    @app.put("/api/videos/{video_id}/file-name")
    def put_file_name(video_id: str, body: FileNameIn):
        """動画ファイルの名前を変える（拡張子と置き場所はそのまま）．"""
        with database() as conn:
            with rt.lock:  # 走査と同時に動かさない（走査が別の動画として登録し直すのを防ぐ）
                if rt.scan["running"]:
                    raise HTTPException(409, "走査中は名前を変えられません．終わってからやり直してください．")
                try:
                    scanner.rename_file(conn, rt.config.video_dir, video_id, body.name)
                except scanner.RenameError as exc:
                    raise HTTPException(409, str(exc)) from exc
            return _detail(conn, video_id)

    @app.delete("/api/videos/{video_id}")
    def delete_video(video_id: str):
        """動画ファイルをゴミ箱へ移し，登録，評価，サムネイル，プレビューを消す．"""
        with database() as conn:
            with rt.lock:  # 走査と同時に動かさない
                if rt.scan["running"]:
                    raise HTTPException(409, "走査中は削除できません．終わってからやり直してください．")
                try:
                    scanner.trash_file(conn, rt.config.video_dir, video_id)
                except scanner.TrashError as exc:
                    raise HTTPException(409, str(exc)) from exc
        rt.cache.remove(video_id)
        return {"deleted": True}

    @app.get("/api/videos/{video_id}/relink-candidates")
    def get_relink_candidates(video_id: str):
        with database() as conn:
            return scanner.relink_candidates(conn, video_id)

    @app.post("/api/videos/{video_id}/relink")
    def post_relink(video_id: str, body: RelinkIn):
        with database() as conn:
            try:
                scanner.relink(conn, video_id, body.target_video_id)
            except scanner.RelinkError as exc:
                raise HTTPException(409, str(exc)) from exc
            if conn.execute("SELECT 1 FROM videos WHERE video_id=?",
                            (body.target_video_id,)).fetchone() is None:
                rt.cache.remove(body.target_video_id)
            if rt.worker:
                rt.worker.wake()
            return _detail(conn, video_id)

    # ---- 配信（登録済みの動画IDを解決したものだけ） -----------------

    def _present_row(video_id: str) -> sqlite3.Row:
        with database() as conn:
            row = conn.execute(
                "SELECT relative_path, size_bytes, mtime_ns FROM videos"
                " WHERE video_id=? AND file_status='present'", (video_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "動画が見つかりません．")
        return row

    @app.get("/media/video/{video_id}")
    def media_video(video_id: str):
        row = _present_row(video_id)
        path = scanner.resolve_path(rt.config.video_dir, row["relative_path"])
        if path is None:
            raise HTTPException(404, "動画ファイルが見つかりません．")
        return FileResponse(
            path, media_type=MIME.get(path.suffix.lower(), "application/octet-stream"),
            headers={"Cache-Control": "no-store"})

    def _cached(kind: str, video_id: str, media_type: str) -> FileResponse:
        row = _present_row(video_id)
        source = [row["size_bytes"], row["mtime_ns"]]
        if rt.cache.status(kind, video_id, source) != "ok":
            raise HTTPException(404, "まだ生成されていません．")
        return FileResponse(rt.cache.media_path(kind, video_id), media_type=media_type,
                            headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/media/poster/{video_id}")
    def media_poster(video_id: str):
        return _cached("poster", video_id, "image/jpeg")

    @app.get("/media/preview/{video_id}")
    def media_preview(video_id: str):
        return _cached("preview", video_id, "video/mp4")

    @app.get("/api/{rest:path}")
    @app.get("/media/{rest:path}")
    def not_found(rest: str):
        raise HTTPException(404, "見つかりません．")

    # ---- 画面（同梱した静的ファイルだけ） ---------------------------

    if FRONTEND_DIST.is_dir():
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="ui")
    else:
        @app.get("/")
        def no_ui():
            return PlainTextResponse(
                "画面のビルドがありません．frontend で npm run build を実行してください．",
                status_code=503)

    app.add_middleware(Guard, rt=rt)
    return app
