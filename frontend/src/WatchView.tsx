import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, formatBytes, formatDuration, statusLabel } from "./api";
import type { Genre, VideoDetail } from "./api";

interface Props {
  videoId: string;
  ids: string[]; // 一覧を開いた時点の並び．「次へ」はこの順に進む
  genres: Genre[];
  scoreMin: number;
  scoreMax: number;
  onNavigate: (id: string) => void;
  onBack: () => void;
  onSaved: () => void;
  onGenresChanged: () => Promise<void>;
  setDirty: (dirty: boolean) => void;
  guarded: (action: () => void) => void; // 未保存の変更があれば確認してから実行する
}

interface Form {
  title: string;
  genreIds: number[]; // 昇順
  score: string; // 空文字は未採点
  memo: string;
}

const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 2];

// 再生位置を動かすキー（秒）．キーボード上の位置で判定するので，日本語入力中でも効く．
const SEEK_KEYS: Record<string, number> = {
  KeyA: -1, KeyS: -3, KeyD: -10, KeyF: -30,
  KeyZ: 1, KeyX: 3, KeyC: 10, KeyV: 30,
};

function isTyping(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return true;
  // スライダーやボタンでは文字を打たないので，ショートカットを有効にする
  return target instanceof HTMLInputElement && target.type !== "range";
}

function toForm(d: VideoDetail): Form {
  return {
    title: d.title,
    genreIds: [...d.genre_ids].sort((a, b) => a - b),
    score: d.score === null ? "" : String(d.score),
    memo: d.memo,
  };
}

