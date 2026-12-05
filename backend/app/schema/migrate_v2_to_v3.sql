-- スキーマ版 2 → 3 の移行．ジャンルの表示順を利用者が決められるようにし，「名前」を追加する．
-- アプリは，移行前のDBをバックアップしてから，これを1つのトランザクションで実行する．

ALTER TABLE genres ADD COLUMN position INTEGER NOT NULL DEFAULT 0;

-- 初期の順は，これまでの表示順（名前順）にする．1から始まる連番
UPDATE genres SET position = (
    SELECT COUNT(*) FROM genres o
    WHERE o.name COLLATE NOCASE < genres.name COLLATE NOCASE
       OR (o.name COLLATE NOCASE = genres.name COLLATE NOCASE AND o.genre_id <= genres.genre_id)
);

-- 名前（出演者など，利用者が自由に登録する名前）．ジャンルと同じ構造で，1本に複数付けられる．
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

UPDATE meta SET value = '3' WHERE key = 'schema_version';
