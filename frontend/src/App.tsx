import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { AppState, Tag, Label } from "./api";
import { ListView } from "./ListView";
import { ManageView } from "./ManageView";
import { WatchView } from "./WatchView";

export interface Question {
  title: string;
  message: string;
  confirm: string;
  onConfirm: () => void | Promise<void>;
}
export type Ask = (question: Question) => void;

type View = { name: "list" } | { name: "manage" } | { name: "watch"; id: string; ids: string[] };

export function App() {
  const [state, setState] = useState<AppState | null>(null);
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const [genres, setGenres] = useState<Label[]>([]);
  const [tags, setTags] = useState<Tag[]>([]);
  const [names, setNames] = useState<Label[]>([]);
  const [view, setView] = useState<View>({ name: "list" });
  const [dataVersion, setDataVersion] = useState(0);
  const [question, setQuestion] = useState<Question | null>(null);
  const dirty = useRef(false);

  const refreshState = useCallback(async (given?: AppState) => {
    try {
      setState(given ?? (await api.state()));
      setConnectionError(null);
    } catch (e) {
      setConnectionError((e as Error).message);
    }
  }, []);

  const scanning = state?.scan.running ?? false;
  const generating = state?.media?.state === "running";
  useEffect(() => {
    void refreshState();
    const timer = window.setInterval(() => void refreshState(), scanning ? 700 : generating ? 2500 : 5000);
    return () => window.clearInterval(timer);
  }, [refreshState, scanning, generating]);

  const ready = state?.ready ?? false;
  const refreshTags = useCallback(async () => {
    try {
      const [j, g, n] = await Promise.all([api.genres.list(), api.tags.list(), api.names.list()]);
      setGenres(j);
      setTags(g);
      setNames(n);
    } catch {
      /* 状態表示側でエラーを出す */
    }
  }, []);
  useEffect(() => {
    if (ready) void refreshTags();
    else { setGenres([]); setTags([]); setNames([]); }
  }, [ready, state?.db_path, refreshTags]);

  // 未保存の変更があるときは，画面内の確認を挟む
  // 採点画面が開いている間は，未保存の分を保存する関数が入る
  const flush = useRef<(() => Promise<boolean>) | null>(null);
  const registerFlush = useCallback((f: (() => Promise<boolean>) | null) => {
    flush.current = f;
  }, []);

  // 移動の前に未保存の変更を自動で保存する．保存できなかったときだけ，画面内の確認を挟む
  const guarded = useCallback((action: () => void) => {
    const confirm = () => setQuestion({
      title: "保存できていない変更があります",
      message: "このまま移動すると，保存できなかった入力は失われます．",
      confirm: "破棄して移動",
      onConfirm: action,
    });
    if (flush.current) {
      void flush.current().then((ok) => (ok ? action() : confirm()), confirm);
      return;
    }
    if (!dirty.current) return action();
    confirm();
  }, []);
  const setDirty = useCallback((value: boolean) => {
    dirty.current = value;
  }, []);

  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (dirty.current) e.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, []);

  const openVideo = useCallback((id: string, ids: string[]) => setView({ name: "watch", id, ids }), []);
  const bump = useCallback(() => setDataVersion((v) => v + 1), []);

  if (!state) {
    return <div className="boot">{connectionError ?? "起動しています…"}</div>;
  }

  const media = state.media;
  const refreshKey = [
    dataVersion, state.db_path, state.scan.finished_at,
    media ? media.posters_ready + media.previews_ready : 0,
  ].join("|");
  const current: View = ready ? view : { name: "manage" };

  // 画面上部の帯の中身．採点画面では帯を出さず，右の欄の上に置いて，プレーヤーを上端まで広げる
  const watching = current.name === "watch";
  const brand = (
    <>
        <h1>VideoRank</h1>
        <nav>
          <button type="button" className={current.name !== "manage" ? "tab on" : "tab"} disabled={!ready}
            data-testid="nav-list" onClick={() => guarded(() => setView({ name: "list" }))}>動画一覧</button>
          <button type="button" className={current.name === "manage" ? "tab on" : "tab"}
            data-testid="nav-manage" onClick={() => guarded(() => setView({ name: "manage" }))}>管理・設定</button>
        </nav>
    </>
  );
  const status = (
        <div className="status">
          {connectionError && <span className="chip error">{connectionError}</span>}
          {ready && !state.folder_available && <span className="chip error">動画フォルダを参照できません</span>}
          {scanning && <span className="chip">走査中 {state.scan.done} / {state.scan.total}</span>}
          {media && generating && (
            <span className="chip" title="サムネイルとプレビューを裏で作っています">
              生成中 {Math.min(media.posters_ready, media.previews_ready)} / {media.videos}
            </span>
          )}
          {media?.state === "low_space" && <span className="chip error">空き容量不足で生成を停止中</span>}
          {state.counts && <span className="chip quiet">未採点 {state.counts.unrated} / {state.counts.present}</span>}
        </div>
  );

  return (
    <div className="app">
      {!watching && <header>{brand}{status}</header>}
      <main>
        {ready && (
          <ListView active={current.name === "list"} genres={genres} tags={tags} names={names} refreshKey={refreshKey} onOpen={openVideo} />
        )}
        {current.name === "watch" && (
          <WatchView
            videoId={current.id}
            ids={current.ids}
            genres={genres}
            tags={tags}
            names={names}
            scoreMin={state.score_min}
            scoreMax={state.score_max}
            onNavigate={(id) => setView({ name: "watch", id, ids: current.ids })}
            onBack={() => setView({ name: "list" })}
            onSaved={() => { bump(); void refreshState(); void refreshTags(); }}
            onDeleted={(nextId) => {
              // 消した動画を並びから外して，次の動画へ進む（なければ一覧へ戻る）
              bump(); void refreshState(); void refreshTags();
              const rest = current.ids.filter((x) => x !== current.id);
              setView(nextId ? { name: "watch", id: nextId, ids: rest } : { name: "list" });
            }}
            ask={setQuestion}
            onTagsChanged={refreshTags}
            setDirty={setDirty}
            guarded={guarded}
            registerFlush={registerFlush}
            top={<>{brand}{status}</>}
          />
        )}
        {current.name === "manage" && (
          <ManageView
            key={`${state.video_dir}|${state.db_path}`}
            state={state}
            genres={genres}
            tags={tags}
            names={names}
            refreshKey={refreshKey}
            ask={setQuestion}
            onStateChanged={(s) => { void refreshState(s); bump(); }}
            onTagsChanged={refreshTags}
            onDataChanged={bump}
          />
        )}
      </main>
      {question && (
        <div className="overlay" role="dialog" aria-modal="true" data-testid="dialog">
          <div className="dialog">
            <h2>{question.title}</h2>
            <p>{question.message}</p>
            <div className="actions">
              <button type="button" autoFocus data-testid="dialog-cancel" onClick={() => setQuestion(null)}>やめる</button>
              <button type="button" className="danger" data-testid="dialog-confirm"
                onClick={() => { const q = question; setQuestion(null); void q.onConfirm(); }}>
                {question.confirm}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
