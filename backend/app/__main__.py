"""起動： python -m app

この端末のループバック（127.0.0.1）だけで待ち受ける．
"""

from __future__ import annotations

import os
import threading
import webbrowser

import uvicorn

from .config import ConfigStore
from .main import create_app

HOST = "127.0.0.1"  # 変更できる設定項目にしない


def main() -> None:
    port = int(os.environ.get("VIDEO_RATER_PORT", "8765"))
    config = ConfigStore()
    app = create_app(config, port, scan_on_start=True)
    url = f"http://{HOST}:{port}/?token={config.token()}"
    print(f"video_rater を起動しました．ブラウザで開くURL：\n  {url}\n終了するには Ctrl+C を押します．",
          flush=True)
    if not os.environ.get("VIDEO_RATER_NO_BROWSER"):
        threading.Timer(1.0, webbrowser.open, [url]).start()
    uvicorn.run(app, host=HOST, port=port, log_level="warning", access_log=False,
                server_header=False)


if __name__ == "__main__":
    main()
