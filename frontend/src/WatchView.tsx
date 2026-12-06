import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, formatBytes, formatDuration, statusLabel } from "./api";
import type { ReactNode } from "react";
import type { Tag, Label, VideoDetail } from "./api";
import type { Ask } from "./App";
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
  onDeleted: (nextId: string | null) => void; // 動画を削除したあと．nextId は次に開く動画（なければ一覧へ）
  ask: Ask; // 確認の問い合わせ
  onTagsChanged: () => Promise<void>;
  setDirty: (dirty: boolean) => void;
  guarded: (action: () => void) => void; // 未保存の変更を保存してから実行する（保存できなければ確認する）
  top: ReactNode; // アプリ名・画面の切り替え・状態の表示．右の欄の上に置く
  registerFlush: (flush: (() => Promise<boolean>) | null) => void; // 未保存の分を保存する関数を，アプリへ渡す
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

// 自動保存までの待ち時間（ミリ秒）．ボタンやスライダーはすぐ，文字の入力は打ち終わるのを待つ
const AUTOSAVE_QUICK = 300;
const AUTOSAVE_TYPING = 900;

// 右の欄を隠しているか．動画や画面を移っても，ブラウザを閉じても覚えておく（この端末の中だけ）
const SIDE_KEY = "videorank.sideHidden";
function loadSideHidden(): boolean {
  try {
    return window.localStorage.getItem(SIDE_KEY) === "1";
  } catch {
    return false;
  }
}

const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 2];

// 再生位置を動かすキー（秒）．キーボード上の位置で判定するので，日本語入力中でも効く．
const SEEK_KEYS: Record<string, number> = {
  KeyA: -1, KeyS: -3, KeyD: -10, KeyF: -30, KeyG: -300,
  KeyZ: 1, KeyX: 3, KeyC: 10, KeyV: 30, KeyB: 300,
  // 矢印キー．プレーヤーにフォーカスがなくても（一覧から開いた直後でも）効く
  ArrowLeft: -30, ArrowRight: 30,
};

// 文字を打つ欄（メモ，ファイル名，追加欄）にいるか．ここでは英字のキーは文字として入る．
// 得点の数字の欄，スライダー，再生速度の選択，ボタンでは英字を打たないので，ショートカットを有効にする
function isTyping(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable || target instanceof HTMLTextAreaElement) return true;
  return target instanceof HTMLInputElement && target.type !== "range" && target.type !== "number";
}

// 矢印キーを自分で使う欄（数字の増減，スライダー，選択肢の切り替え）にいるか
function usesArrows(target: EventTarget | null): boolean {
  return target instanceof HTMLInputElement || target instanceof HTMLSelectElement;
}

// ファイル名を，変えられる部分と拡張子（「.mp4」など）に分ける
function splitName(name: string): [string, string] {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? [name.slice(0, dot), name.slice(dot)] : [name, ""];
}

