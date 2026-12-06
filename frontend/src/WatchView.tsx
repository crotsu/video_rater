import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, formatBytes, formatDuration, statusLabel } from "./api";
import type { Tag, Label, VideoDetail } from "./api";
import { LabelPicker } from "./Labels";

interface Props {
  videoId: string;
  ids: string[]; // 一覧を開いた時点の並び．「次へ」はこの順に進む
  genres: Label[];
  tags: Tag[];
  names: Label[];
  scoreMin: number;
  scoreMax: number;
  onNavigate: (id: string) => void;
  onBack: () => void;
  onSaved: () => void;
  onTagsChanged: () => Promise<void>;
  setDirty: (dirty: boolean) => void;
  guarded: (action: () => void) => void; // 未保存の変更があれば確認してから実行する
}

interface Form {
  fileStem: string; // ファイル名のうち，拡張子を除いた部分
  genreId: number | null; // ジャンルは1つだけ
  tagIds: number[]; // 昇順
  nameIds: number[]; // 昇順
  score: string; // 空文字は未採点
  memo: string;
}

// 未採点の動画を開いたときに，得点の欄へ初めから入れておく点
const DEFAULT_SCORE = 80;

const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 2];

// 再生位置を動かすキー（秒）．キーボード上の位置で判定するので，日本語入力中でも効く．
const SEEK_KEYS: Record<string, number> = {
  KeyA: -1, KeyS: -3, KeyD: -10, KeyF: -30, KeyG: -300,
  KeyZ: 1, KeyX: 3, KeyC: 10, KeyV: 30, KeyB: 300,
  // 矢印キー．プレーヤーにフォーカスがなくても（一覧から開いた直後でも）効く
  ArrowLeft: -30, ArrowRight: 30,
};

function isTyping(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return true;
  // スライダーやボタンでは文字を打たないので，ショートカットを有効にする
  return target instanceof HTMLInputElement && target.type !== "range";
}

// ファイル名を，変えられる部分と拡張子（「.mp4」など）に分ける
function splitName(name: string): [string, string] {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? [name.slice(0, dot), name.slice(dot)] : [name, ""];
}

function toForm(d: VideoDetail): Form {
  return {
    fileStem: splitName(d.relative_path)[0],
    genreId: d.genre_id,
    tagIds: [...d.tag_ids].sort((a, b) => a - b),
    nameIds: [...d.name_ids].sort((a, b) => a - b),
    score: d.score === null ? "" : String(d.score),
    memo: d.memo,
  };
}

