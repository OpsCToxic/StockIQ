/**
 * The page and its parameters live in the URL hash, so a page is linkable.
 * Pages (ADR 0016, F): home, holdings, news, filings and settings (import, review). The "why it
 * moved" page was removed (Cameron, 2026-12-19); `#moved` falls back to home like any unknown name.
 * The older names `exposure` and `review` still resolve, so old links keep working.
 */
export type Page = "home" | "holdings" | "news" | "filings" | "settings";

export interface Route {
  page: Page;
  params: URLSearchParams;
}

const PAGES: readonly Page[] = ["home", "holdings", "news", "filings", "settings"];
const ALIASES: Record<string, Page> = { exposure: "holdings", review: "settings" };

export function parseHash(hash: string): Route {
  const [name = "", query = ""] = hash.replace(/^#/, "").split("?", 2);
  const params = new URLSearchParams(query);
  if (name in ALIASES) {
    if (name === "review") params.set("section", "review");
    return { page: ALIASES[name] as Page, params };
  }
  const page = (PAGES as readonly string[]).includes(name) ? (name as Page) : "home";
  return { page, params };
}

export function hashFor(page: Page, params: Record<string, string | undefined> = {}): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value) query.set(key, value);
  }
  const text = query.toString();
  return `#${page}${text ? `?${text}` : ""}`;
}
