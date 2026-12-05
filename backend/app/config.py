"""端末内の設定（動画フォルダとDBの場所）とセッショントークンの保存．

設定はリポジトリの外，利用者だけが読める場所に置く．
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path


def default_config_dir() -> Path:
    env = os.environ.get("VIDEO_RATER_CONFIG_DIR")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "video_rater"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "video_rater"


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


class ConfigStore:
    def __init__(self, config_dir: str | Path | None = None):
        self.dir = Path(config_dir) if config_dir else default_config_dir()
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._file = self.dir / "config.json"
        self.video_dir: str | None = None
        self.db_path: str | None = None
        if self._file.is_file():
            try:
                data = json.loads(self._file.read_text(encoding="utf-8"))
                self.video_dir = data.get("video_dir") or None
                self.db_path = data.get("db_path") or None
            except (OSError, ValueError):
                pass

    @property
    def configured(self) -> bool:
        return bool(self.video_dir and self.db_path)

    @property
    def cache_root(self) -> Path:
        return self.dir / "cache"

    def save(self, video_dir: str, db_path: str) -> None:
        self.video_dir = video_dir
        self.db_path = db_path
        _write_private(
            self._file,
            json.dumps(
                {"video_dir": video_dir, "db_path": db_path},
                ensure_ascii=False,
                indent=2,
            ),
        )

    def token(self) -> str:
        """ローカル画面だけが持つ合言葉．再起動後も同じ値を使う．"""
        path = self.dir / "session_token"
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if len(value) >= 32:
                return value
        value = secrets.token_urlsafe(32)
        _write_private(path, value)
        return value
