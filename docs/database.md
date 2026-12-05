# 管理DBの仕様（スキーマ版 1）

この文書は，video_rater の管理DBを別のシステムから読むための仕様である．新システムは，動画フォルダとDBファイルの2点だけを受け取り，この文書に従って動画と評価の対応を復元する．旧アプリの設定やキャッシュは不要である．

`tools/verify_handover.py` は，この文書だけに従って書いた検証プログラムで，アプリのコードを使わない．別実装の最小例として参照できる．

## 形式

- SQLite 3 の単一ファイル．文字コードはUTF-8．
- ジャーナルモードは既定（DELETE）のままなので，アプリ終了後は1ファイルで完結する．稼働中に引き継ぐ場合は，アプリの「DBのバックアップを作る」で作った1ファイルを使う（SQLiteのバックアップ機能で作成し，整合性検査を通したもの）．
- 外部キー制約を使う．接続のたびに `PRAGMA foreign_keys = ON` を実行すること．
- 正式なDDLは `backend/app/schema/v1.sql` にある．

## 版の確認

最初に `meta` 表の `schema_version` を読む．値が `1` でなければ，この文書の定義は当てはまらない．その場合は理由を表示して終了し，DBを書き換えないこと．確認は読み取り専用で開いて行う．

## 表

### meta

キーと値の組．`key TEXT PRIMARY KEY`，`value TEXT NOT NULL`．

| key | 内容 |
|---|---|
| schema_version | スキーマ版．この文書では `1` |
| db_id | DBごとの識別子（UUID）．キャッシュの置き場所の区別に使う．バックアップも同じ値を持つ |
| score_min，score_max | 得点の範囲．`0` と `100` |
| created_at | DBの作成日時 |
| created_by | 作成したアプリ名 |

### videos

動画1本につき1行．

| 列 | 型 | 内容 |
|---|---|---|
| video_id | TEXT，主キー | 変わらない識別子（UUID文字列）．評価はこのIDに結び付く |
| relative_path | TEXT，必須 | 動画フォルダを起点とする相対パス．詳細は下記 |
| title | TEXT，必須 | 表示タイトル．初期値は拡張子を除いたファイル名．編集しても実ファイル名は変わらない |
| duration_seconds | REAL | 再生時間（秒）．取得できなければ NULL |
| width，height | INTEGER | 表示上の解像度（回転を反映）．取得できなければ NULL |
| size_bytes | INTEGER | ファイルサイズ |
| mtime_ns | INTEGER | ファイルの更新時刻（UNIX時刻，ナノ秒） |
| content_hash | TEXT | 内容の指紋．詳細は下記 |
| file_status | TEXT，必須 | `present`，`missing`，`replaced` のいずれか |
| created_at，updated_at | TEXT，必須 | 登録日時，この行の更新日時 |

file_status の意味：

- `present`：前回の走査でファイルを確認できた．
- `missing`：所在不明．評価は保持している．
- `replaced`：要確認．同じ名前のファイルが別の内容に差し替わっていた．元の評価はこの行に保持し，差し替え後のファイルは別の video_id で登録される．

`present` の行に限り，relative_path は一意である（部分一意インデックス）．`missing`・`replaced` の行は，同じパスの履歴として複数残り得る．

### evaluations

動画ごとの現在の評価．videos の各行に対して必ず1行ある（登録時に空の行を作り，以後は同じ行を更新する）．

| 列 | 型 | 内容 |
|---|---|---|
| video_id | TEXT，主キー | videos への外部キー（動画の行を消すと評価も消える） |
| genre_id | INTEGER | genres への外部キー．ジャンルなしは NULL．使用中のジャンルは削除できない |
| score | INTEGER | 得点．下記 |
| memo | TEXT，必須 | 動画全体へのメモ．複数行可．なしは空文字 |
| updated_at | TEXT，必須 | 評価の更新日時 |

### genres

`genre_id INTEGER PRIMARY KEY`，`name TEXT NOT NULL UNIQUE`（空白だけの名前は不可）．動画1本に付くジャンルは1つ．

### tags，video_tags，watch_progress

拡張段階のための表で，版1のアプリは作成するだけで読み書きしない．

- tags：`tag_id`，`name`（一意）
- video_tags：`video_id`，`tag_id` の組（複合主キー）
- watch_progress：`video_id`（主キー），`status`（`unwatched`，`watching`，`watched`），`position_seconds`，`last_watched_at`

視聴状態は採点状態から独立している．

## 値の表現

### 得点と未採点

- 得点は 0〜100 の整数．CHECK制約で，整数以外と範囲外を拒否する．
- 未採点は SQL の `NULL`．0点は整数の `0`．両者は別物として扱う．
- 得点が NULL のまま，ジャンルやメモだけが入っている行があり得る．

### 日時

UTCのISO 8601，秒まで，末尾に `Z`．例：`2026-12-05T01:23:45Z`．

### 相対パス

- 動画フォルダの直下のファイル名そのもの（版1では下位フォルダを扱わない）．区切り文字や `..` は含まない．
- UnicodeのNFCに正規化して保存する．ファイルシステム上の名前がNFDの場合があるので，新システムは，その名前のファイルが見つからなければ，フォルダ内の名前をNFCに正規化して照合すること．
- 絶対パスは保存しない．動画フォルダ全体を別の場所へ移しても，新しい場所を起点に同じ相対パスで特定できる．

### 内容の指紋（content_hash）

`s1:` に続けて，次のバイト列のSHA-256（16進）を置く．

1. ファイルサイズ（バイト数）の10進表記
2. ファイルが3MiB以下なら全内容．それより大きければ，先頭1MiB，中央1MiB（開始位置は (サイズ − 1MiB) ÷ 2 の切り捨て），末尾1MiB

全内容のハッシュではない．改名や差し替えの検知に使う目印であり，厳密な同一性の証明が必要な場合は全内容を比較すること．

## 引継ぎの手順

1. 旧システムで保存を終え，バックアップ機能で単独のDBファイルを作る．
2. 新システムに，動画フォルダとそのDBファイルを指定する．
3. 新システムは schema_version を確認する．
4. `file_status = 'present'` の各行について，video_id から relative_path を引き，新しい動画フォルダを起点にファイルを特定して再生する．評価は同じ video_id で evaluations から取得する．
5. 評価を編集したら evaluations の同じ行を更新し，updated_at を書き換える．

## 版ごとの変更点

| 版 | 内容 |
|---|---|
| 1 | 初版 |

スキーマを変えるときは版を上げ，この表に変更点を追記し，`backend/app/schema/` に新しいDDLと移行手順を置く．
