"""静止画サムネイルとホバー用プレビュー動画の生成・キャッシュ．

キャッシュは動画フォルダの外に置き，消しても原本から再生成できる．
生成は裏で1本ずつ進める．
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

from . import db as dbm
from .scanner import resolve_path

POSTER_PARAMS = {"version": 1, "long_side": 480}
PREVIEW_PARAMS = {
    "version": 2, "sections": 10, "length": 2.0,
    "fps": 12, "long_side": 320, "crf": 30,
}
MIN_FREE_BYTES = 300 * 1024 * 1024
_FFMPEG = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file"]


def plan_segments(duration: float | None) -> list[tuple[float, float]]:
    """原本を10等分し，各区間の先頭から最大2秒．(原本での開始秒, 長さ)の一覧を返す．

    1区間が2秒以下（全長20秒以下）なら，各区間をすべて使うことになり全長と同じなので，
    1本の区間として返す．
    """
    if not duration or duration <= 0:
        return []
    sections, length = PREVIEW_PARAMS["sections"], PREVIEW_PARAMS["length"]
    step = duration / sections
    if step <= length:
        return [(0.0, float(duration))]
    return [(i * step, length) for i in range(sections)]


def _scale(long_side: int) -> str:
    return (
        f"scale=w='if(gte(iw,ih),min({long_side},iw),-2)'"
        f":h='if(gte(iw,ih),-2,min({long_side},ih))',"
        "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
    )


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


class MediaCache:
    """キャッシュの場所と，完成品かどうかの判定．"""

    def __init__(self, root: Path):
        self.root = root
        self.posters = root / "posters"
        self.previews = root / "previews"
        self.tmp = root / "tmp"
        for d in (self.posters, self.previews, self.tmp):
            d.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._known: dict[tuple[str, str], tuple[list, str]] = {}
        self._epoch = 0  # reset のたびに進める．古い判定結果を覚え直さないため

    def media_path(self, kind: str, video_id: str) -> Path:
        if kind == "poster":
            return self.posters / f"{video_id}.jpg"
        return self.previews / f"{video_id}.mp4"

    def meta_path(self, kind: str, video_id: str) -> Path:
        base = self.posters if kind == "poster" else self.previews
        return base / f"{video_id}.json"

    def read_meta(self, kind: str, video_id: str) -> dict | None:
        try:
            return json.loads(self.meta_path(kind, video_id).read_text("utf-8"))
        except (OSError, ValueError):
            return None

    def status(self, kind: str, video_id: str, source: list) -> str:
        """'ok'（完成品あり）・'failed'（同じ原本で生成失敗済み）・'none'．"""
        key = (kind, video_id)
        with self._lock:
            epoch = self._epoch
            hit = self._known.get(key)
            if hit and hit[0] == source:
                return hit[1]
        params = POSTER_PARAMS if kind == "poster" else PREVIEW_PARAMS
        meta = self.read_meta(kind, video_id)
        state = "none"
        if meta and meta.get("source") == source and meta.get("params") == params:
            if meta.get("status") == "failed":
                state = "failed"
            elif meta.get("status") == "ok" and self.media_path(kind, video_id).is_file():
                state = "ok"
        with self._lock:
            if epoch == self._epoch:
                self._known[key] = (source, state)
        return state

    def reset(self, kinds: tuple[str, ...]) -> int:
        """指定した種類の生成物と記録（失敗の記録を含む）をすべて消す．消した完成品の数を返す．"""
        removed = 0
        for kind in kinds:
            base = self.posters if kind == "poster" else self.previews
            suffix = ".jpg" if kind == "poster" else ".mp4"
            for path in list(base.iterdir()):
                if path.suffix == ".json":
                    path.unlink(missing_ok=True)
            for path in list(base.iterdir()):
                if path.suffix == suffix:
                    path.unlink(missing_ok=True)
                    removed += 1
        with self._lock:
            self._epoch += 1
            self._known.clear()
        return removed

    def forget(self, video_id: str | None = None) -> None:
        with self._lock:
            if video_id is None:
                self._known.clear()
            else:
                self._known.pop(("poster", video_id), None)
                self._known.pop(("preview", video_id), None)

    def remove(self, video_id: str) -> None:
        for kind in ("poster", "preview"):
            self.media_path(kind, video_id).unlink(missing_ok=True)
            self.meta_path(kind, video_id).unlink(missing_ok=True)
        self.forget(video_id)

    def commit(self, kind: str, video_id: str, source: list,
               produced: Path | None, extra: dict | None = None) -> None:
        """一時ファイルを完成品へ原子的に切り替える．producedがNoneなら失敗を記録する．"""
        params = POSTER_PARAMS if kind == "poster" else PREVIEW_PARAMS
        meta = {"params": params, "source": source,
                "status": "ok" if produced else "failed"}
        meta.update(extra or {})
        self.meta_path(kind, video_id).unlink(missing_ok=True)
        if produced:
            os.replace(produced, self.media_path(kind, video_id))
        else:
            self.media_path(kind, video_id).unlink(missing_ok=True)
        _write_json(self.meta_path(kind, video_id), meta)
        with self._lock:
            self._known[(kind, video_id)] = (source, meta["status"])


class Generator:
    """ffmpegの実行．停止要求があれば実行中の処理を止める．"""

    def __init__(self, stop: threading.Event):
        self._stop = stop
        self._proc: subprocess.Popen | None = None

    def kill(self) -> None:
        proc = self._proc
        if proc and proc.poll() is None:
            proc.kill()

    def _run(self, cmd: list[str], timeout: int = 180) -> bool:
        if self._stop.is_set():
            return False
        try:
            self._proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            try:
                code = self._proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait()
                return False
        except OSError:
            return False
        finally:
            self._proc = None
        return code == 0 and not self._stop.is_set()

    def poster(self, src: Path, duration: float | None, out: Path) -> bool:
        at = min(max((duration or 0) * 0.1, 0.0), 10.0)
        for start in ([at, 0.0] if at > 0 else [0.0]):
            out.unlink(missing_ok=True)
            ok = self._run(_FFMPEG + [
                "-ss", f"{start:.3f}", "-i", f"file:{src}", "-frames:v", "1",
                "-an", "-sn", "-vf", _scale(POSTER_PARAMS["long_side"]),
                "-q:v", "4", "-f", "image2", "-y", str(out)])
            if ok and out.is_file() and out.stat().st_size > 0:
                return True
            if self._stop.is_set():
                break
        out.unlink(missing_ok=True)
        return False

    def preview(self, src: Path, duration: float | None, workdir: Path,
                out: Path) -> list[dict] | None:
        """各区間を縮小して連結した無音MP4を作る．成功時は区間対応表を返す．"""
        plan = plan_segments(duration)
        if not plan:
            return None
        shutil.rmtree(workdir, ignore_errors=True)
        workdir.mkdir(parents=True)
        fps = PREVIEW_PARAMS["fps"]
        vf = f"fps={fps}," + _scale(PREVIEW_PARAMS["long_side"]) + ",format=yuv420p"
        try:
            parts: list[tuple[Path, float, float]] = []
            for i, (start, length) in enumerate(plan):
                part = workdir / f"{i:05d}.mp4"
                ok = self._run(_FFMPEG + [
                    "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
                    "-i", f"file:{src}", "-an", "-sn", "-dn",
                    "-map", "0:v:0", "-vf", vf, "-c:v", "libx264",
                    "-preset", "veryfast", "-crf", str(PREVIEW_PARAMS["crf"]),
                    "-video_track_timescale", "12288",
                    "-f", "mp4", "-y", str(part)])
                if not ok:
                    return None
                parts.append((part, start, length))
            # 末尾の区間は，実際の長さが見積もりより短いことがある．
            last_frames = _count_frames(parts[-1][0])
            if last_frames == 0:
                parts.pop()
            elif last_frames is not None:
                part, start, _length = parts[-1]
                parts[-1] = (part, start, last_frames / fps)
            if not parts:
                return None
            listing = workdir / "list.txt"
            listing.write_text(
                "".join(f"file '{p.name}'\n" for p, _s, _l in parts), "utf-8")
            ok = self._run(_FFMPEG + [
                "-f", "concat", "-safe", "1", "-i", str(listing),
                "-c", "copy", "-an", "-movflags", "+faststart",
                "-f", "mp4", "-y", str(out)])
            if not ok or not out.is_file() or out.stat().st_size == 0:
                out.unlink(missing_ok=True)
                return None
            segments, at = [], 0.0
            for _p, start, length in parts:
                segments.append({"preview_start": round(at, 3),
                                 "source_start": round(start, 3),
                                 "length": round(length, 3)})
                at += length
            return segments
        finally:
            shutil.rmtree(workdir, ignore_errors=True)


def _count_frames(path: Path) -> int | None:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file",
             "-select_streams", "v:0", "-count_packets",
             "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0",
             "-i", f"file:{path}"],
            capture_output=True, timeout=60, stdin=subprocess.DEVNULL,
        ).stdout.decode().strip()
        return int(out.split(",")[0]) if out else 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


class MediaWorker(threading.Thread):
    """静止画を全件，その後プレビューを，裏で1本ずつ生成する．"""

    def __init__(self, db_path: str, video_dir: str, cache: MediaCache):
        super().__init__(daemon=True, name="media-worker")
        self.db_path = db_path
        self.video_dir = video_dir
        self.cache = cache
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self._gen = Generator(self._stop_event)
        self._skip: set[tuple[str, str]] = set()
        self._status_lock = threading.Lock()
        self._status = {
            "state": "idle", "videos": 0, "posters_ready": 0,
            "previews_ready": 0, "posters_failed": 0, "previews_failed": 0,
        }

    def status(self) -> dict:
        with self._status_lock:
            return dict(self._status)

    def _set(self, **kw) -> None:
        with self._status_lock:
            self._status.update(kw)

    def wake(self) -> None:
        self._skip.clear()
        self._set(state="running")
        self._wake.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()
        self._gen.kill()

    def _collect(self) -> list[tuple[str, dict]]:
        conn = dbm.connect(self.db_path)
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT video_id, relative_path, duration_seconds, size_bytes,"
                " mtime_ns FROM videos WHERE file_status='present'"
                " ORDER BY created_at, title")]
        finally:
            conn.close()
        counts = {"posters_ready": 0, "previews_ready": 0,
                  "posters_failed": 0, "previews_failed": 0}
        tasks: list[tuple[str, dict]] = []
        for kind in ("poster", "preview"):
            for row in rows:
                source = [row["size_bytes"], row["mtime_ns"]]
                state = self.cache.status(kind, row["video_id"], source)
                if state == "ok":
                    counts[f"{kind}s_ready"] += 1
                elif state == "failed":
                    counts[f"{kind}s_failed"] += 1
                elif (kind, row["video_id"]) not in self._skip:
                    tasks.append((kind, row))
        self._set(videos=len(rows), **counts)
        return tasks

    def _bump(self, key: str) -> None:
        with self._status_lock:
            self._status[key] += 1

    def _do(self, kind: str, row: dict) -> None:
        video_id = row["video_id"]
        source = [row["size_bytes"], row["mtime_ns"]]
        src = resolve_path(self.video_dir, row["relative_path"])
        if src is None:
            # 原本が見当たらない．次の走査で所在不明になるので，それまで試さない．
            self._skip.add((kind, video_id))
            return
        produced: Path | None = None
        extra: dict = {}
        if kind == "poster":
            tmp = self.cache.tmp / f"{video_id}.jpg"
            if self._gen.poster(src, row["duration_seconds"], tmp):
                produced = tmp
        else:
            tmp = self.cache.tmp / f"{video_id}.mp4"
            segments = self._gen.preview(
                src, row["duration_seconds"], self.cache.tmp / video_id, tmp)
            if segments:
                produced, extra = tmp, {"segments": segments}
        if self._stop_event.is_set():
            # 中断した生成物は完成品にしない．
            self.cache.tmp.joinpath(tmp.name).unlink(missing_ok=True)
            return
        self.cache.commit(kind, video_id, source, produced, extra)
        self._bump(f"{kind}s_ready" if produced else f"{kind}s_failed")

    def run(self) -> None:
        shutil.rmtree(self.cache.tmp, ignore_errors=True)
        self.cache.tmp.mkdir(parents=True, exist_ok=True)
        while not self._stop_event.is_set():
            self._wake.clear()
            try:
                tasks = self._collect()
            except Exception:
                tasks = []
            if not tasks:
                self._set(state="idle")
                self._wake.wait()
                continue
            for kind, row in tasks:
                if self._stop_event.is_set() or self._wake.is_set():
                    break
                if shutil.disk_usage(self.cache.root).free < MIN_FREE_BYTES:
                    # 空き容量が足りない間は生成を止める．採点は続けられる．
                    self._set(state="low_space")
                    self._wake.wait(60)
                    break
                self._set(state="running")
                try:
                    self._do(kind, row)
                except Exception:
                    self._skip.add((kind, row["video_id"]))
        self._set(state="stopped")
