import { useEffect, useState } from "react";
import { api, formatBytes, formatDuration, statusLabel } from "./api";
import type { AppState, Candidate, Filters, Genre, VideoItem } from "./api";
import type { Ask } from "./App";

interface Props {
  state: AppState;
  genres: Genre[];
  refreshKey: string;
  ask: Ask;
  onStateChanged: (state?: AppState) => void;
  onGenresChanged: () => Promise<void>;
  onDataChanged: () => void;
}

const LOST: Filters = { q: "", rated: "all", status: "missing", genre: "", sort: "title", order: "asc" };

function SettingsForm({ state, onStateChanged }: Pick<Props, "state" | "onStateChanged">) {
  const [videoDir, setVideoDir] = useState(state.video_dir ?? "");
  const [dbPath, setDbPath] = useState(state.db_path ?? "");
  const [create, setCreate] = useState(!state.configured);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const pick = async (kind: "folder" | "db_open" | "db_new") => {
    setError(null);
    try {
      const { path } = await api.pick(kind);
      if (!path) return;
      if (kind === "folder") setVideoDir(path);
      else {
        setDbPath(path);
        setCreate(kind === "db_new");
      }
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const apply = async () => {
    setBusy(true);
    setError(null);
    try {
      onStateChanged(await api.applySettings(videoDir, dbPath, create));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const changed = videoDir !== (state.video_dir ?? "") || dbPath !== (state.db_path ?? "");
  return (
    <section className="panel">
      <h2>動画フォルダとDB</h2>
      {!state.configured && (
        <p>はじめに，動画を入れているフォルダ（1つ）と，評価を保存するDBファイルの場所を指定します．
          どちらもこのPCの中の場所を，「/」から始まるパスで指定してください．</p>
      )}
      {state.db_error && <div className="banner error">{state.db_error}</div>}
      <label>動画フォルダ
        <div className="row">
          <input type="text" value={videoDir} spellCheck={false} data-testid="video-dir"
            placeholder="/Users/…/videos" onChange={(e) => setVideoDir(e.target.value)} />
          {state.can_pick && <button type="button" onClick={() => void pick("folder")}>選択…</button>}
        </div>
      </label>
      <label>管理DB（評価の保存先）
        <div className="row">
          <input type="text" value={dbPath} spellCheck={false} data-testid="db-path"
            placeholder="/Users/…/ratings.sqlite3" onChange={(e) => setDbPath(e.target.value)} />
          {state.can_pick && (
            <>
              <button type="button" onClick={() => void pick("db_open")}>既存を選択…</button>
              <button type="button" onClick={() => void pick("db_new")}>新規の場所…</button>
            </>
          )}
        </div>
      </label>
      <label className="check">
        <input type="checkbox" checked={create} data-testid="create-db"
          onChange={(e) => setCreate(e.target.checked)} />
        この場所にDBがなければ新しく作る（初めて使うときだけ）
      </label>
      {error && <div className="banner error" data-testid="settings-error">{error}</div>}
      <div className="actions left">
        <button type="button" className="primary" data-testid="apply-settings"
          disabled={busy || !videoDir.trim() || !dbPath.trim() || (state.ready && !changed)}
          onClick={() => void apply()}>
          {busy ? "確認中…" : state.configured ? "この場所に変更する" : "この場所で始める"}
        </button>
      </div>
      <p className="muted small">
        動画は読むだけで，移動・改名・削除はしません．サムネイルとプレビューは動画フォルダの外に作り，いつでも作り直せます．
      </p>
    </section>
  );
}

function Relink({ video, ask, onDone }: { video: VideoItem; ask: Ask; onDone: () => void }) {
  const [candidates, setCandidates] = useState<Candidate[] | null>(null);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.relinkCandidates(video.video_id).then(setCandidates, (e: Error) => setError(e.message));
  }, [video.video_id]);

  const choose = (c: Candidate) =>
    ask({
      title: "同じ動画として対応付けますか？",
      message: `「${video.title}」の評価を，ファイル「${c.relative_path}」に結び付けます．` +
        (c.same_content ? "" : "内容が一致するかは確認できていません．"),
      confirm: "対応付ける",
      onConfirm: async () => {
        try {
          await api.relink(video.video_id, c.video_id);
          onDone();
        } catch (e) {
          setError((e as Error).message);
        }
      },
    });

  const shown = (candidates ?? []).filter(
    (c) => !filter || c.title.includes(filter) || c.relative_path.includes(filter)).slice(0, 50);
  return (
    <div className="relink">
      {error && <div className="banner error">{error}</div>}
      {candidates === null ? <p className="muted">候補を探しています…</p> : candidates.length === 0 ? (
        <p className="muted">候補がありません（評価のない，ファイルのある動画が候補になります）．
          ファイルを動画フォルダに戻してから再走査してください．</p>
      ) : (
        <>
          <input type="search" placeholder="候補を絞り込む" value={filter}
            onChange={(e) => setFilter(e.target.value)} />
          <ul>
            {shown.map((c) => (
              <li key={c.video_id}>
                <span className="name">{c.relative_path}</span>
                <span className="muted">{formatDuration(c.duration_seconds)}・{formatBytes(c.size_bytes)}</span>
                {c.same_content && <span className="tag ok">内容が一致</span>}
                <button type="button" data-testid="relink-choose" onClick={() => choose(c)}>この動画と同じ</button>
              </li>
            ))}
          </ul>
          {candidates.length > shown.length && <p className="muted small">ほか {candidates.length - shown.length} 件．絞り込んでください．</p>}
        </>
      )}
    </div>
  );
}

export function ManageView(props: Props) {
  const { state, genres, ask } = props;
  const [lost, setLost] = useState<VideoItem[]>([]);
  const [openId, setOpenId] = useState<string | null>(null);
  const [message, setMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [genreName, setGenreName] = useState("");
  const [editing, setEditing] = useState<{ id: number; name: string } | null>(null);

  const missingCount = state.counts?.missing ?? 0;
  useEffect(() => {
    if (!state.ready) {
      setLost([]);
      return;
    }
    api.videos(LOST).then(setLost, () => undefined);
  }, [state.ready, missingCount, props.refreshKey]);

  const run = async (action: () => Promise<string | void>) => {
    setMessage(null);
    try {
      const text = await action();
      if (text) setMessage({ kind: "ok", text });
    } catch (e) {
      setMessage({ kind: "error", text: (e as Error).message });
    }
  };

  const regenerate = (kind: "preview" | "all") =>
    ask({
      title: kind === "preview" ? "プレビューを作り直しますか？" : "サムネイルとプレビューを作り直しますか？",
      message: (kind === "preview"
        ? "すべての動画のホバー用プレビューを消して，作り直します．"
        : "すべての動画のサムネイルとホバー用プレビューを消して，作り直します．") +
        "動画の本数によっては長い時間がかかります．その間も一覧と採点は使えます．動画と評価は変わりません．",
      confirm: "作り直す",
      onConfirm: () => run(async () => {
        await api.regenerate(kind);
        props.onStateChanged();
        return "作り直しを始めました．進み具合は上の件数に表示されます．";
      }),
    });

  const scan = state.scan;
  const media = state.media;
  return (
    <div className="view manage-view" data-testid="manage">
      <SettingsForm state={state} onStateChanged={props.onStateChanged} />

      {state.ready && (
        <>
          <section className="panel">
            <h2>走査と状態</h2>
            {!state.folder_available && (
              <div className="banner error">
                動画フォルダを参照できません．外付けディスクなどの接続を確認するか，上で場所を指定し直してください．評価は保持されています．
              </div>
            )}
            <dl className="stats">
              <div><dt>登録</dt><dd data-testid="count-total">{state.counts?.total ?? 0}</dd></div>
              <div><dt>ファイルあり</dt><dd>{state.counts?.present ?? 0}</dd></div>
              <div><dt>未採点</dt><dd>{state.counts?.unrated ?? 0}</dd></div>
              <div><dt>所在不明・要確認</dt><dd>{missingCount}</dd></div>
            </dl>
            <div className="actions left">
              <button type="button" disabled={scan.running || !state.folder_available} data-testid="rescan"
                onClick={() => void run(async () => { await api.scan(); props.onStateChanged(); })}>
                {scan.running ? `走査中… ${scan.done} / ${scan.total}` : "再走査する"}
              </button>
              <button type="button" data-testid="backup"
                onClick={() => void run(async () => `バックアップを作りました：${(await api.backup()).path}`)}>
                DBのバックアップを作る
              </button>
            </div>
            {scan.error && <div className="banner error">{scan.error}</div>}
            {scan.result && !scan.running && (
              <p className="muted" data-testid="scan-result">
                前回の走査：動画 {scan.result.files} 本（新規 {scan.result.added}，変更なし {scan.result.unchanged}，
                更新 {scan.result.updated}，復帰 {scan.result.restored}，所在不明 {scan.result.missing}，
                同名で別内容 {scan.result.replaced}，評価のない登録の削除 {scan.result.removed}）
              </p>
            )}
            {media && (
              <p className="muted">
                サムネイル {media.posters_ready} / {media.videos}，プレビュー {media.previews_ready} / {media.videos}
                {media.posters_failed + media.previews_failed > 0 &&
                  `（生成できなかったもの：サムネイル ${media.posters_failed}，プレビュー ${media.previews_failed}）`}
                {media.state === "running" && "　生成中…（一覧と採点はそのまま使えます）"}
                {media.state === "low_space" && "　空き容量が少ないため生成を止めています．"}
              </p>
            )}
            {media && (
              <div className="actions left">
                <button type="button" data-testid="regenerate-preview"
                  onClick={() => regenerate("preview")}>プレビューを作り直す</button>
                <button type="button" data-testid="regenerate-all"
                  onClick={() => regenerate("all")}>サムネイルとプレビューを作り直す</button>
              </div>
            )}
            {message && <div className={`banner ${message.kind}`} data-testid="manage-message">{message.text}</div>}
            <p className="muted small">
              バックアップは，DBと同じフォルダの backups に，単独で開ける1ファイルとして作ります．
              別のシステムへ引き継ぐときは，動画フォルダとこのファイルの2点を渡します．
            </p>
          </section>

          <section className="panel">
            <h2>所在不明・要確認の動画（{lost.length}）</h2>
            {lost.length === 0 ? <p className="muted">ありません．</p> : (
              <ul className="lost-list">
                {lost.map((v) => (
                  <li key={v.video_id} data-testid="lost-item">
                    <div className="lost-head">
                      <span className="name">{v.title}</span>
                      <span className="muted">{v.relative_path}</span>
                      <span className="tag warn">{statusLabel(v.file_status)}</span>
                      <span className="muted">{v.score === null ? "未採点" : `${v.score}点`}{v.has_memo ? "・メモあり" : ""}</span>
                      <button type="button" data-testid="relink-open"
                        onClick={() => setOpenId(openId === v.video_id ? null : v.video_id)}>
                        {openId === v.video_id ? "閉じる" : "再対応付け…"}
                      </button>
                    </div>
                    {openId === v.video_id && (
                      <Relink video={v} ask={ask}
                        onDone={() => { setOpenId(null); props.onDataChanged(); props.onStateChanged(); }} />
                    )}
                  </li>
                ))}
              </ul>
            )}
            <p className="muted small">
              評価のある動画のファイルが見つからなくなると，評価を保持したままここに残ります．
              名前を変えたファイルは新しい動画として未採点で登録されるので，同じ動画だと確認できたら再対応付けしてください．
              自動では評価を移しません．評価が空の登録は，ファイルがなくなった時点で一覧から外します．
            </p>
          </section>

          <section className="panel">
            <h2>ジャンル</h2>
            <ul className="genre-list">
              {genres.map((g) => (
                <li key={g.genre_id}>
                  {editing?.id === g.genre_id ? (
                    <>
                      <input type="text" value={editing.name} autoFocus
                        onChange={(e) => setEditing({ id: g.genre_id, name: e.target.value })} />
                      <button type="button" onClick={() => void run(async () => {
                        await api.renameGenre(g.genre_id, editing.name);
                        setEditing(null);
                        await props.onGenresChanged();
                      })}>保存</button>
                      <button type="button" className="ghost" onClick={() => setEditing(null)}>やめる</button>
                    </>
                  ) : (
                    <>
                      <span className="name">{g.name}</span>
                      <span className="muted">{g.video_count} 本</span>
                      <button type="button" className="ghost"
                        onClick={() => setEditing({ id: g.genre_id, name: g.name })}>名前を変える</button>
                      <button type="button" className="ghost" disabled={g.video_count > 0}
                        title={g.video_count > 0 ? "使っている動画があるので削除できません" : ""}
                        onClick={() => void run(async () => {
                          await api.deleteGenre(g.genre_id);
                          await props.onGenresChanged();
                        })}>削除</button>
                    </>
                  )}
                </li>
              ))}
            </ul>
            <div className="row">
              <input type="text" value={genreName} placeholder="新しいジャンル名"
                onChange={(e) => setGenreName(e.target.value)} />
              <button type="button" disabled={!genreName.trim()} onClick={() => void run(async () => {
                await api.addGenre(genreName);
                setGenreName("");
                await props.onGenresChanged();
              })}>追加</button>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
