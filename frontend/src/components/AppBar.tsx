import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { fetchHealth } from "../api/client";
import { hashFor, type Page } from "../lib/route";

interface Props {
  page: Page;
  nav: readonly Page[];
  titles: Record<Page, readonly [string, string]>;
}

/**
 * The sticky bar across the top: the brand, the pages as one pill group, whether the server is
 * answering, the light/dark switch and the way in (Import). The look is the DeFi-inspired skin;
 * nothing here connects a wallet or moves money.
 */
export function AppBar({ page, nav, titles }: Props) {
  return (
    <header className="appbar">
      <a className="brand" href={hashFor("home")} aria-label="StockIQ home">
        <BrandMark />
        <span>StockIQ</span>
      </a>
      <nav className="pages" aria-label="Pages">
        {nav.map((p) => (
          <a key={p} href={hashFor(p)} aria-current={page === p ? "page" : undefined}>
            {titles[p][0]}
          </a>
        ))}
      </nav>
      <div className="appbar-tools">
        <StatusChip />
        <ThemeToggle />
        <a className="cta" href={hashFor("settings", { section: "import" })}>
          Import
        </a>
      </div>
    </header>
  );
}

/** A hexagon with three rising bars, filled with the accent gradient. */
function BrandMark() {
  return (
    <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
      <defs>
        <linearGradient id="brand-grad" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#2b6cff" />
          <stop offset="1" stopColor="#22d3ee" />
        </linearGradient>
      </defs>
      <path d="M13 1.5 23 7.25v11.5L13 24.5 3 18.75V7.25z" fill="url(#brand-grad)" />
      <rect x="8" y="13" width="2.6" height="5" rx="1" fill="#fff" />
      <rect x="11.7" y="10" width="2.6" height="8" rx="1" fill="#fff" />
      <rect x="15.4" y="7.5" width="2.6" height="10.5" rx="1" fill="#fff" />
    </svg>
  );
}

/** Whether the API answers, checked every 30 seconds. A dot plus words, never colour alone. */
function StatusChip() {
  const health = useQuery({
    queryKey: ["health"],
    queryFn: fetchHealth,
    refetchInterval: 30_000,
    retry: 0,
  });
  const state = health.isPending ? "checking" : health.isError ? "offline" : "online";
  const words = { checking: "Checking", offline: "Server offline", online: "Server online" }[state];
  return (
    <span className={`status-chip ${state}`} role="status" title="Your own server, on this machine">
      <span className="status-dot" aria-hidden="true" />
      <span>{words}</span>
    </span>
  );
}

type Theme = "dark" | "light";
const THEME_KEY = "stockiq-theme";

function currentTheme(): Theme {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

/** Dark is the default look; the choice is remembered in this browser only. */
function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>(currentTheme);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      window.localStorage.setItem(THEME_KEY, theme);
    } catch {
      // private mode or blocked storage: the switch still works for this visit
    }
  }, [theme]);
  const next: Theme = theme === "dark" ? "light" : "dark";
  return (
    <button
      type="button"
      className="theme-toggle"
      onClick={() => setTheme(next)}
      aria-label={`Switch to the ${next} theme`}
      title={`Switch to the ${next} theme`}
    >
      <span aria-hidden="true">{theme === "dark" ? "☀" : "☾"}</span>
    </button>
  );
}
