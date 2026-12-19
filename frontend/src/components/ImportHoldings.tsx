import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  acceptReview,
  fetchImportStatus,
  fetchLatestImport,
  importHoldings,
  rerunImport,
} from "../api/client";
import type { ImportJob, ImportResponse, Unresolved } from "../api/types";
import { money } from "../lib/format";
import { Choice, Search } from "./ReviewQueue";

type Format = "etrade_csv" | "rows";
const POLL_MS = 3000;

/**
 * The way in (ADR 0016, H): paste or upload positions, the API stores the file raw and runs the
 * import with its all-or-nothing checks, then the follow-up runs fill in fund holdings, prices
 * and filings. A symbol the resolver cannot place is fixed here and the import tried again.
 */
export function ImportHoldings() {
  const queryClient = useQueryClient();
  const [format, setFormat] = useState<Format>("rows");
  const [content, setContent] = useState("");
  const [account, setAccount] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [result, setResult] = useState<ImportResponse | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);

  // After a reload, show the newest run so progress is not lost from view.
  const latest = useQuery({ queryKey: ["import-latest"], queryFn: fetchLatestImport });
  useEffect(() => {
    if (jobId == null && latest.data) setJobId(latest.data.id);
  }, [latest.data, jobId]);

  const run = useMutation({
    mutationFn: () =>
      importHoldings({
        format,
        content,
        account_name: account.trim() || null,
        as_of: null,
        run_pipeline: true,
      }),
    onSuccess: (r) => {
      setResult(r);
      if (r.status === "imported") {
        setJobId(r.import_id ?? null);
        // Everything downstream changes with the holdings.
        void queryClient.invalidateQueries({ queryKey: ["holdings"] });
        void queryClient.invalidateQueries({ queryKey: ["exposure"] });
        void queryClient.invalidateQueries({ queryKey: ["feed"] });
        void queryClient.invalidateQueries({ queryKey: ["import-latest"] });
      }
    },
  });

  const onFile = (file: File | undefined) => {
    if (!file) return;
    setFileName(file.name);
    void file.text().then((text) => {
      setContent(text);
      if (/^Symbol,Last Price/m.test(text) || /Generated at /.test(text)) setFormat("etrade_csv");
    });
  };

  return (
    <section className="card import" aria-labelledby="import-h">
      <h2 id="import-h">Import your holdings</h2>
      <p className="lead">
        Two ways in. Paste a plain list, one position per line, like <code>AAPL,10</code> (a third
        column is the value, and a <code>CASH</code> line is your cash). Or upload the positions
        export from E*TRADE (Portfolio › Download). Nothing is written if a symbol cannot be matched
        or the file does not add up; you fix it here and try again.
      </p>
      <form
        className="import-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (content.trim()) run.mutate();
        }}
      >
        <div className="lens" role="tablist" aria-label="Format">
          <button type="button" role="tab" aria-selected={format === "rows"} onClick={() => setFormat("rows")}>
            Ticker and quantity rows
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={format === "etrade_csv"}
            onClick={() => setFormat("etrade_csv")}
          >
            E*TRADE export
          </button>
        </div>
        <label className="field">
          <span>
            {format === "rows" ? "Positions, one per line" : "The export file's contents"}
            {fileName && <span className="muted"> · {fileName}</span>}
          </span>
          <textarea
            value={content}
            onChange={(e) => setContent(e.target.value)}
            rows={8}
            spellCheck={false}
            placeholder={format === "rows" ? "AAPL,10\nVOO,3,1800\nCASH,100" : "Symbol,Last Price $,...\n..."}
            aria-label="Positions"
          />
        </label>
        <div className="field-row">
          <label className="field">
            <span>Or choose a file</span>
            <input type="file" accept=".csv,.txt,text/csv,text/plain" onChange={(e) => onFile(e.target.files?.[0])} />
          </label>
          <label className="field">
            <span>Account name (optional)</span>
            <input
              type="text"
              value={account}
              onChange={(e) => setAccount(e.target.value)}
              placeholder={format === "rows" ? "Imported positions" : "From the file"}
              maxLength={120}
            />
          </label>
        </div>
        <p>
          <button type="submit" className="primary-action" disabled={run.isPending || !content.trim()}>
            {run.isPending ? "Importing…" : "Import"}
          </button>{" "}
          <span className="muted">
            Rows without a value are priced at the newest close already loaded. Prices come from
            the follow-up runs, so a brand-new setup should give each row a value.
          </span>
        </p>
      </form>

      {run.isError && (
        <p className="error" role="alert">
          {run.error.message}
        </p>
      )}
      {result && <Result result={result} onFixed={() => run.mutate()} fixing={run.isPending} />}
      {jobId != null && <Progress jobId={jobId} />}
    </section>
  );
}

