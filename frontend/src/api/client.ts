import type {
  AccountChoice,
  Breaking,
  Company,
  EntityHit,
  EvidenceResponse,
  ExposureResponse,
  Feed,
  Filings,
  HoldingsResponse,
  ImportJob,
  ImportRequest,
  ImportResponse,
  MarketTape,
  MoverWindow,
  Movers,
  PostTone,
  Posts,
  ReviewQueue,
  SearchHit,
  Trending,
  TrendingWindow,
  Upcoming,
  YearSummary,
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
 * ranking) or "newest"; the server sorts before it applies `limit`. Pass the previous page's
 * `next_cursor` as `cursor` (same holding and sort) for the next page; the cursor carries the window.
 */
export function fetchFeed(
  since?: string,
  holding?: string,
  sort?: "impact" | "newest",
  limit?: number,
  cursor?: string,
  perCompany?: number,
): Promise<Feed> {
  const query = new URLSearchParams();
  if (since) query.set("since", since);
  if (holding) query.set("holding", holding);
  if (sort) query.set("sort", sort);
  if (limit) query.set("limit", String(limit));
  if (cursor) query.set("cursor", cursor);
  if (perCompany) query.set("per_company", String(perCompany));
  const text = query.toString();
  return get<Feed>(`/feed${text ? `?${text}` : ""}`);
}

/**
 * Explore's breaking news (ADR 0027): newest first, any sizeable company, held or not, in one
 * sector (a key the response's `sectors` lists) or all. Pass the previous page's `next_cursor` as
 * `cursor` (with the same sector) for the next page; it carries the window.
 */
export function fetchBreaking(
  since?: string,
  limit?: number,
  cursor?: string,
  sector?: string,
): Promise<Breaking> {
  const query = new URLSearchParams();
  if (since) query.set("since", since);
  if (limit) query.set("limit", String(limit));
  if (cursor) query.set("cursor", cursor);
  if (sector) query.set("sector", sector);
  const text = query.toString();
  return get<Breaking>(`/news/breaking${text ? `?${text}` : ""}`);
}

/** Companies and funds by ticker or name, for the company sheet (Explore's search box). */
export function lookUp(q: string): Promise<SearchHit[]> {
  return get<SearchHit[]>(`/search?q=${encodeURIComponent(q)}`);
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
  onCalendar?: () => void,
): () => void {
  const source = new EventSource(`${BASE}/feed/stream`);
  source.addEventListener("ready", () => onStatus(true));
  source.addEventListener("news", () => onNews());
  if (onPrices) source.addEventListener("prices", () => onPrices());
  if (onFilings) source.addEventListener("filings", () => onFilings());
  if (onSocial) source.addEventListener("social", () => onSocial());
  if (onCalendar) source.addEventListener("calendar", () => onCalendar());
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

/** Every company the subreddits talk about in the latest day or week of data (ADR 0024). */
export function fetchTrending(window: TrendingWindow): Promise<Trending> {
  return get<Trending>(`/social/trending?window=${window}`);
}

/** What's coming (ADR 0025): your companies' expected earnings and market-wide dates. */
export function fetchUpcoming(days = 30): Promise<Upcoming> {
  return get<Upcoming>(`/portfolio/upcoming?days=${days}`);
}

/** The general market for the ticker tape: index funds and the largest US companies. */
export function fetchMarketTape(): Promise<MarketTape> {
  return get<MarketTape>("/market/tape");
}

/** One company at a glance: price, how you reach it, Reddit, news, filings, earnings. */
export function fetchCompany(companyId: number): Promise<Company> {
  return get<Company>(`/companies/${companyId}`);
}

/** One company's Reddit posts in the latest week of data, newest first, a page at a time. */
export function fetchPosts(companyId: number, tone?: PostTone, cursor?: string): Promise<Posts> {
  const q = new URLSearchParams({ company: String(companyId), limit: "30" });
  if (tone) q.set("tone", tone);
  if (cursor) q.set("cursor", cursor);
  return get<Posts>(`/social/posts?${q}`);
}

/** A year of money per account: put in, earned, realized and unrealized gains (ADR 0028). */
export function fetchYear(year?: number, asOf?: string): Promise<YearSummary> {
  const query = new URLSearchParams();
  if (year) query.set("year", String(year));
  if (asOf) query.set("as_of", asOf);
  const text = query.toString();
  return get<YearSummary>(`/portfolio/year${text ? `?${text}` : ""}`);
}

/** The accounts that count now, to choose which one an import belongs to. */
export function fetchAccounts(): Promise<AccountChoice[]> {
  return get<AccountChoice[]>("/accounts");
}

/** The market's biggest gains and losses over the last day, week or month of daily closes. */
export function fetchMovers(window: MoverWindow = "day"): Promise<Movers> {
  return get<Movers>(`/market/movers?window=${window}`);
}
