# 管理DBの仕様（スキーマ版 4）

この文書は，VideoRank（旧称 video_rater）の管理DBを別のシステムから読むための仕様である．新システムは，動画フォルダとDBファイルの2点だけを受け取り，この文書に従って動画と評価の対応を復元する．旧アプリの設定やキャッシュは不要である．

`tools/verify_handover.py` は，この文書だけに従って書いた検証プログラムで，アプリのコードを使わない．別実装の最小例として参照できる．

## 形式

- SQLite 3 の単一ファイル．文字コードはUTF-8．
- ジャーナルモードは既定（DELETE）のままなので，アプリ終了後は1ファイルで完結する．稼働中に引き継ぐ場合は，アプリの「DBのバックアップを作る」で作った1ファイルを使う（SQLiteのバックアップ機能で作成し，整合性検査を通したもの）．
- 外部キー制約を使う．接続のたびに `PRAGMA foreign_keys = ON` を実行すること．
- 正式なDDLは `backend/app/schema/v3.sql` にある．

## 版の確認

最初に `meta` 表の `schema_version` を読む．値が `3` でなければ，この文書の定義は当てはまらない．その場合は理由を表示して終了し，DBを書き換えないこと．確認は読み取り専用で開いて行う．

値が `1`・`2`・`3` のDBは旧版である．VideoRank で一度開くと，移行前の状態を `backups/` に残したうえで版4に移行される（末尾の「版ごとの変更点」を参照）．

## 表

### meta

キーと値の組．`key TEXT PRIMARY KEY`，`value TEXT NOT NULL`．

| key | 内容 |
|---|---|
| schema_version | スキーマ版．この文書では `4` |
| db_id | DBごとの識別子（UUID）．キャッシュの置き場所の区別に使う．バックアップも同じ値を持つ |
| score_min，score_max | 得点の範囲．`0` と `100` |
| created_at | DBの作成日時 |
| created_by | 作成したアプリ名．`VideoRank`．改称前に作ったDBは旧称の `video_rater` のまま |

### videos

動画1本につき1行．

| 列 | 型 | 内容 |
|---|---|---|
| video_id | TEXT，主キー | 変わらない識別子（UUID文字列）．評価はこのIDに結び付く |
| relative_path | TEXT，必須 | 動画フォルダを起点とする相対パス．詳細は下記 |
| title | TEXT，必須 | 表示タイトル．初期値は拡張子を除いたファイル名．アプリの視聴画面でファイル名を変えると，relative_path と一緒に新しい名前になる |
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
| score | INTEGER | 得点．下記 |
| memo | TEXT，必須 | 動画全体へのメモ．複数行可．なしは空文字 |
| updated_at | TEXT，必須 | 評価の更新日時 |
| genre_id | INTEGER | ジャンル．genres への外部キー．動画1本に1つだけで，なしは NULL．使用中のジャンルは，この列を先に NULL にしないと削除できない |

### genres

ジャンルの名前の一覧．`genre_id INTEGER PRIMARY KEY`，`name TEXT NOT NULL UNIQUE`（空白だけの名前は不可），`position INTEGER NOT NULL DEFAULT 0`．

ジャンルは動画1本に1つだけ付けられ，evaluations の `genre_id` 列に持つ（結び付けるための別の表はない）．

`position` は利用者が決めた表示順で，小さい順に並べる．同じ値のときは genre_id の小さい順とする．値は連番とは限らない．

版3までの「ジャンル」（1本に複数）は，版4では「タグ」になった．版4の「ジャンル」は，それとは別に新しく加えた分類である．

### tags

タグの名前の一覧．`tag_id INTEGER PRIMARY KEY`，`name TEXT NOT NULL UNIQUE`（空白だけの名前は不可），`position`（表示順．genres と同じ扱い）．

### video_tags

動画に付けたタグ．1行が「この動画にこのタグが付いている」ことを表す．動画1本に0個以上，いくつでも付けられる．

| 列 | 型 | 内容 |
|---|---|---|
| video_id | TEXT，必須 | videos への外部キー．動画の行を消すと消える |
| tag_id | INTEGER，必須 | tags への外部キー．使用中のタグは，この表の行を先に消さないと削除できない（アプリは，確認のうえ動画から外して削除する） |

主キーは (video_id, tag_id) の組で，同じタグを同じ動画に二重には付けられない．順序は持たない．タグが1つも付いていない動画は，この表に行がない．

### names，video_names

動画に付ける「名前」（出演者など，利用者が自由に登録する名前）．タグとまったく同じ構造で，タグとは別の一覧である．

