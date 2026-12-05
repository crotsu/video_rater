-- スキーマ版 1 → 2 の移行．ジャンルを動画1本に複数付けられるようにする．
-- アプリは，移行前のDBをバックアップしてから，これを1つのトランザクションで実行する
-- （BEGIN と COMMIT はアプリ側で行い，途中で失敗したら全体を取り消す）．
-- 外部キー制約は，実行の間だけ無効にしておくこと（PRAGMA foreign_keys = OFF）．

CREATE TABLE video_genres (
    video_id TEXT NOT NULL REFERENCES videos (video_id) ON DELETE CASCADE,
    genre_id INTEGER NOT NULL REFERENCES genres (genre_id) ON DELETE RESTRICT,
    PRIMARY KEY (video_id, genre_id)
) WITHOUT ROWID;

-- これまでの「1本に1つ」のジャンルを引き継ぐ
INSERT INTO video_genres (video_id, genre_id)
    SELECT video_id, genre_id FROM evaluations WHERE genre_id IS NOT NULL;

CREATE INDEX idx_video_genres_genre ON video_genres (genre_id);

-- evaluations から genre_id 列を除く（外部キーの付いた列は削除できないので作り直す）
CREATE TABLE evaluations_v2 (
    video_id   TEXT PRIMARY KEY
               REFERENCES videos (video_id) ON DELETE CASCADE,
    score      INTEGER CHECK (
                   score IS NULL
                   OR (typeof(score) = 'integer' AND score BETWEEN 0 AND 100)
               ),
    memo       TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
INSERT INTO evaluations_v2 (video_id, score, memo, updated_at)
    SELECT video_id, score, memo, updated_at FROM evaluations;
DROP TABLE evaluations;
ALTER TABLE evaluations_v2 RENAME TO evaluations;

UPDATE meta SET value = '2' WHERE key = 'schema_version';
