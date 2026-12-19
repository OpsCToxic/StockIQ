import { useCallback, useEffect, useState } from "react";
import { acceptReview, fetchReview, rejectReview, searchEntities } from "../api/client";
import type { EntityHit, ReviewItem, ReviewQueue as Queue } from "../api/types";
import { num, percent } from "../lib/format";

type Load =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ok"; queue: Queue };

const IDENTIFIERS = ["cusip", "isin", "figi", "lei", "ticker"] as const;

/**
 * The matches the resolver was not sure about. Each decision is saved as a curated alias, so the
 * same mention resolves correctly the next time a filing is parsed.
 */
export function ReviewQueue() {
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [saved, setSaved] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(() => {
    fetchReview()
      .then((queue) => setLoad({ status: "ok", queue }))
      .catch((e: unknown) => setLoad({ status: "error", message: e instanceof Error ? e.message : String(e) }));
  }, []);
  useEffect(reload, [reload]);

  // Take the item off the list straight away; the server decides, and a failure puts it back.
  const decide = async (item: ReviewItem, label: string, action: () => Promise<void>) => {
    setError(null);
    try {
      await action();
      setSaved(label);
      setLoad((prev) =>
        prev.status === "ok"
          ? {
              status: "ok",
              queue: {
                pending_total: prev.queue.pending_total - 1,
                items: prev.queue.items.filter((i) => i.id !== item.id),
              },
            }
          : prev,
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      reload();
    }
  };

  if (load.status === "loading") return <p className="muted">Loading…</p>;
  if (load.status === "error") {
    return (
      <p className="error" role="alert">
        {load.message}
      </p>
    );
  }
  const { queue } = load;

  return (
    <section className="card review" aria-labelledby="review-h">
      <h2 id="review-h">Matches to check</h2>
      <p className="lead">
        The resolver linked these names to a company but was not sure. Accept the right one, search
        for another, or say none of them fits. A wrong match would put the wrong company into your
        exposure, so when in doubt, choose none. A decision applies the next time the fund's filing
        is parsed.
      </p>
      <p className="muted" aria-live="polite">
        {queue.pending_total === 0 ? "Nothing waiting." : `${queue.pending_total} waiting.`}
        {saved && ` Saved: ${saved}.`}
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <ol className="review-list">
        {queue.items.map((item) => (
          <ItemCard key={item.id} item={item} decide={decide} />
        ))}
      </ol>
    </section>
  );
}

function ItemCard(props: {
  item: ReviewItem;
  decide: (item: ReviewItem, label: string, action: () => Promise<void>) => Promise<void>;
}) {
  const { item, decide } = props;
  const [busy, setBusy] = useState(false);
  const mention = item.mention as Record<string, string | undefined>;
  const name = mention.name ?? item.source_ref;
  const others = item.candidates.filter((c) => c.entity_id !== item.proposed_entity_id);

  const accept = (entityId: number, entityName: string) => {
    setBusy(true);
    void decide(item, `${name} is ${entityName}`, () => acceptReview(item.id, entityId)).finally(() => setBusy(false));
  };
  const reject = () => {
    setBusy(true);
    void decide(item, `${name} left unmatched`, () => rejectReview(item.id)).finally(() => setBusy(false));
  };

  return (
    <li className="review-item">
      <div className="review-mention">
        <h3>{name}</h3>
        <p className="muted">
          {IDENTIFIERS.filter((k) => mention[k]).map((k) => `${k.toUpperCase()} ${mention[k]}`).join(" · ")}
        </p>
        <p className="muted">
          Matched by {item.method.replace("_", " ")}, {percent(num(item.confidence), 0)} sure
        </p>
      </div>
      <div className="review-choices">
        {item.proposed_entity_id != null && item.proposed && (
          <Choice
            label={item.proposed}
            note="the resolver's pick"
            primary
            busy={busy}
            onUse={() => accept(item.proposed_entity_id as number, item.proposed as string)}
          />
        )}
        {others.map((c) => (
          <Choice
            key={c.entity_id}
            label={c.name}
            note={`${percent(num(c.score), 0)} similar`}
            busy={busy}
            onUse={() => accept(c.entity_id, c.name)}
          />
        ))}
        <Search busy={busy} onUse={accept} />
        <button type="button" className="none" disabled={busy} onClick={reject}>
          None of these
        </button>
      </div>
    </li>
  );
}

export function Choice(props: { label: string; note: string; primary?: boolean; busy: boolean; onUse: () => void }) {
  return (
    <div className="choice">
      <span>
        <b>{props.label}</b> <span className="muted">{props.note}</span>
      </span>
      <button
        type="button"
        className={props.primary ? "use primary" : "use"}
        disabled={props.busy}
        onClick={props.onUse}
        aria-label={`Use ${props.label}`}
      >
        {props.primary ? "Accept" : "Use this"}
      </button>
    </div>
  );
}

export function Search(props: { busy: boolean; onUse: (entityId: number, name: string) => void }) {
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<EntityHit[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);

  const run = (e: React.FormEvent) => {
    e.preventDefault();
    if (query.trim().length < 2) return;
    setFailed(null);
    searchEntities(query.trim())
      .then(setHits)
      .catch((err: unknown) => setFailed(err instanceof Error ? err.message : String(err)));
  };

  return (
    <div className="choice-search">
      <form onSubmit={run} role="search">
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search for another company"
          aria-label="Search for another company"
        />
        <button type="submit" disabled={query.trim().length < 2}>
          Search
        </button>
      </form>
      {failed && <p className="error">{failed}</p>}
      {hits && hits.length === 0 && <p className="muted">No company found.</p>}
      {hits?.map((h) => (
        <Choice
          key={h.entity_id}
          label={h.name}
          note={`${h.cik ? `CIK ${h.cik} · ` : ""}${percent(h.similarity, 0)} similar`}
          busy={props.busy}
          onUse={() => props.onUse(h.entity_id, h.name)}
        />
      ))}
    </div>
  );
}
