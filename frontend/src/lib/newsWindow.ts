/** The News page's time window, as it appears in the URL. */
export type NewsWindow = "today" | "3d" | "7d" | "30d";

/**
 * The short windows are read newest first. A month newest first is about 2,700 stories, more than
 * anyone reads, so the 30-day window shows the month's top stories by impact instead.
 */
export const WINDOWS: readonly {
  key: NewsWindow;
  label: string;
  heading: string;
  sort: "newest" | "impact";
}[] = [
  { key: "today", label: "Today", heading: "News Today", sort: "newest" },
  { key: "3d", label: "3 days", heading: "News, last 3 days", sort: "newest" },
  { key: "7d", label: "7 days", heading: "News, last 7 days", sort: "newest" },
  { key: "30d", label: "Top this month", heading: "Top stories, last 30 days", sort: "impact" },
];

const DAYS: Record<Exclude<NewsWindow, "today">, number> = { "3d": 3, "7d": 7, "30d": 30 };

export function parseWindow(value: string | null): NewsWindow {
  return WINDOWS.some((w) => w.key === value) ? (value as NewsWindow) : "today";
}

/** When the window starts: local midnight for Today, otherwise that many days back from now. */
export function sinceFor(window: NewsWindow, now: Date = new Date()): string {
  if (window === "today") {
    const midnight = new Date(now);
    midnight.setHours(0, 0, 0, 0);
    return midnight.toISOString();
  }
  return new Date(now.getTime() - DAYS[window] * 24 * 60 * 60 * 1000).toISOString();
}

export function headingFor(window: NewsWindow): string {
  return WINDOWS.find((w) => w.key === window)?.heading ?? "News Today";
}

/** The top stories keep at most this many per company, so one big holding cannot fill them. */
export const TOP_PER_COMPANY = 3;

/** How a window is ordered: newest first, or the month's top stories by impact. */
export function sortFor(window: NewsWindow): "newest" | "impact" {
  return WINDOWS.find((w) => w.key === window)?.sort ?? "newest";
}