// ファイル名を除いた，評価の内容が同じか
function sameEvaluation(a: Form, b: Form): boolean {
  return a.genreId === b.genreId && a.tagIds.join(",") === b.tagIds.join(",") &&
    a.nameIds.join(",") === b.nameIds.join(",") && a.score.trim() === b.score.trim() && a.memo === b.memo;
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
  // 保存済みの内容．form と違う間は「未保存」で，少し待ってから自動で保存する．
  // 未採点の動画に入れた既定の点は，初めはここにも入れておく（触るまでは保存しない）
  const [base, setBase] = useState<Form | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [playError, setPlayError] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [sideHidden, setSideHidden] = useState(loadSideHidden);
  const sideRef = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const titleBox = useRef<HTMLTextAreaElement>(null);
  const formRef = useRef(form);
  const baseRef = useRef(base);
  const detailRef = useRef(detail);
  formRef.current = form;
  baseRef.current = base;
  detailRef.current = detail;
  const queue = useRef<Promise<boolean>>(Promise.resolve(true)); // 保存を1つずつ順に行う
  const delay = useRef(AUTOSAVE_QUICK);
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
    setBase(null);
    setLoadError(null);
    setSaveError(null);
    setNotice(null);
    setPlayError(false);
    api.video(videoId).then(
      (d) => {
        if (!current) return;
        const loaded = d.score === null ? { ...toForm(d), score: defaultScore } : toForm(d);
        setDetail(d);
        setForm(loaded);
        setBase(loaded);
      },
      (e: Error) => current && setLoadError(e.message),
    );
    return () => {
      current = false;
    };
  }, [videoId]);

  const evaluationDirty = form !== null && base !== null && !sameEvaluation(form, base);
  const dirty = evaluationDirty || (form !== null && base !== null && form.fileStem !== base.fileStem);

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

  // typing：文字を打っている途中で保存しないよう，長めに待つ
  const update = <K extends keyof Form>(key: K, value: Form[K], typing = false) => {
    delay.current = typing ? AUTOSAVE_TYPING : AUTOSAVE_QUICK;
    setForm((f) => (f ? { ...f, [key]: value } : f));
    setNotice(null);
    setSaveError(null);
  };

  // 未保存の変更を保存する．withName のときだけ，ファイル名の変更も行う（打っている途中の名前に変えないため）
  const doSave = async (withName: boolean): Promise<boolean> => {
    const f = formRef.current;
    const b = baseRef.current;
    const d = detailRef.current;
    if (!f || !b || !d || d.video_id !== videoId) return true;
    if (deleting.current === videoId) return true; // 削除する動画は保存しない
    const renaming = withName && f.fileStem !== b.fileStem;
    const changed = !sameEvaluation(f, b);
    if (!renaming && !changed) return true;
    const text = f.score.trim();
    let score: number | null = null;
    if (text !== "") {
      // 以前に付けた範囲外の得点は，変えていなければそのまま保存できる
      const unchanged = d.score !== null && String(d.score) === text;
      if (!unchanged && (!/^\d+$/.test(text) || Number(text) < scoreMin || Number(text) > scoreMax)) {
        setSaveError(`得点は ${scoreMin}〜${scoreMax} の整数で入力してください（空欄は未採点）．`);
        return false;
      }
      score = Number(text);
    }
    if (renaming && f.fileStem.trim() === "") {
      setSaveError("ファイル名を入力してください．");
      return false;
    }
    setSaving(true);
    setSaveError(null);
    try {
      if (renaming) {
        // 先に動画ファイルの名前を変える．失敗したら評価も保存せず，入力を残す
        const renamed = await api.renameFile(videoId, f.fileStem);
        const stem = splitName(renamed.relative_path)[0];
        setDetail(renamed);
        setBase((prev) => (prev ? { ...prev, fileStem: stem } : prev));
        setForm((cur) => (cur && cur.fileStem === f.fileStem ? { ...cur, fileStem: stem } : cur));
      }
      if (changed) {
        const saved = await api.saveEvaluation(videoId, {
          genre_id: f.genreId, tag_ids: f.tagIds, name_ids: f.nameIds, score, memo: f.memo,
        });
        setDetail(saved);
        // 保存中に続けて入力した分は form に残るので，その分はまた自動で保存される
        setBase((prev) => (prev ? { ...f, fileStem: prev.fileStem } : prev));
      }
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
  };
  const doSaveRef = useRef(doSave);
  doSaveRef.current = doSave;

  const save = useCallback((withName = false): Promise<boolean> => {
    const next = queue.current.then(() => doSaveRef.current(withName));
    queue.current = next.catch(() => false);
    return next;
  }, []);

  // 操作のあと，少し待ってから自動で保存する
  useEffect(() => {
    if (!evaluationDirty) return;
    const timer = window.setTimeout(() => void save(false), delay.current);
    return () => window.clearTimeout(timer);
  }, [form, base, evaluationDirty, save]);

  // ほかの画面や動画へ移る前に，未保存の分（ファイル名を含む）を保存する
  const flush = useCallback(() => save(true), [save]);
  useEffect(() => {
    props.registerFlush(flush);
    return () => props.registerFlush(null);
  }, [flush, props.registerFlush]);
  useEffect(() => {
    const onHide = () => { if (document.visibilityState === "hidden") void save(false); };
    document.addEventListener("visibilitychange", onHide);
    return () => document.removeEventListener("visibilitychange", onHide);
  }, [save]);

  // 初めから入っている既定の点を，利用者がその点で確定した（スライダーや得点欄に触れた）とき
  const confirmScore = () => {
    const b = baseRef.current;
    const d = detailRef.current;
    if (!b || !d || d.score !== null || b.score === "") return;
    delay.current = AUTOSAVE_QUICK;
    baseRef.current = { ...b, score: "" };
    setBase(baseRef.current);
  };
  const confirmScoreRef = useRef(confirmScore);
  confirmScoreRef.current = confirmScore;

  // この動画をゴミ箱へ移し，評価も消す．確かめてから行う．終わったら次の動画へ進む
  const deleting = useRef<string | null>(null);
  const removeVideo = () => {
    const d = detailRef.current;
    if (!d) return;
    const rated = d.score !== null || d.memo !== "" || d.genre_id !== null ||
      d.tag_ids.length > 0 || d.name_ids.length > 0;
    props.ask({
      title: "この動画を削除しますか？",
      message: `「${d.relative_path}」をゴミ箱へ移します．` +
        (rated ? "付けた得点，タグ，ジャンル，名前，メモも消えます．" : "") +
        "ファイルはゴミ箱から戻せますが，評価は戻せません．",
      confirm: "削除する",
      onConfirm: async () => {
        await queue.current; // 保存の途中なら，終わるのを待つ
        deleting.current = videoId;
        setSaving(true);
        setSaveError(null);
        try {
          await api.deleteVideo(videoId);
        } catch (e) {
          deleting.current = null;
          setSaveError(`削除できませんでした．${(e as Error).message}`);
          return;
        } finally {
          setSaving(false);
        }
        setDirty(false);
        props.onDeleted(nextId ?? previousId);
      },
    });
  };

  const goNext = useCallback(() => {
    if (nextId) guarded(() => props.onNavigate(nextId));
  }, [nextId, guarded, props.onNavigate]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      if (e.key === "Enter") {
        // 入っている点で確定して，次へ
        e.preventDefault();
        confirmScoreRef.current();
        if (nextId) goNext();
        else void save(true);
      } else if (e.key === "s") {
        e.preventDefault();
        void save(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [save, goNext, nextId]);

  // 文字を入力していないときだけ，キーで再生位置を動かす
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || e.isComposing) return;
      if (e.code === "Space" && (e.target === document.body || e.target === videoRef.current)) {
        // 空白キーで再生・一時停止（プレーヤーにフォーカスがなくても効く）
        const v = videoRef.current;
        if (!v) return;
        e.preventDefault();
        e.stopPropagation();
        if (v.paused) void v.play().catch(() => undefined);
        else v.pause();
        return;
      }
      if (e.code === "KeyQ" && !isTyping(e.target)) {
        // Q で映像を全画面にする．もう一度押す（または Esc）と戻る
        const v = videoRef.current;
        if (!v) return;
        e.preventDefault();
        e.stopPropagation();
        if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
        else void v.requestFullscreen().catch(() => undefined);
        return;
      }
      const delta = SEEK_KEYS[e.code];
      if (delta === undefined || isTyping(e.target)) return;
      // 得点の欄・スライダー・再生速度の選択にいるときの矢印キーは，その欄の操作に使う
      if (e.code.startsWith("Arrow") && usesArrows(e.target)) return;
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

  // 右の欄を出し入れする．隠すと，プレーヤーが横幅いっぱいになる
  const toggleSide = useCallback(() => {
    setSideHidden((hidden) => {
      const next = !hidden;
      try {
        window.localStorage.setItem(SIDE_KEY, next ? "1" : "0");
      } catch {
        /* 覚えておけなくても，その場の切り替えはできる */
      }
      // 欄の中にカーソルがあれば外す（メモなどは，ここで保存される）
      const active = document.activeElement;
      if (next && active instanceof HTMLElement && sideRef.current?.contains(active)) active.blur();
      return next;
    });
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // Tab だけで切り替える（Shift+Tab などは，ブラウザのフォーカス移動のまま）
      if (e.key !== "Tab" || e.shiftKey || e.metaKey || e.ctrlKey || e.altKey || e.isComposing) return;
      if (document.querySelector("[role=dialog]")) return; // 確認の表示中は，ボタン間の移動に使う
      e.preventDefault();
      toggleSide();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [toggleSide]);

  // プレーヤーのシークバーや音量のバーを動かすと，ブラウザのプレーヤー内部にフォーカスが残り，
  // そこではキー入力がページに届かない．動かし終えたらフォーカスを外して，ショートカットを効かせる
  const releaseTimer = useRef<number | null>(null);
  const releasePlayerFocus = useCallback(() => {
    if (releaseTimer.current !== null) window.clearTimeout(releaseTimer.current);
    releaseTimer.current = window.setTimeout(() => {
      releaseTimer.current = null;
      const video = videoRef.current;
      if (video && document.activeElement === video) video.blur();
    }, 200);
  }, []);
  useEffect(() => () => {
    if (releaseTimer.current !== null) window.clearTimeout(releaseTimer.current);
  }, []);

  // 文字を打つ欄では，Esc で欄から抜ける（そのあとショートカットが効く）
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.isComposing || e.defaultPrevented) return;
      const el = e.target;
      if (!(el instanceof HTMLElement) || !(isTyping(el) || usesArrows(el))) return;
      if (el === titleBox.current) {
        // ファイル名は，書きかけを捨てて元の名前に戻す（Esc では改名しない）
        const f = formRef.current;
        const b = baseRef.current;
        if (f && b) {
          formRef.current = { ...f, fileStem: b.fileStem };
          setForm(formRef.current);
        }
      }
      el.blur(); // メモなどは，抜けるときに保存される
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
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
        <div className="side-top">{props.top}</div>
        <div className="banner error">{loadError}</div>
        <button type="button" onClick={props.onBack}>一覧へ戻る</button>
      </div>
    );
  }
  if (!detail || !form) {
    return (
      <div className="view watch-view">
        <div className="side-top">{props.top}</div>
        <p className="muted">読み込み中…</p>
      </div>
    );
  }

  const present = detail.file_status === "present";
  const sliderValue = /^\d+$/.test(form.score.trim())
    ? Math.max(scoreMin, Math.min(scoreMax, Number(form.score)))
    : Math.round((scoreMin + scoreMax) / 2);

  return (
    <div className="view watch-view" data-testid="watch">
      <div className={sideHidden ? "watch-body wide" : "watch-body"}>
        <div className="player">
          {/* ファイル名はプレーヤーの上に置く */}
          <div className="file-name">
            <textarea className="file-name-input" rows={1} value={form.fileStem} data-testid="file-name"
              ref={titleBox} disabled={!present} aria-label="ファイル名"
              title={present ? "ファイル名．書き換えて Enter を押すか欄の外をクリックすると，動画ファイルの名前が変わります" : "ファイルが見つからないので変えられません"}
              onChange={(e) => update("fileStem", e.target.value.replace(/[\r\n]+/g, " "))}
              onBlur={() => void save(true)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); void save(true); }
              }} />
            <span className="ext">{splitName(detail.relative_path)[1]}</span>
            {sideHidden && (
              <button type="button" className="ghost side-toggle" data-testid="show-side"
                title="右の欄を出す（Tab キー）" onClick={toggleSide}>欄を出す</button>
            )}
          </div>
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
              onSeeked={releasePlayerFocus}
              onVolumeChange={releasePlayerFocus}
              onError={() => setPlayError(true)}
            />
          ) : (
            <div className="player-message">
              {present
                ? "この動画はブラウザで再生できません（未対応の形式か，ファイルを読めません）．評価の入力は続けられます．"
                : `${statusLabel(detail.file_status)}：動画ファイルが見つかりません．保存済みの評価は保持されています．`}
            </div>
          )}
        </div>
        <div className="side" ref={sideRef} data-testid="side">
          <div className="side-top" data-testid="side-top">
            {props.top}
            <div className="watch-nav">
              <button type="button" onClick={() => guarded(props.onBack)} data-testid="back">← 一覧へ戻る</button>
              <span className="position">{index >= 0 ? `${index + 1} / ${ids.length}` : ""}</span>
              {/* ここで改行する．1行目は「一覧へ戻る」と位置，2行目は「前へ」「次へ」「隠す」 */}
              <span className="nav-break" aria-hidden="true" />
              <button type="button" disabled={!previousId} data-testid="previous"
                onClick={() => previousId && guarded(() => props.onNavigate(previousId))}>前へ</button>
              <button type="button" disabled={!nextId} data-testid="skip"
                title="次の動画へ（⌘/Ctrl + Enter なら，入っている点で確定して次へ）"
                onClick={goNext}>次へ</button>
              <button type="button" className="ghost side-toggle" data-testid="hide-side"
                title="この欄を隠して，映像を横幅いっぱいにする（Tab キー）" onClick={toggleSide}>隠す</button>
            </div>
          </div>
        <form className="rating" noValidate onSubmit={(e) => { e.preventDefault(); confirmScore(); void save(false); }}>
          <label className="kind-score" title={`${scoreMin}〜${scoreMax}．空欄は未採点`}><span className="side-heading" data-testid="score-heading">得点</span>
            <div className="row">
              <input type="number" className="score-input" min={scoreMin} max={scoreMax} step={1}
                inputMode="numeric" placeholder="未採点" value={form.score} data-testid="score"
                onChange={(e) => update("score", e.target.value, true)} />
              <input type="range" min={scoreMin} max={scoreMax} step={1} value={sliderValue}
                className={form.score.trim() === "" ? "unset" : ""}
                aria-label="得点スライダー"
                onPointerDown={confirmScore}
                onKeyDown={(e) => {
                  // 点を動かすキーと Enter・空白だけを「触れた」と見なす（Tab で通り過ぎただけでは確定しない）
                  if (/^(Arrow|Home|End|Page|Enter| $)/.test(e.key)) confirmScore();
                }}
                onChange={(e) => update("score", e.target.value)} />
            </div>
          </label>
          <button type="button" className="ghost unrate" disabled={form.score === ""}
            data-testid="unrate" onClick={() => update("score", "")}>未採点に戻す</button>
          <LabelPicker title="タグ" testid="tag" labels={tags} selected={form.tagIds}
            onChange={(ids) => update("tagIds", ids)} onAdd={addLabel("tags", "tagIds")} />
          <LabelPicker title="ジャンル" testid="genre" labels={genres} single
            selected={form.genreId === null ? [] : [form.genreId]}
            onChange={(ids) => update("genreId", ids[0] ?? null)} onAdd={addGenre} />
          <LabelPicker title="名前" testid="name" labels={names} selected={form.nameIds}
            onChange={(ids) => update("nameIds", ids)} onAdd={addLabel("names", "nameIds")} />
          <label className="kind-memo"><span className="side-heading" data-testid="memo-heading">メモ</span>
            <textarea className="memo" rows={3} value={form.memo} data-testid="memo"
              onChange={(e) => update("memo", e.target.value, true)} onBlur={() => void save(false)} />
          </label>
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
          {saveError && <div className="banner error" data-testid="save-error">{saveError}</div>}
          <div className="actions">
            <span className="save-state" data-testid="save-state">
              {saving ? "保存中…" : saveError ? "" : dirty ? "未保存の変更があります" : notice ?? ""}
            </span>
          </div>
          <button type="button" className="ghost delete-video" data-testid="delete-video"
            title="動画ファイルをゴミ箱へ移し，評価も消します" disabled={saving}
            onClick={removeVideo}>この動画を削除…</button>
        </form>
        </div>
      </div>
    </div>
  );
}