- names：`name_id INTEGER PRIMARY KEY`，`name TEXT NOT NULL UNIQUE`（空白だけは不可），`position`（表示順．genres と同じ扱い）
- video_names：`video_id`（videos への外部キー．動画の行を消すと消える），`name_id`（names への外部キー．使用中の名前は，この表の行を先に消さないと削除できない）．主キーは (video_id, name_id) の組

動画1本に0個以上，いくつでも付けられる．1つも付いていない動画は，video_names に行がない．

### watch_progress

拡張段階のための表で，版4のアプリは作成するだけで読み書きしない．

- watch_progress：`video_id`（主キー），`status`（`unwatched`，`watching`，`watched`），`position_seconds`，`last_watched_at`

視聴状態は採点状態から独立している．

## 値の表現

### 得点と未採点

- 得点は 0〜100 の整数．CHECK制約で，整数以外と範囲外を拒否する．
- アプリの画面で新しく付けられる得点は 60〜100 に限っている（2026年12月6日から）．DBの制約と meta の `score_min` は 0 のままで，それ以前に付けた60点未満の得点も有効な値として残り得る．
- 未採点は SQL の `NULL`．0点は整数の `0`．両者は別物として扱う．
- 得点が NULL のまま，メモだけが入っている行や，ジャンル・タグ・名前だけが付いている動画があり得る．

### 日時

UTCのISO 8601，秒まで，末尾に `Z`．例：`2026-12-05T01:23:45Z`．

### 相対パス

- 動画フォルダの直下のファイル名そのもの（版4では下位フォルダを扱わない）．区切り文字や `..` は含まない．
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
4. `file_status = 'present'` の各行について，video_id から relative_path を引き，新しい動画フォルダを起点にファイルを特定して再生する．得点とメモは同じ video_id で evaluations から，ジャンルは evaluations の genre_id と genres から，タグは video_tags と tags から，名前は video_names と names から取得する．
5. 評価を編集したら evaluations の同じ行を更新し，updated_at を書き換える．ジャンルは evaluations の genre_id を書き換える．タグと名前の付け外しは video_tags・video_names の行の追加・削除で行い，同じく evaluations の updated_at を書き換える．

## 版ごとの変更点

| 版 | 内容 |
|---|---|
| 1 | 初版．ジャンルは動画1本に1つで，evaluations の `genre_id` 列（genres への外部キー，なしは NULL）に持っていた |
| 2 | ジャンルを動画1本に複数付けられるようにした．`video_genres` 表を追加し，evaluations から `genre_id` 列を除いた．それ以外の表と列は版1と同じ |
| 3 | genres に表示順の `position` 列を追加した．「名前」のための `names`，`video_names` 表を追加した．それ以外は版2と同じ |
| 4 | それまでの「ジャンル」（1本に複数）を「タグ」と呼び替え，`genres`・`video_genres` の内容を `tags`・`video_tags` に移した（番号，名前，表示順，付け方はそのまま）．1本に1つだけ付ける新しい「ジャンル」を加え，`genres` を空で作り直し，evaluations に `genre_id` 列を追加した |

### 旧版からの移行

手順は `backend/app/schema/` の `migrate_v1_to_v2.sql`，`migrate_v2_to_v3.sql`，`migrate_v3_to_v4.sql` にある．

- 版1→2：`genre_id` が NULL でない行を，そのまま video_genres の1行に移す．
- 版2→3：genres に `position` を追加し，初期値をそれまでの表示順（名前順）の連番にする．names，video_names を空で作る．
- 版3→4：genres と video_genres の全行を，同じ番号のまま tags と video_tags に移す（`genre_id` は `tag_id` になる）．genres を空で作り直し，evaluations に `genre_id`（すべて NULL）を追加する．版3で予約だけしてあった tags・video_tags が空でなければ，移行しない．

いずれも，得点，メモ，更新日時，動画の行，付けてあった分類（版4ではタグ），`db_id` は変わらない．

アプリは，旧版のDBを開いたときに，現在の版まで順に自動で移行する．先に移行前の状態を，DBと同じフォルダの `backups/<DB名>-before-v<移行先の版>-<日時>.sqlite3` に残し，これを作れなければ移行しない．移行は版を1つ上げるごとに1つのトランザクションで行い，途中で失敗したとき，および移行前後で内容（評価の件数，ジャンルの件数と名前）が合わないときは，その段階を取り消して元のまま残す．

移行後のDBは，古い版のアプリでは開けない（「対応外の版」として拒否され，変更されない）．古い版のアプリに戻す場合は，`backups/` に残した移行前のファイルを使う．

スキーマを変えるときは版を上げ，この表に変更点を追記し，`backend/app/schema/` に新しいDDLと移行手順を置く．
