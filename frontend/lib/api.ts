/**
 * API client for communicating with the ArXiviz backend (Team 3).
 *
 * Supports toggling between mock data and real API via environment variable.
 */

import { DEMO_PAPER_IDS, getDemoPaper, MOCK_PAPER, MOCK_STATUS } from "./mock-data";
import type { Paper, PaperStatus, PaperSummary, ProcessingStatus, Section } from "./types";

// Toggle between mock and real API
const USE_MOCK = process.env.NEXT_PUBLIC_USE_MOCK === "true";

// Backend API base URL — env var wins; production builds fall back to the
// Azure backend, dev builds to localhost. Exported for the server-side
// metadata fetch (lib/paper-metadata.ts), which must hit the same backend.
export const API_BASE =
  process.env.NEXT_PUBLIC_API_URL ||
  (process.env.NODE_ENV === "production"
    ? "https://arxivisual-api.purplepond-ac9e2dc5.eastus2.azurecontainerapps.io"
    : "http://localhost:8000");

/**
 * A refusal from the API. The message keeps the "[status] sentence" shape the
 * UI and PostHog already rely on (ErrorState strips the prefix, the prefix
 * keeps `paper_start_rejected.reason` sliceable); `status` is for code that
 * must tell a 401 (sign in again) from everything else.
 */
export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, detail: string) {
    super(`[${status}] ${detail}`);
    this.name = "ApiError";
    this.status = status;
  }
}

/**
 * Turn a failed response into an ApiError carrying FastAPI's
 * {"detail": "..."} sentence (503 Temporal outage, 429 rate limit, Turnstile,
 * sign-in and budget-cap rejections all carry one) instead of raw JSON.
 * Retry-After is not read: the API is cross-origin and CORS does not expose
 * it; the sentences already say when to retry.
 */
export async function apiError(res: Response, fallback: string): Promise<ApiError> {
  const errorText = await res.text().catch(() => "");
  let detail = errorText.slice(0, 300);
  try {
    const body = JSON.parse(errorText);
    if (typeof body?.detail === "string") detail = body.detail;
  } catch {
    // Non-JSON body (proxy or gateway page): keep the truncated text.
  }
  return new ApiError(res.status, detail || fallback);
}

// === Types matching backend schemas ===

export type JobStatus = "queued" | "processing" | "completed" | "failed";
export type VisualizationStatus = "pending" | "rendering" | "complete" | "failed";

export interface ProcessResponse {
  job_id: string;
  arxiv_id: string;
  status: JobStatus;
  message: string;
}

export interface StatusResponse {
  job_id: string;
  arxiv_id: string;
  status: JobStatus;
  progress: number; // 0-100
  current_step?: string;
  sections_completed: number;
  sections_total: number;
  error?: string;
  created_at: string;
  estimated_completion?: string;
}

export interface SectionResponse {
  id: string;
  title: string;
  content: string;
  summary?: string;
  level: number;
  order_index: number;
  equations: string[];
  video_url?: string;
  videos?: SectionVideoResponse[];
}

export interface VisualizationResponse {
  id: string;
  section_id: string;
  concept: string;
  video_url?: string;
  status: VisualizationStatus;
}

export interface SectionVideoResponse {
  viz_id: string;
  video_url: string;
  concept: string;
}

export interface PaperResponse {
  paper_id: string;
  title: string;
  authors: string[];
  abstract: string;
  pdf_url: string;
  html_url?: string;
  sections: SectionResponse[];
  visualizations: VisualizationResponse[];
  processed_at: string;
}

export interface PaperSummaryResponse {
  paper_id: string;
  title: string;
  authors: string[];
  visualization_count: number;
  status?: PaperStatus;
  processed_at: string;
}

export interface PaperListResponse {
  papers: PaperSummaryResponse[];
  total: number;
}

export interface HealthResponse {
  status: string;
  version: string;
  services: Record<string, string>;
}

// === Helpers ===

/**
 * Resolve a video URL: absolute URLs (from R2 cloud) pass through,
 * relative URLs (from local backend) get prefixed with API_BASE.
 */
function resolveVideoUrl(url: string | undefined | null): string | undefined {
  if (!url) return undefined;
  if (url.startsWith("http://") || url.startsWith("https://")) {
    return url;
  }
  return `${API_BASE}${url}`;
}

// === API Functions ===

/**
 * Start processing an arXiv paper.
 * Returns a job_id that can be polled for status.
 */
export async function processArxivPaper(
  arxivId: string,
  turnstileToken?: string | null,
  sessionToken?: string | null
): Promise<ProcessResponse> {
  if (USE_MOCK) {
    // Simulate API delay
    await new Promise((r) => setTimeout(r, 500));
    return {
      job_id: "mock-job-" + Date.now(),
      arxiv_id: arxivId,
      status: "queued",
      message: "Processing started (mock mode)",
    };
  }

  // The session (lib/auth.ts) rides in a header, not a cookie: the API is on
  // another site, where a cookie of ours would be a dropped third-party one.
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (sessionToken) headers.Authorization = `Bearer ${sessionToken}`;
  const res = await fetch(`${API_BASE}/api/process`, {
    method: "POST",
    headers,
    body: JSON.stringify({ arxiv_id: arxivId, turnstile_token: turnstileToken ?? null }),
  });

  if (!res.ok) throw await apiError(res, "Failed to start processing.");

  return res.json();
}

/**
 * Poll the processing status of a job.
 */