export function WatchView(props: Props) {
  const { videoId, ids, genres, tags, names, scoreMin, scoreMax, setDirty, guarded } = props;
  const [detail, setDetail] = useState<VideoDetail | null>(null);
  const [form, setForm] = useState<Form | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [finished, setFinished] = useState(false);
  const [playError, setPlayError] = useState(false);
  const [speed, setSpeed] = useState(1);
  const videoRef = useRef<HTMLVideoElement>(null);
  const titleBox = useRef<HTMLTextAreaElement>(null);
  // 未採点の動画を開いて，既定の点を入れてある間は true．保存するまでDBは未採点のまま
  const [prefilled, setPrefilled] = useState(false);
  const defaultScore = String(Math.max(scoreMin, Math.min(scoreMax, DEFAULT_SCORE)));
  const title = form?.fileStem;
  // ファイル名の欄の高さを内容に合わせ，長い名前も全部見えるようにする
  useLayoutEffect(() => {
    const fit = () => {
      const box = titleBox.current;
      if (!box) return;
      box.style.height = "auto";
      box.style.height = `${box.scrollHeight + 2}px`;
    };
    fit();
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  }, [title]);

  useEffect(() => {
    let current = true;
    setDetail(null);
    setForm(null);
    setLoadError(null);
    setSaveError(null);
    setNotice(null);
    setFinished(false);
    setPlayError(false);
    api.video(videoId).then(
      (d) => {
        if (!current) return;
        setDetail(d);
        setPrefilled(d.score === null);
        setForm(d.score === null ? { ...toForm(d), score: defaultScore } : toForm(d));
      },
      (e: Error) => current && setLoadError(e.message),
    );
    return () => {
      current = false;
    };
  }, [videoId]);

  const dirty = useMemo(() => {
    if (!detail || !form) return false;
    // 初めから入れた既定の点は，利用者の変更として数えない（そのまま離れても確認を出さない）
    const base = prefilled ? { ...toForm(detail), score: defaultScore } : toForm(detail);
    return base.fileStem !== form.fileStem || base.genreId !== form.genreId || base.tagIds.join(",") !== form.tagIds.join(",") ||
      base.nameIds.join(",") !== form.nameIds.join(",") ||
      base.score !== form.score.trim() || base.memo !== form.memo;
  }, [detail, form, prefilled, defaultScore]);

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

  const save = useCallback(async (): Promise<boolean> => {
    if (!form || saving) return false;
    const text = form.score.trim();
    let score: number | null = null;
    if (text !== "") {
      // 以前に付けた範囲外の得点は，変えていなければそのまま保存できる
      const unchanged = detail !== null && detail.score !== null && String(detail.score) === text;
      if (!unchanged && (!/^\d+$/.test(text) || Number(text) < scoreMin || Number(text) > scoreMax)) {
        setSaveError(`得点は ${scoreMin}〜${scoreMax} の整数で入力してください（空欄は未採点）．`);
        return false;
      }
      score = Number(text);
    }
    if (form.fileStem.trim() === "") {
      setSaveError("ファイル名を入力してください．");
      return false;
    }
    setSaving(true);
    setSaveError(null);
    try {
      if (detail && form.fileStem !== splitName(detail.relative_path)[0]) {
        // 先に動画ファイルの名前を変える．失敗したら評価も保存せず，入力を残す
        setDetail(await api.renameFile(videoId, form.fileStem));
      }
      const saved = await api.saveEvaluation(videoId, {
        genre_id: form.genreId, tag_ids: form.tagIds, name_ids: form.nameIds, score, memo: form.memo,
      });
      setDetail(saved);
      setPrefilled(false);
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
  }, [form, detail, saving, scoreMin, scoreMax, videoId, props.onSaved]);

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
      // 得点のスライダーにいるときの矢印キーは，得点の増減に使う
      if (e.code.startsWith("Arrow") && e.target instanceof HTMLInputElement) return;
      const video = videoRef.current;
      if (!video) return;
      e.preventDefault();
      e.stopPropagation();
      const end = Number.isFinite(video.duration) ? video.duration : Infinity;
      video.currentTime = Math.max(0, Math.min(end, video.currentTime + delta));
    };
    // プレーヤー自身の矢印キー操作（数秒の移動）より先に受け取る
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);

  const addLabel = (kind: "tags" | "names", field: "tagIds" | "nameIds") => async (name: string) => {
    try {
      const created = await api[kind].add(name);
      await props.onTagsChanged();
      setForm((f) => (f ? { ...f, [field]: [...new Set([...f[field], created.id])].sort((x, y) => x - y) } : f));
      setNotice(null);
      setSaveError(null);
    } catch (e) {
      setSaveError((e as Error).message);
      throw e;
    }
  };

  // ジャンルを追加して，この動画のジャンルにする
  const addGenre = async (name: string) => {
    try {
      const created = await api.genres.add(name);
      await props.onTagsChanged();
      setForm((f) => (f ? { ...f, genreId: created.id } : f));
      setNotice(null);
      setSaveError(null);
    } catch (e) {
      setSaveError((e as Error).message);
      throw e;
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
  const sliderValue = /^\d+$/.test(form.score.trim())
    ? Math.max(scoreMin, Math.min(scoreMax, Number(form.score)))
    : Math.round((scoreMin + scoreMax) / 2);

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
          </div>
          <div className="file-name">
            <textarea className="file-name-input" rows={1} value={form.fileStem} data-testid="file-name"
              ref={titleBox} disabled={!present} aria-label="ファイル名"
              title={present ? "ファイル名．書き換えて保存すると，動画ファイルの名前が変わります" : "ファイルが見つからないので変えられません"}
              onChange={(e) => update("fileStem", e.target.value.replace(/[\r\n]+/g, " "))}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); void save(); }
              }} />
            <span className="ext">{splitName(detail.relative_path)[1]}</span>
          </div>
          <div className="player-keys" data-testid="player-keys">
            キー操作（入力欄の外で）：戻る A 1秒・S 3秒・D 10秒・F 30秒・G 5分／進む Z 1秒・X 3秒・C 10秒・V 30秒・B 5分／← → で30秒
          </div>
        </div>
        <form className="rating" noValidate onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <LabelPicker title="名前" testid="name" labels={names} selected={form.nameIds}
            onChange={(ids) => update("nameIds", ids)} onAdd={addLabel("names", "nameIds")} />
          <LabelPicker title="ジャンル" testid="genre" labels={genres} single
            selected={form.genreId === null ? [] : [form.genreId]}
            onChange={(ids) => update("genreId", ids[0] ?? null)} onAdd={addGenre} />
          <LabelPicker title="タグ" testid="tag" labels={tags} selected={form.tagIds}
            onChange={(ids) => update("tagIds", ids)} onAdd={addLabel("tags", "tagIds")} />
          <label title={`${scoreMin}〜${scoreMax}．空欄は未採点`}><span data-testid="score-heading">得点</span>
            <div className="row">
              <input type="number" className="score-input" min={scoreMin} max={scoreMax} step={1}
                inputMode="numeric" placeholder="未採点" value={form.score} data-testid="score"
                onChange={(e) => update("score", e.target.value)} />
              <input type="range" min={scoreMin} max={scoreMax} step={1} value={sliderValue}
                className={form.score.trim() === "" ? "unset" : ""}
                aria-label="得点スライダー"
                onChange={(e) => update("score", e.target.value)} />
            </div>
          </label>
          <button type="button" className="ghost unrate" disabled={form.score === ""}
            data-testid="unrate" onClick={() => update("score", "")}>未採点に戻す</button>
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
