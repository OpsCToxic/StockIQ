import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { fetchHoldings, isNotFound } from "../api/client";
import { hashFor, type Page } from "../lib/route";

interface Props {
  page: Page;
  nav: readonly Page[];
  titles: Record<Page, string>;
}

/**
 * The sticky bar across the top: the brand, the four everyday pages as one pill group, the
 * light/dark switch and a gear for Settings (Cameron 2026-12-21). Import is a button here only
 * until there are holdings; after that it lives in Settings. The look is the DeFi-inspired skin;
 * nothing here connects a wallet or moves money.
 */
export function AppBar({ page, nav, titles }: Props) {
  // The same query as Home's portfolio card, so this costs nothing extra once Home has loaded.
  const holdings = useQuery({ queryKey: ["holdings"], queryFn: () => fetchHoldings() });
  const empty = holdings.isError && isNotFound(holdings.error);
  return (
    <header className="appbar">
      <a className="brand" href={hashFor("home")} aria-label="StockPad home">
        <BrandMark />
        <span>StockPad</span>
      </a>
      <nav className="pages" aria-label="Pages">
        {nav.map((p) => (
          <a key={p} href={hashFor(p)} aria-current={page === p ? "page" : undefined}>
            {titles[p]}
          </a>
        ))}
      </nav>
      <div className="appbar-tools">
        <ThemeToggle />
        <a
          className="icon-button"
          href={hashFor("settings")}
          aria-label="Settings"
          title="Settings: import, matches to check, about"
          aria-current={page === "settings" ? "page" : undefined}
        >
          <GearIcon />
        </a>
        {empty && (
          <a className="cta" href={hashFor("settings", { section: "import" })}>
            Import
          </a>
        )}
      </div>
    </header>
  );
}

function GearIcon() {
  return (
    <svg width="17" height="17" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" />
    </svg>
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