function Result({ result, onFixed, fixing }: { result: ImportResponse; onFixed: () => void; fixing: boolean }) {
  if (result.status === "imported") {
    return (
      <div className="import-result ok" role="status">
        <p>
          <b>{result.message}</b>
          {result.total_value != null && <> Total {money(result.total_value)}.</>}
          {result.as_of && <span className="muted"> As of {result.as_of.slice(0, 16).replace("T", " ")} UTC.</span>}
        </p>
        {Object.keys(result.priced_from_closes).length > 0 && (
          <p className="muted">
            Valued at a stored close:{" "}
            {Object.entries(result.priced_from_closes)
              .map(([symbol, ts]) => `${symbol} (${ts.slice(0, 10)})`)
              .join(", ")}
            .
          </p>
        )}
        <p className="muted">
          <a href="#home">Go to Home ›</a>
        </p>
      </div>
    );
  }
  if (result.status === "unresolved") {
    return (
      <div className="import-result warn" role="alert">
        <p>
          <b>{result.message}</b>
        </p>
        <ol className="fix-list">
          {result.unresolved.map((u) => (
            <FixSymbol key={u.symbol} item={u} />
          ))}
        </ol>
        <p>
          <button type="button" className="primary-action" onClick={onFixed} disabled={fixing}>
            {fixing ? "Importing…" : "Import again"}
          </button>
        </p>
      </div>
    );
  }
  return (
    <p className="error" role="alert">
      {result.message}
    </p>
  );
}

function FixSymbol({ item }: { item: Unresolved }) {
  const [done, setDone] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const use = (entityId: number, name: string) => {
    if (item.review_id == null) return;
    setBusy(true);
    acceptReview(item.review_id, entityId)
      .then(() => setDone(name))
      .catch((e: unknown) => setFailed(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };
  return (
    <li className="fix-item">
      <h3>
        {item.symbol} <span className="muted">not matched ({item.method.replace(/_/g, " ")})</span>
      </h3>
      {done ? (
        <p role="status">
          Saved: {item.symbol} is <b>{done}</b>. Import again to load it.
        </p>
      ) : (
        <div className="review-choices">
          {item.candidates.map((c) => (
            <Choice
              key={c.entity_id}
              label={c.name ?? ""}
              note={`${Math.round(Number(c.score) * 100)}% similar`}
              busy={busy}
              onUse={() => use(Number(c.entity_id), c.name ?? "")}
            />
          ))}
          <Search busy={busy} onUse={use} />
        </div>
      )}
      {failed && <p className="error">{failed}</p>}
    </li>
  );
}

const STATUS_WORDS: Record<string, string> = {
  pending: "waiting",
  running: "running",
  done: "done",
  skipped: "skipped",
  failed: "failed",
};

function Progress({ jobId }: { jobId: number }) {
  const job = useQuery({
    queryKey: ["import-job", jobId],
    queryFn: () => fetchImportStatus(jobId),
    refetchInterval: (q) => (q.state.data && q.state.data.status === "done" ? false : POLL_MS),
  });
  const rerun = useMutation({ mutationFn: () => rerunImport(jobId), onSuccess: () => job.refetch() });
  if (job.isError) return <p className="muted">{job.error.message}</p>;
  const data: ImportJob | undefined = job.data;
  if (!data) return null;
  return (
    <div className="progress">
      <h3>
        Follow-up runs <span className="muted">{data.status}</span>
      </h3>
      <ol className="steps">
        {data.steps.map((s) => (
          <li key={s.key} className={`step ${s.status}`}>
            <span className="step-dot" aria-hidden="true" />
            <span>
              <b>{s.label}</b> <span className="muted">· {STATUS_WORDS[s.status] ?? s.status}</span>
              {s.detail && <span className="step-detail muted">{s.detail}</span>}
            </span>
          </li>
        ))}
      </ol>
      <p className="muted">
        A skipped step means its source needs a key or user agent in the server's settings (SEC
        needs a contact address, Massive an API key). Every step can be run again safely.{" "}
        {data.status === "done" && (
          <button type="button" className="link" onClick={() => rerun.mutate()} disabled={rerun.isPending}>
            Run again
          </button>
        )}
      </p>
    </div>
  );
}
