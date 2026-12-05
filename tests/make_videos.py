"""試験用の合成動画を作る．実動画は使わない．

単体でも使える：
    python tests/make_videos.py 出力フォルダ --count 30
"""

from __future__ import annotations

import argparse
import struct
import subprocess
from pathlib import Path


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args],
                   check=True, stdin=subprocess.DEVNULL)


def four_color(path: Path) -> None:
    """65秒．0〜20秒が赤，20〜40秒が緑，40〜60秒が青，60〜65秒が黄．音声付き．"""
    inputs: list[str] = []
    for color, seconds in (("red", 20), ("lime", 20), ("blue", 20), ("yellow", 5)):
        inputs += ["-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=12:d={seconds}"]
    _ffmpeg(*inputs, "-f", "lavfi", "-i", "sine=frequency=440:duration=65",
            "-filter_complex", "[0:v][1:v][2:v][3:v]concat=n=4:v=1:a=0[v]",
            "-map", "[v]", "-map", "4:a", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-g", "12", "-c:a", "aac", "-b:a", "48k",
            "-shortest", str(path))


def pattern(path: Path, seconds: float, size: str = "320x180",
            audio: bool = True, rate: int = 12) -> None:
    """動く試験パターン．縦動画や短い動画，音声なしの動画を作るのに使う．"""
    args = ["-f", "lavfi", "-i", f"testsrc2=s={size}:r={rate}:d={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "12"]
    if audio:
        args += ["-c:a", "aac", "-b:a", "48k", "-shortest"]
    _ffmpeg(*args, str(path))


def distinct_copy(base: bytes, n: int) -> bytes:
    """MP4の末尾に free ボックスを足し，再生内容は同じでバイト列だけ異なる複製を作る．"""
    payload = f"{n:016d}".encode()
    return base + struct.pack(">I", 8 + len(payload)) + b"free" + payload


def many(folder: Path, count: int, prefix: str = "動画") -> list[Path]:
    """ごく小さい動画を大量に作る（件数や一覧の応答を確かめる用）．"""
    folder.mkdir(parents=True, exist_ok=True)
    base_path = folder / ".base.mp4"
    pattern(base_path, 1, size="64x36", audio=False)
    base = base_path.read_bytes()
    base_path.unlink()
    paths = []
    for n in range(count):
        p = folder / f"{prefix}_{n:04d}.mp4"
        p.write_bytes(distinct_copy(base, n))
        paths.append(p)
    return paths


def demo_set(folder: Path, count: int) -> None:
    """手動確認用：色の変わる動画，縦動画，短い動画，その他多数．"""
    folder.mkdir(parents=True, exist_ok=True)
    four_color(folder / "四色_65秒.mp4")
    pattern(folder / "縦動画_30秒.mp4", 30, size="180x320")
    pattern(folder / "短い_8秒.mp4", 8)
    pattern(folder / "音声なし_45秒.mp4", 45, audio=False)
    for n in range(max(count - 4, 0)):
        pattern(folder / f"サンプル_{n:03d}.mp4", 22 + (n % 5) * 20, audio=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="合成動画を作る")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--count", type=int, default=20)
    ns = parser.parse_args()
    demo_set(ns.folder, ns.count)
    print(f"{ns.folder} に合成動画を作りました．")
