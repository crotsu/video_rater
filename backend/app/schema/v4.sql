-- VideoRank 管理DB スキーマ版 4
-- 仕様の説明は docs/database.md を参照．

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

-- ジャンル．動画1本に1つだけ付けられる（evaluations.genre_id）．
-- position は表示順（小さい順）．利用者が並べ替える．同じ値なら genre_id の順．
CREATE TABLE genres (
    genre_id INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    position INTEGER NOT NULL DEFAULT 0
);

-- タグ．動画1本に複数付けられる（video_tags）．版3までは「ジャンル」と呼んでいた．
CREATE TABLE tags (
    tag_id   INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    position INTEGER NOT NULL DEFAULT 0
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
    score      INTEGER CHECK (
                   score IS NULL
                   OR (typeof(score) = 'integer' AND score BETWEEN 0 AND 100)
               ),
    memo       TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    -- ジャンル（1つだけ）．未設定は NULL．使用中のジャンルは削除できない．
    genre_id   INTEGER REFERENCES genres (genre_id) ON DELETE RESTRICT
);
CREATE INDEX idx_evaluations_genre ON evaluations (genre_id);

-- 動画に付けたタグ．1本に複数付けられる．使用中のタグは削除できない．
CREATE TABLE video_tags (
    video_id TEXT NOT NULL REFERENCES videos (video_id) ON DELETE CASCADE,
    tag_id   INTEGER NOT NULL REFERENCES tags (tag_id) ON DELETE RESTRICT,
    PRIMARY KEY (video_id, tag_id)
) WITHOUT ROWID;
CREATE INDEX idx_video_tags_tag ON video_tags (tag_id);

-- 名前（出演者など，利用者が自由に登録する名前）．タグと同じ構造で，1本に複数付けられる．
CREATE TABLE names (
    name_id  INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE video_names (
    video_id TEXT NOT NULL REFERENCES videos (video_id) ON DELETE CASCADE,
    name_id  INTEGER NOT NULL REFERENCES names (name_id) ON DELETE RESTRICT,
    PRIMARY KEY (video_id, name_id)
) WITHOUT ROWID;
CREATE INDEX idx_video_names_name ON video_names (name_id);

-- 以下は拡張段階で使う．版4のアプリは作成だけ行う．
CREATE TABLE watch_progress (
    video_id         TEXT PRIMARY KEY
                     REFERENCES videos (video_id) ON DELETE CASCADE,
    status           TEXT NOT NULL DEFAULT 'unwatched'
                     CHECK (status IN ('unwatched', 'watching', 'watched')),
    position_seconds REAL NOT NULL DEFAULT 0 CHECK (position_seconds >= 0),
    last_watched_at  TEXT
);
