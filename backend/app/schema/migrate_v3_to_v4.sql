-- スキーマ版 3 → 4 の移行．これまでの「ジャンル」（1本に複数）を「タグ」と呼び替え，
-- 1本に1つだけ付ける新しい「ジャンル」を追加する．
-- アプリは，移行前のDBをバックアップしてから，これを1つのトランザクションで実行する．
-- 版3で予約だけしてあった空の tags，video_tags は，作り直す（アプリは空であることを先に確かめる）．

DROP TABLE video_tags;
DROP TABLE tags;

CREATE TABLE tags (
    tag_id   INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    position INTEGER NOT NULL DEFAULT 0
);
INSERT INTO tags (tag_id, name, position)
    SELECT genre_id, name, position FROM genres;

CREATE TABLE video_tags (
    video_id TEXT NOT NULL REFERENCES videos (video_id) ON DELETE CASCADE,
    tag_id   INTEGER NOT NULL REFERENCES tags (tag_id) ON DELETE RESTRICT,
    PRIMARY KEY (video_id, tag_id)
) WITHOUT ROWID;
INSERT INTO video_tags (video_id, tag_id)
    SELECT video_id, genre_id FROM video_genres;
CREATE INDEX idx_video_tags_tag ON video_tags (tag_id);

DROP TABLE video_genres;
DROP TABLE genres;

-- 新しいジャンル．最初は空．
CREATE TABLE genres (
    genre_id INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    position INTEGER NOT NULL DEFAULT 0
);
ALTER TABLE evaluations
    ADD COLUMN genre_id INTEGER REFERENCES genres (genre_id) ON DELETE RESTRICT;
CREATE INDEX idx_evaluations_genre ON evaluations (genre_id);

UPDATE meta SET value = '4' WHERE key = 'schema_version';