export async function getProcessingStatus(jobId: string): Promise<StatusResponse> {
  if (USE_MOCK) {
    await new Promise((r) => setTimeout(r, 300));
    return {
      job_id: jobId,
      arxiv_id: MOCK_STATUS.job_id,
      status: MOCK_STATUS.status as JobStatus,
      progress: Math.round(MOCK_STATUS.progress * 100),
      current_step: MOCK_STATUS.current_step,
      sections_completed: MOCK_STATUS.sections_completed,
      sections_total: MOCK_STATUS.sections_total,
      created_at: new Date().toISOString(),
    };
  }

  const res = await fetch(`${API_BASE}/api/status/${encodeURIComponent(jobId)}`);

  if (!res.ok) {
    if (res.status === 404) {
      throw new Error(`Job not found: ${jobId}`);
    }
    const errorText = await res.text();
    throw new Error(`Failed to get status: ${res.status} - ${errorText}`);
  }

  return res.json();
}

/**
 * Get a processed paper with all sections and visualizations.
 * Returns null if paper hasn't been processed yet (404).
 */
export async function getPaper(arxivId: string): Promise<Paper | null> {
  // Demo paper fast path — always works, no backend needed
  const demoPaper = getDemoPaper(arxivId);
  if (demoPaper) {
    return demoPaper;
  }

  if (USE_MOCK) {
    await new Promise((r) => setTimeout(r, 400));
    return {
      ...MOCK_PAPER,
      paper_id: arxivId,
    };
  }

  const res = await fetch(`${API_BASE}/api/paper/${encodeURIComponent(arxivId)}`);

  if (res.status === 404) {
    return null; // Paper not processed yet
  }

  if (!res.ok) {
    const errorText = await res.text();
    throw new Error(`Failed to get paper: ${res.status} - ${errorText}`);
  }

  const data: PaperResponse = await res.json();

  // The backend decides what each section shows (every complete video,
  // newest first; superseded rows excluded). Re-deriving it here from
  // data.visualizations picked up pending/failed rows with leftover URLs.
  const sections: Section[] = data.sections.map((s) => {
    return {
      id: s.id,
      title: s.title,
      content: s.content,
      summary: s.summary || undefined,
      level: s.level,
      order_index: s.order_index,
      equations: s.equations,
      video_url: resolveVideoUrl(s.videos?.[0]?.video_url ?? s.video_url),
      viz_id: s.videos?.[0]?.viz_id,
      // Backend now lists every complete video per section (newest first);
      // fall back to the single legacy mapping for older responses.
      videos: (s.videos ?? []).map((v) => ({
        viz_id: v.viz_id,
        video_url: resolveVideoUrl(v.video_url) ?? v.video_url,
        concept: v.concept,
      })),
    };
  });

  return {
    paper_id: data.paper_id,
    title: data.title,
    authors: data.authors,
    abstract: data.abstract,
    pdf_url: data.pdf_url,
    html_url: data.html_url,
    sections,
  };
}

/**
 * List all processed papers as lightweight summaries for the Explore gallery.
 * Calls GET /api/papers.
 */
export async function listPapers(): Promise<PaperSummary[]> {
  if (USE_MOCK) {
    await new Promise((r) => setTimeout(r, 400));
    return Array.from(DEMO_PAPER_IDS)
      .map((id) => getDemoPaper(id))
      .filter((p): p is Paper => p !== null)
      .map((p) => ({
        paper_id: p.paper_id,
        title: p.title,
        authors: p.authors,
        visualization_count:
          p.sections.filter((s) => s.video_url).length || p.sections.length,
        status: "ready" as const,
        processed_at: new Date().toISOString(),
      }));
  }

  const res = await fetch(`${API_BASE}/api/papers`);

  if (!res.ok) {
    const errorText = await res.text();
    throw new Error(`Failed to list papers: ${res.status} - ${errorText}`);
  }

  const data: PaperListResponse = await res.json();

  // Map backend summaries (paper_id) to the frontend PaperSummary type.
  return data.papers.map((p) => ({
    paper_id: p.paper_id,
    title: p.title,
    authors: p.authors,
    visualization_count: p.visualization_count,
    status: p.status ?? "ready",
    processed_at: p.processed_at,
  }));
}

/**
 * Get the URL for a video. In the real API, this endpoint serves the video directly.
 */
export function getVideoUrl(videoId: string): string {
  if (USE_MOCK) {
    return "https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4";
  }
  return `${API_BASE}/api/video/${encodeURIComponent(videoId)}`;
}

/**
 * Check the health of the backend API.
 */
export async function checkHealth(): Promise<HealthResponse> {
  if (USE_MOCK) {
    return {
      status: "healthy",
      version: "mock",
      services: {
        database: "mock",
        manim: "mock",
        redis: "mock",
      },
    };
  }

  const res = await fetch(`${API_BASE}/api/health`);

  if (!res.ok) {
    throw new Error(`Health check failed: ${res.status}`);
  }

  return res.json();
}

/**
 * Convert ProcessingStatus (frontend type) from StatusResponse (backend type)
 */
export function toProcessingStatus(response: StatusResponse): ProcessingStatus {
  return {
    job_id: response.job_id,
    status: response.status,
    progress: response.progress, // Backend sends 0.0-1.0, frontend expects 0-1
    sections_completed: response.sections_completed,
    sections_total: response.sections_total,
    current_step: response.current_step,
    error: response.error,
  };
}

/**
 * Send viewer feedback. Video votes are labeled ground truth for the
 * backend's visual-QA loop; site comments are feature requests.
 * Fire-and-forget friendly: callers may ignore the promise.
 */
async function postFeedback(body: Record<string, unknown>): Promise<void> {
  const res = await fetch(`${API_BASE}/api/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`Feedback failed: ${res.status}`);
}

export function sendVideoFeedback(
  vizId: string,
  vote: "up" | "down",
  reason?: string
): Promise<void> {
  return postFeedback({ kind: "video", viz_id: vizId, vote, reason });
}

export function sendSiteFeedback(comment: string): Promise<void> {
  return postFeedback({ kind: "site", comment });
}
