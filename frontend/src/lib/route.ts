/**
 * The page and its parameters live in the URL hash, so a page is linkable.
 * Pages (Cameron 2026-12-21, after ADR 0016, F, and ADR 0027): home, portfolio (what each holding
 * is made of), explore (breaking tech news, your news and filings in depth, what Reddit is talking
 * about, and a search for any company or fund) and settings (import, review), reached from the gear
 * in the app bar. The "why it moved" page was removed (Cameron, 2026-12-19); `#moved` falls back to
 * home like any unknown name. The older names still resolve, so old links keep working:
 * `holdings` and `exposure` open the portfolio, `news` scrolls Explore to its My news card,
 * `filings` to its Filings card, `review` opens the settings' review queue.
 */
export type Page = "home" | "portfolio" | "explore" | "settings";

export interface Route {
  page: Page;
  params: URLSearchParams;
}

const PAGES: readonly Page[] = ["home", "portfolio", "explore", "settings"];
const ALIASES: Record<string, Page> = {
  holdings: "portfolio",
  exposure: "portfolio",
  news: "explore",
  filings: "explore",
  review: "settings",
};

export function parseHash(hash: string): Route {
  const [name = "", query = ""] = hash.replace(/^#/, "").split("?", 2);
  const params = new URLSearchParams(query);
  if (name in ALIASES) {
    if (name === "review") params.set("section", "review");
    if (name === "filings") {
      params.set("tab", "filings");
      // Filings' time window has its own name now that Explore's cards share one page.
      const span = params.get("window");
      if (span) {
        params.delete("window");
        params.set("fwindow", span);
      }
    }
    if (name === "news") params.set("tab", params.get("tab") === "filings" ? "filings" : "mine");
    return { page: ALIASES[name] as Page, params };
  }
  const page = (PAGES as readonly string[]).includes(name) ? (name as Page) : "home";
  return { page, params };
}

/**
 * Explore's hash with some parameters changed and the rest kept: its cards share one page, so a
 * card changing its own filter must not drop another card's. `undefined` removes a parameter;
 * `tab` (which card to scroll to) is dropped, so a filter change does not scroll the page.
 */
export function exploreHash(current: URLSearchParams, changes: Record<string, string | undefined>): string {
  const next = new URLSearchParams(current);
  next.delete("tab");
  for (const [key, value] of Object.entries(changes)) {
    if (value) next.set(key, value);
    else next.delete(key);
  }
  const text = next.toString();
  return `#explore${text ? `?${text}` : ""}`;
}

export function hashFor(page: Page, params: Record<string, string | undefined> = {}): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value) query.set(key, value);
  }
  const text = query.toString();
  return `#${page}${text ? `?${text}` : ""}`;
}
