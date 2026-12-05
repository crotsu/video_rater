-- video_rater 管理DB スキーマ版 1
-- 仕様の説明は docs/database.md を参照．

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE genres (
    genre_id INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0)
);

CREATE TABLE videos (
    video_id         TEXT PRIMARY KEY,
    relative_path    TEXT NOT NULL,
    title            TEXT NOT NULL,
    duration_seconds REAL,
    width            INTEGER,
    height           INTEGER,
    size_bytes       INTEGER,
    mtime_ns         INTEGER,
    content_hash     TEXT,
    file_status      TEXT NOT NULL
                     CHECK (file_status IN ('present', 'missing', 'replaced')),
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

-- 所在を確認できている動画に限り，同じ相対パスの二重登録を禁止する．
CREATE UNIQUE INDEX idx_videos_present_path
    ON videos (relative_path) WHERE file_status = 'present';
CREATE INDEX idx_videos_content_hash ON videos (content_hash);

CREATE TABLE evaluations (
    video_id   TEXT PRIMARY KEY
               REFERENCES videos (video_id) ON DELETE CASCADE,
    genre_id   INTEGER REFERENCES genres (genre_id) ON DELETE RESTRICT,
    score      INTEGER CHECK (
                   score IS NULL
                   OR (typeof(score) = 'integer' AND score BETWEEN 0 AND 100)
               ),
    memo       TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_evaluations_genre ON evaluations (genre_id);

-- 以下は拡張段階で使う．版1のアプリは作成だけ行う．
CREATE TABLE tags (
    tag_id INTEGER PRIMARY KEY,
    name   TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0)
);

CREATE TABLE video_tags (
    video_id TEXT NOT NULL REFERENCES videos (video_id) ON DELETE CASCADE,
    tag_id   INTEGER NOT NULL REFERENCES tags (tag_id) ON DELETE CASCADE,
    PRIMARY KEY (video_id, tag_id)
) WITHOUT ROWID;

CREATE TABLE watch_progress (
    video_id         TEXT PRIMARY KEY
                     REFERENCES videos (video_id) ON DELETE CASCADE,
    status           TEXT NOT NULL DEFAULT 'unwatched'
                     CHECK (status IN ('unwatched', 'watching', 'watched')),
    position_seconds REAL NOT NULL DEFAULT 0 CHECK (position_seconds >= 0),
    last_watched_at  TEXT
);
