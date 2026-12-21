import { useEffect, useRef, useState, type CSSProperties } from "react";

/**
 * Small shared visuals for the DeFi-style skin: a monogram token badge, a spark line, a tone split
 * bar, skeleton shimmer and a number that counts and flashes when it changes. None of them carries
 * meaning by colour alone: each has text beside it or an accessible label.
 */

/** A stable hue per name, so a ticker keeps its colour everywhere it appears. */
export function hueFor(name: string): number {
  let h = 0x811c9dc5; // FNV-1a, so similar names still land far apart on the colour wheel
  for (const ch of name.toLowerCase()) {
    h ^= ch.charCodeAt(0);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0) % 360;
}

/** A round badge with the ticker's first letters on a colour of its own, like a token icon. */
export function TokenAvatar({ symbol, size = 26 }: { symbol: string; size?: number }) {
  const letters = symbol.replace(/[^A-Za-z0-9]/g, "").slice(0, size < 20 ? 1 : 2) || "?";
  const style = {
    "--tok-hue": hueFor(symbol),
    width: size,
    height: size,
    fontSize: Math.max(8, size * (letters.length > 1 ? 0.4 : 0.52)),
  } as CSSProperties;
  return (
    <span className="token" style={style} aria-hidden="true">
      {letters.toUpperCase()}
    </span>
  );
}

/**
 * A spark line of `values`, oldest first. The last point is marked. Colour follows the direction
 * from the first value to the last unless `tone` is given; `area` fills under the line.
 */
export function Sparkline(props: {
  values: number[];
  width?: number;
  height?: number;
  area?: boolean;
  tone?: "accent" | "gain" | "loss" | "auto";
  label: string;
}) {
  const { values, width = 80, height = 24, area = false, tone = "auto", label } = props;
  const gid = useRef(`spark-${Math.random().toString(36).slice(2, 9)}`).current;
  if (values.length < 2) return <span className="spark spark-empty" style={{ width, height }} aria-label={label} />;
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = hi - lo || 1;
  const pad = 2.5;
  const x = (i: number) => pad + (i / (values.length - 1)) * (width - pad * 2);
  const y = (v: number) => height - pad - ((v - lo) / span) * (height - pad * 2);
  const points = values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const first = values[0] ?? 0;
  const final = values[values.length - 1] ?? 0;
  const dir = tone === "auto" ? (final >= first ? "gain" : "loss") : tone;
  const last = values.length - 1;
  return (
    <svg className={`spark spark-${dir}`} width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={label}>
      {area && (
        <>
          <defs>
            <linearGradient id={gid} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor="currentColor" stopOpacity="0.32" />
              <stop offset="1" stopColor="currentColor" stopOpacity="0" />
            </linearGradient>
          </defs>
          <polygon points={`${x(0)},${height} ${points} ${x(last)},${height}`} fill={`url(#${gid})`} />
        </>
      )}
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" strokeLinecap="round" />
      <circle cx={x(last)} cy={y(final)} r="2.4" fill="currentColor" className="spark-dot" />
    </svg>
  );
}

/**
 * Tone as a pressure bar: positive, neutral and negative shares of the labelled posts. Hatched
 * (and labelled so) until there are enough labels to show.
 */
export function ToneBar(props: { tone: Record<string, number>; shown: boolean; width?: number; minimum?: number }) {
  const { tone, shown, width = 44, minimum } = props;
  const pos = tone.positive ?? 0;
  const neu = tone.neutral ?? 0;
  const neg = tone.negative ?? 0;
  const total = pos + neu + neg;
  if (!shown || total === 0) {
    const why = minimum ? `Tone shows from ${minimum} labelled posts; ${total} so far` : "Tone not shown yet";
    return <span className="tonebar tonebar-none" style={{ width }} role="img" aria-label={why} title={why} />;
  }
  const words = `Tone: ${pos} positive, ${neu} neutral, ${neg} negative (FinBERT, unverified)`;
  return (
    <span className="tonebar" style={{ width }} role="img" aria-label={words} title={words}>
      <span className="tb-pos" style={{ flexGrow: pos }} />
      <span className="tb-neu" style={{ flexGrow: neu }} />
      <span className="tb-neg" style={{ flexGrow: neg }} />
    </span>
  );
}

/** Shimmering placeholder lines while a card loads. */
export function Skeleton({ lines = 4, label = "Loading" }: { lines?: number; label?: string }) {
  return (
    <div className="skeleton" role="status" aria-label={label}>
      {Array.from({ length: lines }, (_, i) => (
        <span key={i} className="sk-line" style={{ width: `${92 - ((i * 17) % 38)}%` }} />
      ))}
    </div>
  );
}

const reduceMotion = () =>
  typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

/**
 * A number that counts from its last value to the new one and flashes cyan or coral as it moves.
 * `countUp` makes the first appearance count up from zero. The text is always the final value for
 * screen readers.
 */
export function AnimatedNumber(props: {
  value: number;
  format: (n: number) => string;
  countUp?: boolean;
  className?: string;
}) {
  const { value, format, countUp = false, className } = props;
  const [shown, setShown] = useState(countUp && !reduceMotion() ? 0 : value);
  const [flash, setFlash] = useState<"" | "flash-up" | "flash-down">("");
  const from = useRef(countUp ? 0 : value);
  const first = useRef(true);
  useEffect(() => {
    const start = from.current;
    from.current = value;
    if (!first.current && value !== start) setFlash(value > start ? "flash-up" : "flash-down");
    const wasFirst = first.current;
    first.current = false;
    if (reduceMotion() || start === value || (wasFirst && !countUp)) {
      setShown(value);
      return;
    }
    const began = performance.now();
    const duration = wasFirst ? 900 : 600;
    let frame = 0;
    const step = (t: number) => {
      const k = Math.min(1, (t - began) / duration);
      const eased = 1 - (1 - k) ** 3;
      setShown(start + (value - start) * eased);
      if (k < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [value, countUp]);
  useEffect(() => {
    if (!flash) return;
    const timer = window.setTimeout(() => setFlash(""), 1400);
    return () => window.clearTimeout(timer);
  }, [flash]);
  return (
    <span className={[className, "anum", flash].filter(Boolean).join(" ")}>
      <span aria-hidden="true">{format(shown)}</span>
      <span className="visually-hidden">{format(value)}</span>
    </span>
  );
}