export function WatchView(props: Props) {
  const { videoId, ids, genres, scoreMin, scoreMax, setDirty, guarded } = props;
  const [detail, setDetail] = useState<VideoDetail | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [finished, setFinished] = useState(false);
  const [playError, setPlayError] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [newGenre, setNewGenre] = useState<string | null>(null);
  const videoRef = useRef<HTMLVideoElement>(null);

  useEffect(() => {
    let current = true;
    setDetail(null);
    setForm(null);
    setLoadError(null);
    setSaveError(null);
    setNotice(null);
    setFinished(false);
    setPlayError(false);
    setNewGenre(null);
    api.video(videoId).then(
      (d) => {
        if (!current) return;
        setDetail(d);
        setForm(toForm(d));
      },
      (e: Error) => current && setLoadError(e.message),
    );
    return () => {
      current = false;
    };
  }, [videoId]);

  const dirty = useMemo(() => {
    if (!detail || !form) return false;
    const base = toForm(detail);
    return base.title !== form.title || base.genreIds.join(",") !== form.genreIds.join(",") ||
      base.score !== form.score.trim() || base.memo !== form.memo;
  }, [detail, form]);

  useEffect(() => {
    setDirty(dirty);
    return () => setDirty(false);
  }, [dirty, setDirty]);

  useEffect(() => {
    if (videoRef.current) videoRef.current.playbackRate = speed;
  }, [speed, detail]);

  const index = ids.indexOf(videoId);
  const previousId = index > 0 ? ids[index - 1] : null;
  const nextId = index >= 0 && index < ids.length - 1 ? ids[index + 1] : null;

  const update = <K extends keyof Form>(key: K, value: Form[K]) => {
    setForm((f) => (f ? { ...f, [key]: value } : f));
    setNotice(null);
  };

  const toggleGenre = (id: number) =>
    update("genreIds", form && form.genreIds.includes(id)
      ? form.genreIds.filter((g) => g !== id)
      : [...(form?.genreIds ?? []), id].sort((a, b) => a - b));

  const save = useCallback(async (): Promise<boolean> => {
    if (!form || saving) return false;
    const text = form.score.trim();
    let score: number | null = null;
    if (text !== "") {
      if (!/^\d+$/.test(text) || Number(text) < scoreMin || Number(text) > scoreMax) {
        setSaveError(`得点は ${scoreMin}〜${scoreMax} の整数で入力してください（空欄は未採点）．`);
        return false;
      }
      score = Number(text);
    }
    if (form.title.trim() === "") {
      setSaveError("タイトルを入力してください．");
      return false;
    }
    setSaving(true);
    setSaveError(null);
    try {
      const saved = await api.saveEvaluation(videoId, {
        title: form.title, genre_ids: form.genreIds, score, memo: form.memo,
      });
      setDetail(saved);
      setForm(toForm(saved));
      setNotice("保存しました．");
      props.onSaved();
      return true;
    } catch (e) {
      // 入力は画面に残す
      setSaveError(`保存できませんでした．${(e as Error).message}`);
      return false;
    } finally {
      setSaving(false);
    }
  }, [form, saving, scoreMin, scoreMax, videoId, props.onSaved]);

  const saveAndNext = useCallback(async () => {
    if (!(await save())) return;
    if (nextId) props.onNavigate(nextId);
    else setFinished(true);
  }, [save, nextId, props.onNavigate]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      if (e.key === "Enter") {
        e.preventDefault();
        void saveAndNext();
      } else if (e.key === "s") {
        e.preventDefault();
        void save();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [save, saveAndNext]);

  // 文字を入力していないときだけ，キーで再生位置を動かす
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || e.isComposing) return;
      const delta = SEEK_KEYS[e.code];
      if (delta === undefined || isTyping(e.target)) return;
      const video = videoRef.current;
      if (!video) return;
      e.preventDefault();
      const end = Number.isFinite(video.duration) ? video.duration : Infinity;
      video.currentTime = Math.max(0, Math.min(end, video.currentTime + delta));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const addGenre = async () => {
    const name = (newGenre ?? "").trim();
    if (!name) return;
    try {
      const created = await api.addGenre(name);
      await props.onGenresChanged();
      setForm((f) => (f ? { ...f, genreIds: [...new Set([...f.genreIds, created.genre_id])].sort((a, b) => a - b) } : f));
      setNotice(null);
      setNewGenre(null);
      setSaveError(null);
    } catch (e) {
      setSaveError((e as Error).message);
    }
  };

  if (loadError) {
    return (
      <div className="view watch-view">
        <div className="banner error">{loadError}</div>
        <button type="button" onClick={props.onBack}>一覧へ戻る</button>
      </div>
    );
  }
  if (!detail || !form) return <div className="view watch-view"><p className="muted">読み込み中…</p></div>;

  const present = detail.file_status === "present";
  const sliderValue = /^\d+$/.test(form.score.trim()) ? Math.min(scoreMax, Number(form.score)) : 50;

  return (
    <div className="view watch-view" data-testid="watch">
      <div className="watch-nav">
        <button type="button" onClick={() => guarded(props.onBack)} data-testid="back">← 一覧へ戻る</button>
        <span className="position">{index >= 0 ? `${index + 1} / ${ids.length}` : ""}</span>
        <button type="button" disabled={!previousId}
          onClick={() => previousId && guarded(() => props.onNavigate(previousId))}>前へ</button>
        <button type="button" disabled={!nextId} data-testid="skip"
          title="保存せずに次の動画へ（未採点のまま進めます）"
          onClick={() => nextId && guarded(() => props.onNavigate(nextId))}>次へ（スキップ）</button>
      </div>
      <div className="watch-body">
        <div className="player">
          {present && !playError ? (
            <video
              key={videoId}
              ref={videoRef}
              src={`/media/video/${videoId}?v=${detail.media_key}`}
              controls
              autoPlay
              playsInline
              data-testid="player"
              onLoadedMetadata={(e) => { e.currentTarget.playbackRate = speed; }}
              onError={() => setPlayError(true)}
            />
          ) : (
            <div className="player-message">
              {present
                ? "この動画はブラウザで再生できません（未対応の形式か，ファイルを読めません）．評価の入力は続けられます．"
                : `${statusLabel(detail.file_status)}：動画ファイルが見つかりません．保存済みの評価は保持されています．`}
            </div>
          )}
          <div className="player-meta">
            <label>再生速度
              <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>
                {SPEEDS.map((s) => <option key={s} value={s}>{s}倍</option>)}
              </select>
            </label>
            <span>{formatDuration(detail.duration_seconds)}</span>
            {detail.width && detail.height && <span>{detail.width}×{detail.height}</span>}
            <span>{formatBytes(detail.size_bytes)}</span>
            <span className="filename" title={detail.relative_path}>{detail.relative_path}</span>
          </div>
          <div className="player-keys" data-testid="player-keys">
            キー操作（入力欄の外で）：戻る A 1秒・S 3秒・D 10秒・F 30秒／進む Z 1秒・X 3秒・C 10秒・V 30秒
          </div>
        </div>
        <form className="rating" noValidate onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <label>タイトル（表示名．ファイル名は変わりません）
            <input type="text" value={form.title} data-testid="title"
              onChange={(e) => update("title", e.target.value)} />
          </label>
          <div className="field" role="group" aria-label="ジャンル">
            <span>ジャンル（複数選べます．押すたびに付け外し）</span>
            <div className="genre-picker" data-testid="genres">
              {genres.map((g) => {
                const on = form.genreIds.includes(g.genre_id);
                return (
                  <button type="button" key={g.genre_id} className={on ? "genre-toggle on" : "genre-toggle"}
                    aria-pressed={on} data-testid="genre-toggle"
                    onClick={() => toggleGenre(g.genre_id)}>
                    {g.name}
                  </button>
                );
              })}
              {genres.length === 0 && <span className="muted">（ジャンルはまだありません）</span>}
              <button type="button" className="ghost" onClick={() => setNewGenre(newGenre === null ? "" : null)}>
                {newGenre === null ? "＋ 追加" : "やめる"}
              </button>
            </div>
          </div>
          {newGenre !== null && (
            <div className="row">
              <input type="text" value={newGenre} placeholder="新しいジャンル名" autoFocus
                data-testid="new-genre"
                onChange={(e) => setNewGenre(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void addGenre(); } }} />
              <button type="button" onClick={() => void addGenre()} data-testid="add-genre">追加</button>
            </div>
          )}
          <label>得点（{scoreMin}〜{scoreMax}．空欄は未採点）
            <div className="row">
              <input type="number" className="score-input" min={scoreMin} max={scoreMax} step={1}
                inputMode="numeric" placeholder="未採点" value={form.score} data-testid="score"
                onChange={(e) => update("score", e.target.value)} />
              <input type="range" min={scoreMin} max={scoreMax} step={1} value={sliderValue}
                className={form.score.trim() === "" ? "unset" : ""}
                aria-label="得点スライダー"
                onChange={(e) => update("score", e.target.value)} />
              <button type="button" className="ghost" disabled={form.score === ""}
                onClick={() => update("score", "")}>未採点に戻す</button>
            </div>
          </label>
          <label className="grow">メモ
            <textarea value={form.memo} data-testid="memo"
              onChange={(e) => update("memo", e.target.value)} />
          </label>
          {saveError && <div className="banner error" data-testid="save-error">{saveError}</div>}
          {finished && (
            <div className="banner ok" data-testid="finished">
              この一覧の最後の動画まで保存しました．
            </div>
          )}
          <div className="actions">
            <span className="save-state" data-testid="save-state">
              {saving ? "保存中…" : dirty ? "未保存の変更があります" : notice ?? ""}
            </span>
            <button type="submit" disabled={saving} data-testid="save">保存</button>
            <button type="button" className="primary" disabled={saving} data-testid="save-next"
              title="⌘/Ctrl + Enter" onClick={() => void saveAndNext()}>
              保存して次へ
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
