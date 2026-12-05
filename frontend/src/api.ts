// バックエンド（同じPCのループバック）とのやり取り．外部には一切接続しない．

export type FileStatus = "present" | "missing" | "replaced";

export interface VideoItem {
  video_id: string;
  title: string;
  relative_path: string;
  duration_seconds: number | null;
  width: number | null;
  height: number | null;
  size_bytes: number | null;
  file_status: FileStatus;
  created_at: string;
  score: number | null;
  genre_ids: number[];
  has_memo: boolean;
  evaluated_at: string;
  poster: boolean;
  preview: boolean;
  media_key: string;
}

export interface VideoDetail extends VideoItem {
  memo: string;
}

export interface Genre {
  genre_id: number;
  name: string;
  video_count: number;
}

export interface ScanResult {
  files: number;
  added: number;
  unchanged: number;
  updated: number;
  restored: number;
  missing: number;
  replaced: number;
  removed: number;
}

export interface AppState {
  configured: boolean;
  ready: boolean;
  db_error: string | null;
  video_dir: string | null;
  db_path: string | null;
  folder_available: boolean;
  schema_version: number;
  score_min: number;
  score_max: number;
  can_pick: boolean;
  scan: {
    running: boolean;
    done: number;
    total: number;
    result: ScanResult | null;
    error: string | null;
    finished_at: string | null;
  };
  media: {
    state: "idle" | "running" | "low_space" | "stopped";
    videos: number;
    posters_ready: number;
    previews_ready: number;
    posters_failed: number;
    previews_failed: number;
  } | null;
  counts: { total: number; present: number; missing: number; unrated: number } | null;
}

export interface Filters {
  q: string;
  rated: "all" | "rated" | "unrated";
  status: "present" | "missing" | "all";
  genre: string;
  sort: "title" | "score" | "created" | "duration" | "evaluated";
  order: "asc" | "desc";
}

export interface Candidate {
  video_id: string;
  title: string;
  relative_path: string;
  duration_seconds: number | null;
  size_bytes: number | null;
  created_at: string;
  same_content: boolean;
}

export interface EvaluationInput {
  title: string;
  genre_ids: number[];
  score: number | null;
  memo: string;
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json", "X-Requested-With": "video_rater" },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
    });
  } catch {
    throw new Error("アプリに接続できません．アプリが起動しているか確認してください．");
  }
  if (!response.ok) {
    let message = `エラーが発生しました（${response.status}）．`;
    try {
      const data = await response.json();
      if (typeof data.detail === "string") message = data.detail;
      else if (response.status === 422) message = "入力した値を保存できません．";
    } catch {
      /* 本文がJSONでない場合は既定の文言を使う */
    }
    throw new Error(message);
  }
  return (await response.json()) as T;
}

export const api = {
  state: () => request<AppState>("GET", "/api/state"),
  videos: (f: Filters) => {
    const p = new URLSearchParams({ rated: f.rated, status: f.status, sort: f.sort, order: f.order });
    if (f.q.trim()) p.set("q", f.q.trim());
    if (f.genre) p.set("genre", f.genre);
    return request<VideoItem[]>("GET", `/api/videos?${p}`);
  },
  video: (id: string) => request<VideoDetail>("GET", `/api/videos/${encodeURIComponent(id)}`),
  saveEvaluation: (id: string, body: EvaluationInput) =>
    request<VideoDetail>("PUT", `/api/videos/${encodeURIComponent(id)}/evaluation`, body),
  genres: () => request<Genre[]>("GET", "/api/genres"),
  addGenre: (name: string) => request<Genre>("POST", "/api/genres", { name }),
  renameGenre: (id: number, name: string) => request<Genre>("PUT", `/api/genres/${id}`, { name }),
  deleteGenre: (id: number) => request<{ deleted: boolean }>("DELETE", `/api/genres/${id}`),
  applySettings: (video_dir: string, db_path: string, create_db: boolean) =>
    request<AppState>("POST", "/api/settings", { video_dir, db_path, create_db }),
  pick: (kind: "folder" | "db_open" | "db_new") =>
    request<{ path: string | null }>("POST", "/api/pick", { kind }),
  scan: () => request<{ started: boolean }>("POST", "/api/scan"),
  backup: () => request<{ path: string }>("POST", "/api/backup"),
  regenerate: (kind: "preview" | "all") =>
    request<{ removed: number }>("POST", "/api/media/regenerate", { kind }),
  relinkCandidates: (id: string) =>
    request<Candidate[]>("GET", `/api/videos/${encodeURIComponent(id)}/relink-candidates`),
  relink: (id: string, target: string) =>
    request<VideoDetail>("POST", `/api/videos/${encodeURIComponent(id)}/relink`, {
      target_video_id: target,
    }),
};

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !isFinite(seconds)) return "--:--";
  const total = Math.max(0, Math.floor(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "";
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(2)} GB`;
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1e3))} kB`;
}

export function statusLabel(status: FileStatus): string {
  if (status === "missing") return "所在不明";
  if (status === "replaced") return "要確認（同名で別内容）";
  return "";
}
