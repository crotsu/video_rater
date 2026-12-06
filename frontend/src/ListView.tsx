import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties } from "react";
import { api, formatDuration, statusLabel } from "./api";
import type { Filters, Tag, Label, VideoItem } from "./api";

const PAD = 16;
const GAP = 14;
const MIN_CARD = 220;
const INFO_HEIGHT = 106; // タイトル3行＋得点などの1行
const HOVER_DELAY_MS = 400; // 素早く通過しただけでは再生しない
const PREVIEW_SECTIONS = 10; // 原本を等分する数
const PREVIEW_LENGTH = 2; // 各場面の長さ（秒）

const DEFAULT_FILTERS: Filters = {
  q: "", rated: "all", status: "present", genre: "", tag: "", name: "", sort: "title", order: "asc",
};

interface Props {
  active: boolean;
  genres: Label[];
  tags: Tag[];
  names: Label[];
  refreshKey: string;
  onOpen: (id: string, ids: string[]) => void;
}

/** ホバーが確定したカードにだけ置く，無音のプレビュー動画． */
function Preview({ src, duration }: { src: string; duration: number | null }) {
  const ref = useRef<HTMLVideoElement>(null);
  const [shown, setShown] = useState(false);
  const [time, setTime] = useState(0);

  useEffect(() => {
    const video = ref.current;
    if (!video) return;
    video.muted = true;
    video.play().catch(() => undefined);
    return () => {
      // 離れたら読み込みごと取り消す
      video.pause();
      video.removeAttribute("src");
      video.load();
    };
  }, []);

  // プレビュー内の時刻から，原本での時刻を求める（全長20秒以下は全長をそのまま再生している）
  const step = (duration ?? 0) / PREVIEW_SECTIONS;
  const sourceTime = step <= PREVIEW_LENGTH
    ? time
    : Math.min(PREVIEW_SECTIONS - 1, Math.floor(time / PREVIEW_LENGTH)) * step + (time % PREVIEW_LENGTH);
  return (
    <>
      <video
        ref={ref}
        className={shown ? "preview shown" : "preview"}
        src={src}
        muted
        loop
        playsInline
        preload="auto"
        data-testid="preview"
        onPlaying={() => setShown(true)}
        onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
      />
      {shown && <span className="badge time-in-source">{formatDuration(sourceTime)}〜</span>}
    </>
  );
}

interface CardProps {
  item: VideoItem;
  genreName: string;
  tagName: string;
  personName: string;
  style: CSSProperties;
  previewing: boolean;
  onHover: (id: string) => void;
  onLeave: () => void;
  onOpen: (id: string) => void;
}

const Card = memo(function Card(props: CardProps) {
  const { item, genreName, tagName, personName, style, previewing, onHover, onLeave, onOpen } = props;
  const lost = item.file_status !== "present";
  return (
    <button
      type="button"
      className={lost ? "card lost" : "card"}
      style={style}
      data-testid="card"
      data-video-id={item.video_id}
      title={item.relative_path}
      onMouseEnter={() => onHover(item.video_id)}
      onMouseMove={() => onHover(item.video_id)}
      onMouseLeave={onLeave}
      onClick={() => onOpen(item.video_id)}
    >
      <div className="thumb">
        {item.poster ? (
          <img
            src={`/media/poster/${item.video_id}?v=${item.media_key}`}
            alt=""
            loading="lazy"
            decoding="async"
            draggable={false}
          />
        ) : (
          <div className="no-poster">{lost ? statusLabel(item.file_status) : "サムネイルなし"}</div>
        )}
        {previewing && item.preview && (
          <Preview src={`/media/preview/${item.video_id}?v=${item.media_key}`} duration={item.duration_seconds} />
        )}
        <span className="badge duration">{formatDuration(item.duration_seconds)}</span>
      </div>
      <div className="info">
        <div className="title">{item.title}</div>
        <div className="meta">
          {item.score === null ? (
            <span className="score unrated">未採点</span>
          ) : (
            <span className="score">{item.score}点</span>
          )}
          {personName && <span className="label-name person" title={personName}>{personName}</span>}
          {genreName && <span className="label-name genre" title={genreName}>{genreName}</span>}
          {tagName && <span className="label-name" title={tagName}>{tagName}</span>}
          {item.has_memo && <span className="memo-mark" title="メモあり">メモ</span>}
          {lost && <span className="lost-mark">{statusLabel(item.file_status)}</span>}
        </div>
      </div>
    </button>
  );
});

