import type {
  EntityHit,
  EvidenceResponse,
  ExposureResponse,
  Feed,
  Filings,
  HoldingsResponse,
  ImportJob,
  ImportRequest,
  ImportResponse,
  ReviewQueue,
  Social,
} from "./types";

// In development Vite proxies /api to the FastAPI backend on 127.0.0.1:8000.
const BASE = "/api";

/** A failed call, with the status so a page can tell "nothing imported yet" (404) from a fault. */
export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly detail: string,
  ) {
    super(
      status === 404 && detail === "Not Found"
        ? "The server does not know this page's data call. It is running older code: rebuild the API (docker compose up -d --build --no-deps api) or run it from the venv."
        : `${status}: ${detail}`,
    );
    this.name = "ApiError";
  }
}

/**
 * "There is no data yet" (the API's own 404, with a message), as opposed to a route the backend
 * does not have (FastAPI's bare "Not Found", which means the server is running older code).
 */
export function isNotFound(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404 && error.detail !== "Not Found";
}

export function isOldBackend(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404 && error.detail === "Not Found";
}

async function send<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(BASE + path, init);
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // keep the status text
    }
    throw new ApiError(response.status, detail);
  }
  // A 204 has no body.
  return (response.status === 204 ? undefined : await response.json()) as T;
}

const get = <T>(path: string): Promise<T> => send<T>(path);

const postJson = <T = void>(path: string, body?: unknown): Promise<T> =>
  send<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

/** Whether the server answers at all; the app bar's status chip polls this. */
export function fetchHealth(): Promise<{ status: string }> {
  return get<{ status: string }>("/health");
}

export function fetchExposure(
  asOf?: string,
  top = 15,
  expand: number[] = [],
): Promise<ExposureResponse> {
  const query = new URLSearchParams({ top: String(top) });
  if (asOf) query.set("as_of", asOf);
  for (const id of expand) query.append("expand", String(id));
  return get<ExposureResponse>(`/portfolio/exposure?${query.toString()}`);
}

/** The portfolio as a list: value, the latest day's change, one row per holding (ADR 0016). */
export function fetchHoldings(asOf?: string): Promise<HoldingsResponse> {
  return get<HoldingsResponse>(`/portfolio/holdings${asOf ? `?as_of=${encodeURIComponent(asOf)}` : ""}`);
}

export function fetchEvidence(edgeId: number): Promise<EvidenceResponse> {
  return get<EvidenceResponse>(`/edges/${edgeId}/evidence`);
}

export function fetchReview(): Promise<ReviewQueue> {
  return get<ReviewQueue>("/review?limit=200");
}

export function searchEntities(query: string): Promise<EntityHit[]> {
  return get<EntityHit[]>(`/review/search?q=${encodeURIComponent(query)}`);
}

export function acceptReview(queueId: number, entityId: number): Promise<void> {
  return postJson(`/review/${queueId}/accept`, { entity_id: entityId });
}

export function rejectReview(queueId: number): Promise<void> {
  return postJson(`/review/${queueId}/reject`);
}

/**
 * The news feed; with `holding`, only the companies that holding reaches. `sort` is "impact" (the
 * ranking) or "newest"; the server sorts before it applies `limit`.
 */
export function fetchFeed(
  since?: string,
  holding?: string,
  sort?: "impact" | "newest",
  limit?: number,
): Promise<Feed> {
  const query = new URLSearchParams();
  if (since) query.set("since", since);
  if (holding) query.set("holding", holding);
  if (sort) query.set("sort", sort);
  if (limit) query.set("limit", String(limit));
  const text = query.toString();
  return get<Feed>(`/feed${text ? `?${text}` : ""}`);
}

/**
 * Live updates: the server pushes `news` when the news worker has stored or labelled articles,
 * `prices` when the prices worker has stored minute bars (ADR 0022), and `filings` when the filings
 * worker has stored new filings (ADR 0021), and `social` when the social worker has stored or tagged
 * Reddit posts (ADR 0024). Calls `onNews`, `onPrices`, `onFilings` or `onSocial` then, and
 * `onStatus` as the stream connects or drops (EventSource reconnects by itself). Returns the
 * function that closes it.
 */
export function subscribeNews(
  onNews: () => void,
  onStatus: (live: boolean) => void,
  onPrices?: () => void,
  onFilings?: () => void,
  onSocial?: () => void,
): () => void {
  const source = new EventSource(`${BASE}/feed/stream`);
  source.addEventListener("ready", () => onStatus(true));
  source.addEventListener("news", () => onNews());
  if (onPrices) source.addEventListener("prices", () => onPrices());
  if (onFilings) source.addEventListener("filings", () => onFilings());
  if (onSocial) source.addEventListener("social", () => onSocial());
  source.onerror = () => onStatus(false);
  return () => source.close();
}

/** SEC filings of the companies behind your holdings, newest first. */
export function fetchFilings(params: {
  holding?: string;
  company?: number;
  form?: "all" | "annual" | "quarterly" | "current";
  since?: string;
  limit?: number;
}): Promise<Filings> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value != null && value !== "") query.set(key, String(value));
  }
  const text = query.toString();
  return get<Filings>(`/filings${text ? `?${text}` : ""}`);
}

/** Imports positions from the file's text; the API stores it raw first and runs the connector. */
export function importHoldings(request: ImportRequest): Promise<ImportResponse> {
  return postJson<ImportResponse>("/import/holdings", request);
}

export function fetchImportStatus(importId: number): Promise<ImportJob> {
  return get<ImportJob>(`/import/${importId}`);
}

export function fetchLatestImport(): Promise<ImportJob | null> {
  return get<ImportJob | null>("/import");
}

export function rerunImport(importId: number): Promise<ImportJob> {
  return postJson<ImportJob>(`/import/${importId}/rerun`);
}

/** Reddit attention and tone for the companies you reach (ADR 0024): the social card and chips. */
export function fetchSocial(): Promise<Social> {
  return get<Social>("/portfolio/social");
}
