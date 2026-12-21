import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { lookUp } from "../api/client";
import type { SearchHit } from "../api/types";
import { useOpenCompany } from "../lib/openCompany";
import { TokenAvatar } from "./Visuals";

const DEBOUNCE_MS = 200;

/**
 * Look up any company or fund by ticker or name (Explore, ADR 0027); choosing one opens the company
 * sheet. A combobox: arrows move through the results, Enter opens one, Escape closes the list.
 */
export function Search() {
  const openCompany = useOpenCompany();
  const listId = useId();
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(text.trim()), DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [text]);
  const hits = useQuery({
    queryKey: ["search", query],
    queryFn: () => lookUp(query),
    enabled: query.length > 0,
    placeholderData: (previous) => previous,
  });
  const results: SearchHit[] = query ? (hits.data ?? []) : [];
  useEffect(() => setActive(0), [query]);
  useEffect(() => {
    const close = (e: PointerEvent) => {
      if (!box.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, []);

  const choose = (hit: SearchHit) => {
    openCompany(hit.id);
    setOpen(false);
    setText("");
  };
  const shown = open && query.length > 0;

  return (
    <div className="search" ref={box}>
      <input
        type="search"
        role="combobox"
        aria-label="Look up a company or fund"
        aria-expanded={shown}
        aria-controls={listId}
        aria-activedescendant={shown && results[active] ? `${listId}-${results[active].id}` : undefined}
        aria-autocomplete="list"
        placeholder="Look up a company or fund"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") {
            e.preventDefault();
            setActive((a) => Math.min(a + 1, results.length - 1));
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setActive((a) => Math.max(a - 1, 0));
          } else if (e.key === "Enter" && results[active]) {
            e.preventDefault();
            choose(results[active]);
          } else if (e.key === "Escape") {
            setOpen(false);
          }
        }}
      />
      {shown && (
        <ul className="search-results" id={listId} role="listbox" aria-label="Companies and funds">
          {results.length === 0 && (
            <li className="muted search-empty">{hits.isFetching ? "Looking…" : "Nothing found"}</li>
          )}
          {results.map((hit, i) => (
            <li
              key={hit.id}
              id={`${listId}-${hit.id}`}
              role="option"
              aria-selected={i === active}
              className={i === active ? "active" : undefined}
              onPointerEnter={() => setActive(i)}
              onPointerDown={(e) => {
                e.preventDefault(); // keep focus in the input until the sheet opens
                choose(hit);
              }}
            >
              <TokenAvatar symbol={hit.ticker ?? hit.name} size={22} />
              <b>{hit.ticker ?? "—"}</b>
              <span className="search-name">{hit.name}</span>
              {hit.kind === "fund" && <span className="chip">Fund</span>}
              {hit.yours && <span className="chip yours-chip">Yours</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
