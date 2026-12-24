import { type FormEvent, useEffect, useState } from "react";
import { api } from "../api";
import { Badge, Empty, ErrorBox, Loading, Section } from "../components/ui";
import { useLoad } from "../hooks";
import { href } from "../router";
import type { RunComparison } from "../types";

function fmt(value: number | null, metric: string): string {
  if (value === null) return "n/a";
  return metric.endsWith("_ms") ? `${Math.round(value)} ms` : metric.includes("rate") ? `${(value * 100).toFixed(1)}%` : value.toFixed(6);
}

function ComparisonResult({ c }: { c: RunComparison }) {
  return (
    <>
      <p>{c.compared_cases} case(s) compared on the <strong>{c.side}</strong> side ·{" "}
        <a href={href("runs", c.baseline_run_id)}>baseline</a> → <a href={href("runs", c.candidate_run_id)}>candidate</a></p>
      {c.notes.length ? <ul className="warnings">{c.notes.map((n, i) => <li key={i}>{n}</li>)}</ul> : null}
      <div className="grid-2">
        <div>
          <h3>Regressions ({c.regressions.length})</h3>
          {c.regressions.length === 0 ? <Empty>None observed.</Empty> : (
            <ul>{c.regressions.map((r, i) => <li key={i}><span className="mono">{r.case_id}</span>{r.critical ? " *" : ""} <Badge kind="sev-blocking">{r.kind}</Badge> {r.detail}</li>)}</ul>
          )}
        </div>
        <div>
          <h3>Improvements ({c.improvements.length})</h3>
          {c.improvements.length === 0 ? <Empty>None observed.</Empty> : (
            <ul>{c.improvements.map((r, i) => <li key={i}><span className="mono">{r.case_id}</span> <Badge kind="ready-ready">{r.kind}</Badge> {r.detail}</li>)}</ul>
          )}
        </div>
      </div>
      <p className="muted small">{c.unchanged} unchanged · {c.inconclusive.length} inconclusive</p>
      <table>
        <thead><tr><th>Metric</th><th>Baseline</th><th>Candidate</th><th>Finding</th></tr></thead>
        <tbody>{c.metrics.map((m) => (
          <tr key={m.metric}><td className="mono">{m.metric}</td><td>{fmt(m.baseline, m.metric)}</td><td>{fmt(m.candidate, m.metric)}</td>
            <td><Badge kind={`change-${m.classification}`}>{m.classification.replace("_", " ")}</Badge> {m.note ? <span className="small muted">{m.note}</span> : null}</td></tr>
        ))}</tbody>
      </table>
      <p className="small muted">{c.disclaimer}</p>
    </>
  );
}

/** E. Regression explorer: compare any two sealed runs of the project. */
export function Compare({ project, id }: { project: string; id?: string }) {
  const runs = useLoad(() => api.runs(project), [project]);
  const sealed = (runs.data?.items ?? []).filter((r) => r.sealed);
  const [baseline, setBaseline] = useState("");
  const [candidate, setCandidate] = useState("");
  const [side, setSide] = useState("target");
  const [allowChange, setAllowChange] = useState(false);
  const [comparisonId, setComparisonId] = useState<string | undefined>(id);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const result = useLoad(async () => (comparisonId ? api.comparison(project, comparisonId) : null), [project, comparisonId]);

  useEffect(() => {
    if (sealed.length >= 2 && !baseline && !candidate) {
      setCandidate(sealed[0]!.run_id);
      setBaseline(sealed[1]!.run_id);
    }
  }, [sealed, baseline, candidate]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      let r = await api.compare(project, baseline, candidate, side, allowChange);
      for (let i = 0; i < 30 && !r.comparison_id && r.status !== "failed"; i++) {
        await new Promise((ok) => setTimeout(ok, 1000));
        const job = await api.job(project, r.job_id);
        r = { ...r, status: job.status, comparison_id: job.result_ref };
        if (job.status === "failed") throw new Error(`Comparison failed (${job.error_code ?? "error"})`);
      }
      if (r.comparison_id) {
        setComparisonId(r.comparison_id);
        window.location.hash = href("compare", r.comparison_id);
      }
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page" id="main">
      <Section title="Compare runs">
        {runs.loading ? <Loading /> : null}
        <ErrorBox error={runs.error ?? error} />
        {sealed.length < 2 && !runs.loading ? <Empty>At least two completed runs are needed.</Empty> : (
          <form className="filters" onSubmit={submit} aria-label="Choose runs">
            <label>Baseline<select value={baseline} onChange={(e) => setBaseline(e.target.value)} required>
              {sealed.map((r) => <option key={r.run_id} value={r.run_id}>{r.run_id} ({r.status})</option>)}</select></label>
            <label>Candidate<select value={candidate} onChange={(e) => setCandidate(e.target.value)} required>
              {sealed.map((r) => <option key={r.run_id} value={r.run_id}>{r.run_id} ({r.status})</option>)}</select></label>
            <label>Side<select value={side} onChange={(e) => setSide(e.target.value)}><option>target</option><option>source</option></select></label>
            <label className="inline"><input type="checkbox" checked={allowChange} onChange={(e) => setAllowChange(e.target.checked)} /> allow dataset change</label>
            <button type="submit" disabled={busy || !baseline || !candidate}>{busy ? "Comparing…" : "Compare"}</button>
          </form>
        )}
      </Section>
      {comparisonId ? (
        <Section title="Regression explorer">
          <ErrorBox error={result.error} />
          {result.loading ? <Loading /> : null}
          {result.data ? <ComparisonResult c={result.data.result} /> : null}
        </Section>
      ) : null}
    </main>
  );
}
