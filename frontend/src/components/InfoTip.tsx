import { useEffect, useRef, type ReactNode } from "react";

/**
 * A small ⓘ beside a heading that opens the explanation a page used to print under its title, so
 * every page starts with its content (Cameron 2026-12-21). A <details>, so it works by keyboard and
 * touch; it closes on Escape or a click elsewhere.
 */
export function InfoTip({ label = "About this", children }: { label?: string; children: ReactNode }) {
  const ref = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const close = (e: Event) => {
      const el = ref.current;
      if (!el?.open) return;
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !el.contains(e.target as Node)) {
        el.open = false;
      }
    };
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", close);
    };
  }, []);
  return (
    <details className="info-tip" ref={ref}>
      <summary aria-label={label} title={label}>
        <span aria-hidden="true">i</span>
      </summary>
      <div className="info-pop" role="note">
        {children}
      </div>
    </details>
  );
}
