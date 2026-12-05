#!/bin/sh
# 起動．ネットワークは使わない（待受はこのPCの 127.0.0.1 だけ）．
set -e
cd "$(dirname "$0")"

if [ ! -x backend/.venv/bin/python ] || [ ! -f frontend/dist/index.html ]; then
  echo "準備がまだです．先に ./setup.sh を実行してください．"
  exit 1
fi

cd backend
exec .venv/bin/python -m app
