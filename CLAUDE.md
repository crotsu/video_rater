# VideoRank 開発制約

アプリの名前は VideoRank（旧称 video_rater）．リポジトリ名，設定フォルダ，環境変数，DBの `created_by` も VideoRank に揃えた．旧称の設定フォルダ（`~/Library/Application Support/video_rater`）が残っている端末では，起動時に新しい名前へ移す．

開発の基準は `docs/requirements.md` とする．R01〜R05は確定要件であり，変更には利用者の承認が必要．第12節は未承認の検討事項であり，確定扱いしない．

## 実データに触れない

- 実動画，評価DB，実ファイル名，メモ，派生データ（サムネイル，プレビュー，ログ）を読まない．一覧表示もしない．
- 実データはこのリポジトリの外にある（例：隣の `../動画/`）．リポジトリの外へアクセスしない．
- 実データをコンテキスト，外部API，Git/GitHubへ渡さない．
- 開発と自動試験は，合成動画と架空の評価だけで行う．
- 実データのパスは，利用者がアプリの設定画面で指定する．コード，テスト，ドキュメントに実パスを書かない．

## 実装上の制約

- 待受は 127.0.0.1 のみ．端末外への通信を行う機能，外部CDN，アクセス解析，外部エラー報告を入れない．
- 動画原本の内容は読取専用で扱う．移動をしない．名前だけは，利用者が視聴画面で指示したときに `scanner.rename_file` で変える（利用者の承認済み．拡張子と置き場所は変えず，上書きしない）．それ以外の場所で改名しない．
- 動画原本の削除は，利用者が視聴画面で指示して確認したときに限り，`scanner.trash_file` でゴミ箱へ移す（利用者の承認済み．完全には消さない）．それ以外の場所で削除しない．
- 自動試験では，合成動画を利用者のゴミ箱に入れない（`VIDEORANK_TRASH_DIR` で一時フォルダへ移す．`tests/conftest.py` が設定する）．
- ログにファイル名やメモを書かない．video_id を使う．

## 文書

- 文書で `**` による強調を使わない．
- 実装後は受入試験（A01〜）の結果と未達項目を報告する．

## コマンド

- 準備：`./setup.sh`（初回のみ）　起動：`./start.sh`
- 試験：`backend/.venv/bin/python -m pytest`（画面の試験を除くなら `--deselect tests/test_ui.py`）
- 画面を変更したら `cd frontend && npm run build`．試験は `frontend/dist` を使う
- 手動確認用の合成動画：`python3 tests/make_videos.py 出力フォルダ --count 30`

## 構成

- `backend/app/`：FastAPI．`db.py`（スキーマ版・バックアップ），`scanner.py`（走査・再対応付け），`media.py`（サムネイル・プレビュー生成），`main.py`（API・配信・アクセス制限）
- `frontend/src/`：React + TypeScript．一覧（`ListView`），視聴・採点（`WatchView`），管理・設定（`ManageView`）
- `tools/verify_handover.py`：引継ぎの検証プログラム．アプリのコードを import しないこと
- DBのスキーマを変えるときは，版を上げて `docs/database.md` を更新し，`backend/app/schema/` に新しいDDLと移行手順を置く．旧版のDBは，バックアップしてから移行する（`db.py` の `prepare_db`）