export function ListView({ active, genres, tags, names, refreshKey, onOpen }: Props) {
  const [filters, setFilters] = useState<Filters>(DEFAULT_FILTERS);
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<VideoItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const requestNo = useRef(0);

  useEffect(() => {
    const timer = window.setTimeout(
      () => setFilters((f) => (f.q === query ? f : { ...f, q: query })), 250);
    return () => window.clearTimeout(timer);
  }, [query]);

  useEffect(() => {
    const mine = ++requestNo.current;
    api.videos(filters).then(
      (list) => {
        if (mine !== requestNo.current) return;
        setItems(list);
        setError(null);
      },
      (e: Error) => {
        if (mine === requestNo.current) setError(e.message);
      },
    );
  }, [filters, refreshKey]);

  // ---- 表示範囲だけを描画する ----
  const scroller = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [scrollTop, setScrollTop] = useState(0);

  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const measure = () => {
      if (el.clientWidth > 0) setSize({ width: el.clientWidth, height: el.clientHeight });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    // 条件を変えたら先頭から．視聴画面から戻っただけでは位置を保つ．
    if (scroller.current) scroller.current.scrollTop = 0;
    setScrollTop(0);
  }, [filters]);

  // ---- ホバーでのプレビュー（同時に1本だけ） ----
  const [previewId, setPreviewId] = useState<string | null>(null);
  const hover = useRef<{ id: string | null; timer: number | undefined }>({ id: null, timer: undefined });

  const cancelPreview = useCallback(() => {
    window.clearTimeout(hover.current.timer);
    hover.current = { id: null, timer: undefined };
    setPreviewId(null);
  }, []);

  const onHover = useCallback((id: string) => {
    if (hover.current.id === id) return; // 待機中または再生中
    window.clearTimeout(hover.current.timer);
    setPreviewId(null);
    hover.current = {
      id,
      timer: window.setTimeout(() => setPreviewId(id), HOVER_DELAY_MS),
    };
  }, []);

  useEffect(() => {
    if (!active) cancelPreview();
  }, [active, cancelPreview]);

  useEffect(() => {
    const onHidden = () => {
      if (document.hidden) cancelPreview();
    };
    document.addEventListener("visibilitychange", onHidden);
    window.addEventListener("blur", cancelPreview);
    return () => {
      document.removeEventListener("visibilitychange", onHidden);
      window.removeEventListener("blur", cancelPreview);
      window.clearTimeout(hover.current.timer);
    };
  }, [cancelPreview]);

  const ids = useMemo(() => (items ?? []).map((v) => v.video_id), [items]);
  const open = useCallback((id: string) => onOpen(id, ids), [onOpen, ids]);

  const count = items?.length ?? 0;
  const inner = Math.max(size.width - PAD * 2, MIN_CARD);
  const columns = Math.max(1, Math.floor((inner + GAP) / (MIN_CARD + GAP)));
  const cardWidth = (inner - GAP * (columns - 1)) / columns;
  const cardHeight = Math.round((cardWidth * 9) / 16) + INFO_HEIGHT;
  const rowHeight = cardHeight + GAP;
  const rows = Math.ceil(count / columns);
  const totalHeight = rows > 0 ? rows * rowHeight - GAP + PAD * 2 : 0;
  const firstRow = Math.max(0, Math.floor((scrollTop - PAD) / rowHeight) - 1);
  const lastRow = Math.min(rows - 1, Math.floor((scrollTop + size.height - PAD) / rowHeight) + 1);

  const cards = [];
  if (items && size.width > 0) {
    for (let row = firstRow; row <= lastRow; row++) {
      for (let col = 0; col < columns; col++) {
        const item = items[row * columns + col];
        if (!item) break;
        cards.push(
          <Card
            key={item.video_id}
            item={item}
            genreName={genres.find((g) => g.id === item.genre_id)?.name ?? ""}
            tagName={tags.filter((g) => item.tag_ids.includes(g.id)).map((g) => g.name).join("・")}
            personName={names.filter((n) => item.name_ids.includes(n.id)).map((n) => n.name).join("・")}
            style={{
              width: cardWidth,
              height: cardHeight,
              transform: `translate(${PAD + col * (cardWidth + GAP)}px, ${PAD + row * rowHeight}px)`,
            }}
            previewing={active && previewId === item.video_id}
            onHover={onHover}
            onLeave={cancelPreview}
            onOpen={open}
          />,
        );
      }
    }
  }

  const set = <K extends keyof Filters>(key: K, value: Filters[K]) =>
    setFilters((f) => ({ ...f, [key]: value }));
  const filtered = filters.q !== "" || filters.rated !== "all" || filters.genre !== "" || filters.tag !== "" || filters.name !== "" ||
    filters.status !== "present";

  return (
    <div className={active ? "view list-view" : "view list-view inactive"} aria-hidden={!active}>
      <div className="toolbar">
        <input
          type="search"
          className="search"
          placeholder="タイトル・ファイル名・名前・メモを検索"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          data-testid="search"
        />
        <select value={filters.rated} data-testid="filter-rated"
          onChange={(e) => set("rated", e.target.value as Filters["rated"])}>
          <option value="all">採点状態：すべて</option>
          <option value="unrated">未採点だけ</option>
          <option value="rated">採点済みだけ</option>
        </select>
        <select value={filters.genre} data-testid="filter-genre" onChange={(e) => set("genre", e.target.value)}>
          <option value="">ジャンル：すべて</option>
          <option value="none">ジャンルなし</option>
          {genres.map((g) => (
            <option key={g.id} value={String(g.id)}>{g.name}</option>
          ))}
        </select>
        <select value={filters.tag} data-testid="filter-tag" onChange={(e) => set("tag", e.target.value)}>
          <option value="">タグ：すべて</option>
          <option value="none">タグなし</option>
          {tags.map((g) => (
            <option key={g.id} value={String(g.id)}>{g.name}</option>
          ))}
        </select>
        <select value={filters.name} data-testid="filter-name" onChange={(e) => set("name", e.target.value)}>
          <option value="">名前：すべて</option>
          <option value="none">名前なし</option>
          {names.map((n) => (
            <option key={n.id} value={String(n.id)}>{n.name}</option>
          ))}
        </select>
        <select value={filters.status}
          onChange={(e) => set("status", e.target.value as Filters["status"])}>
          <option value="present">ファイルあり</option>
          <option value="missing">所在不明・要確認</option>
          <option value="all">すべての登録</option>
        </select>
        <select value={filters.sort} data-testid="sort"
          onChange={(e) => set("sort", e.target.value as Filters["sort"])}>
          <option value="title">並び順：タイトル</option>
          <option value="score">得点</option>
          <option value="created">登録日</option>
          <option value="evaluated">評価の更新日</option>
          <option value="duration">長さ</option>
        </select>
        <button type="button" className="ghost"
          onClick={() => set("order", filters.order === "asc" ? "desc" : "asc")}
          title="昇順・降順を切り替える">
          {filters.order === "asc" ? "昇順 ↑" : "降順 ↓"}
        </button>
        {filtered && (
          <button type="button" className="ghost"
            onClick={() => { setQuery(""); setFilters({ ...DEFAULT_FILTERS, sort: filters.sort, order: filters.order }); }}>
            条件を解除
          </button>
        )}
        <span className="count" data-testid="count">{items ? `${count} 件` : "読み込み中…"}</span>
      </div>
      {error && <div className="banner error">{error}</div>}
      <div
        className="grid-scroller"
        ref={scroller}
        data-testid="grid"
        onScroll={(e) => {
          cancelPreview();
          setScrollTop(e.currentTarget.scrollTop);
        }}
      >
        <div className="grid" style={{ height: totalHeight }}>{cards}</div>
        {items && count === 0 && (
          <div className="empty">
            {filtered ? "条件に合う動画がありません．" : "動画がまだ登録されていません．管理・設定で走査してください．"}
          </div>
        )}
      </div>
    </div>
  );
}
