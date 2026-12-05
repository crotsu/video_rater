#!/bin/sh
# 初回の準備（依存パッケージの取得にだけネットワークを使う）．
# 動画やDBには触れない．
set -e
cd "$(dirname "$0")"

command -v ffmpeg >/dev/null || { echo "ffmpeg が見つかりません．先に入れてください．"; exit 1; }
command -v ffprobe >/dev/null || { echo "ffprobe が見つかりません．先に入れてください．"; exit 1; }

python3 -m venv backend/.venv
backend/.venv/bin/pip install --quiet --upgrade pip
backend/.venv/bin/pip install --quiet -r backend/requirements.txt

(cd frontend && npm ci --no-fund --no-audit && npm run build)

echo "準備ができました．./start.sh で起動します．"
