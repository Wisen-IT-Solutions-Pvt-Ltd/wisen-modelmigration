import { useState } from "react";
import { api } from "../api";
import { Badge, Empty, ErrorBox, Loading, PairBars, Pager, Readiness, Section, Status } from "../components/ui";
import { ms, num, pct, show, signed, when } from "../format";
import { useCursor, useLoad } from "../hooks";
import { href } from "../router";
import type { Assessment, KeyMetrics, SideResult } from "../types";
import { CompatibilityView } from "./MigrationDetail";

/** F. Readiness report: decision, blockers, missing evidence, warnings and every criterion. */
export function ReadinessView({ assessment }: { assessment: Assessment }) {
  return (
    <>
      <p className="readiness-line"><Readiness status={assessment.status} />
        <span className="muted small"> policy {assessment.policy_name} v{assessment.policy_version} · {when(assessment.assessed_at)}</span></p>
      {assessment.blockers.length ? <><h3>Blockers</h3><ul>{assessment.blockers.map((b, i) => <li key={i}>{b}</li>)}</ul></> : null}
      {assessment.missing_evidence.length ? <><h3>Missing evidence</h3><ul>{assessment.missing_evidence.map((b, i) => <li key={i}>{b}</li>)}</ul></> : null}
      {assessment.warnings.length ? <><h3>Warnings</h3><ul>{assessment.warnings.map((b, i) => <li key={i}>{b}</li>)}</ul></> : null}
      <details>
        <summary>All criteria</summary>
        <table>
          <thead><tr><th>Criterion</th><th>Status</th><th>Detail</th></tr></thead>
          <tbody>{assessment.criteria.filter((c) => c.status !== "not_configured").map((c) => (
            <tr key={c.name}><td className="mono">{c.name}</td><td><Badge kind={`crit-${c.status}`}>{c.status.replace("_", " ")}</Badge></td><td>{c.message}</td></tr>
          ))}</tbody>
        </table>
      </details>
      {assessment.recommendations.length ? <><h3>Next steps</h3><ul>{assessment.recommendations.map((b, i) => <li key={i}>{b}</li>)}</ul></> : null}
      <p className="small muted">{assessment.disclaimer}</p>
    </>
  );
}

/** D. Migration comparison: pass rates, schema and tool conformance, errors, latency and cost. */
function ComparisonView({ m }: { m: KeyMetrics }) {
  const s = m.source;
  const t = m.target;
  return (
    <>
      <div className="grid-2">
        <PairBars label={`Pass rate (n=${s.passed + s.failed} / ${t.passed + t.failed})`} source={s.pass_rate} target={t.pass_rate} />
        <PairBars label={`Structured output (n=${s.schema_cases} / ${t.schema_cases})`} source={s.schema_pass_rate} target={t.schema_pass_rate} />
        <PairBars label={`Tool-call conformance (n=${s.tool_cases} / ${t.tool_cases})`} source={s.tool_pass_rate} target={t.tool_pass_rate} />
        <PairBars label="Provider error rate" source={s.error_rate} target={t.error_rate} />
      </div>
      <div className="table-wrap">
        <table className="metrics">
          <thead><tr><th>Metric</th><th>Source <span className="mono small">{s.label}</span></th><th>Target <span className="mono small">{t.label}</span></th></tr></thead>
          <tbody>
            <tr><td>Passed / failed / errors / skipped</td><td>{s.passed} / {s.failed} / {s.errored} / {s.skipped}</td><td>{t.passed} / {t.failed} / {t.errored} / {t.skipped}</td></tr>
            <tr><td>Pass rate (95% CI)</td>
              <td>{pct(s.pass_rate)}{s.pass_rate_interval ? ` (${pct(s.pass_rate_interval.low)}–${pct(s.pass_rate_interval.high)})` : ""}</td>
              <td>{pct(t.pass_rate)}{t.pass_rate_interval ? ` (${pct(t.pass_rate_interval.low)}–${pct(t.pass_rate_interval.high)})` : ""}</td></tr>
            <tr><td>Median / p95 latency (n)</td><td>{ms(s.median_latency_ms)} / {ms(s.p95_latency_ms)} ({s.latency_samples})</td><td>{ms(t.median_latency_ms)} / {ms(t.p95_latency_ms)} ({t.latency_samples})</td></tr>
            <tr><td>Refusals / truncations</td><td>{s.refusals} / {s.truncations}</td><td>{t.refusals} / {t.truncations}</td></tr>
            <tr><td>Input / output tokens</td><td>{num(s.input_tokens)} / {num(s.output_tokens)}</td><td>{num(t.input_tokens)} / {num(t.output_tokens)}</td></tr>
            <tr><td>Estimated cost</td><td>{s.cost ?? "n/a"}{s.cost_complete ? "" : " (incomplete)"}</td><td>{t.cost ?? "n/a"}{t.cost_complete ? "" : " (incomplete)"}</td></tr>
          </tbody>
        </table>
      </div>
      <ul className="summary-list">
        <li>Pass-rate change: <strong>{signed(m.pass_rate_change_points, " pts")}</strong>
          {m.mcnemar_p_value === null ? <span className="muted"> (too few paired verdicts for a significance test)</span>
            : <span className="muted"> (McNemar p = {m.mcnemar_p_value.toPrecision(3)}, {m.significant ? "significant" : "not significant"} at 0.05)</span>}</li>
        <li>Median latency change: <strong>{signed(m.latency_median_change_percent, "%")}</strong>{m.latency_conclusive ? "" : <span className="muted"> (indicative: few paired samples)</span>}</li>
        <li>Cost difference: <strong>{m.cost_difference ?? "n/a"} {m.currency ?? ""}</strong> {m.cost_percent_difference !== null ? `(${signed(m.cost_percent_difference, "%")})` : ""}
          {m.cost_complete ? "" : <span className="muted"> (estimate incomplete)</span>}</li>
        <li>Regressed cases: {m.regressed_cases.length ? m.regressed_cases.slice(0, 20).join(", ") : "none"}</li>
      </ul>
    </>
  );
}

function SidePanel({ r }: { r: SideResult }) {
  const resp = r.response;
  return (
    <div className="side-panel">
      <h4>{r.side} · <span className="mono small">{resp.provider}:{resp.model}</span> <Status status={r.status} /></h4>
      <p className="small muted">outcome {resp.outcome}{resp.finish_reason ? ` (${resp.finish_reason})` : ""} · {ms(resp.latency_ms)} · attempts {resp.attempts}
        {resp.usage ? ` · tokens ${num(resp.usage.input_tokens)} in / ${num(resp.usage.output_tokens)} out` : ""}</p>
      {resp.error ? <p className="error">Provider error: {resp.error.kind}{resp.error.status_code ? ` (HTTP ${resp.error.status_code})` : ""}</p> : null}
      {resp.skip_reason ? <p className="muted">Skipped: {resp.skip_reason}</p> : null}
      {resp.text !== null ? <pre className="output">{resp.text}</pre>
        : resp.content_redacted ? <p className="muted">Content not captured (project capture policy).</p> : null}
      {resp.tool_calls.length ? (
        <ul className="small">{resp.tool_calls.map((c, i) => (
          <li key={i}><span className="mono">{c.tool_name}</span> {c.arguments ? <span className="mono">{show(c.arguments, 200)}</span> : null}
            {c.arguments_valid_json ? "" : " · invalid JSON"}{c.schema_valid === false ? " · schema violation" : ""}{c.fixture_matched === false ? " · no fixture" : ""}</li>
        ))}</ul>
      ) : null}
      <table className="small">
        <thead><tr><th>Check</th><th>Result</th><th>Reason</th></tr></thead>
        <tbody>{r.evaluations.map((e) => (
          <tr key={e.evaluator_id}><td className="mono">{e.evaluator_id}{e.critical ? " *" : ""}</td><td><Status status={e.status} /></td><td>{e.reason ?? ""}</td></tr>
        ))}</tbody>
      </table>
    </div>
  );
}

/** C. Evaluation results: paired source and target outputs with evaluator findings. */
function Results({ project, runId }: { project: string; runId: string }) {
  const [classification, setClassification] = useState("");
  const [status, setStatus] = useState("");
  const [critical, setCritical] = useState(false);
  const filters = { side: "target", classification, status, critical: critical ? true : undefined };
  const key = `${runId}|${classification}|${status}|${critical}`;
  const pager = useCursor(key);
  const page = useLoad(() => api.results(project, runId, filters, pager.cursor), [project, key, pager.cursor]);
  const [open, setOpen] = useState<string | null>(null);
  const pair = useLoad(
    async () => (open ? api.results(project, runId, { case_id: open.split("#")[0] }) : null),
    [project, runId, open],
  );

  return (
    <Section title="Evaluation results">
      <div className="filters">
        <label>Pair<select value={classification} onChange={(e) => setClassification(e.target.value)}>
          <option value="">all</option><option value="source_only_pass">regressed (source passes only)</option>
          <option value="target_only_pass">improved (target passes only)</option><option value="both_fail">both fail</option>
          <option value="both_pass">both pass</option><option value="incomplete">incomplete</option></select></label>
        <label>Target status<select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">all</option>{["PASS", "FAIL", "ERROR", "SKIPPED", "INCONCLUSIVE"].map((s) => <option key={s}>{s}</option>)}</select></label>
        <label className="inline"><input type="checkbox" checked={critical} onChange={(e) => setCritical(e.target.checked)} /> critical only</label>
      </div>
      <ErrorBox error={page.error} />
      {page.loading ? <Loading /> : null}
      {page.data && page.data.items.length === 0 ? <Empty>No results match these filters.</Empty> : null}
      {page.data && page.data.items.length > 0 ? (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Case</th><th>Rep</th><th>Priority</th><th>Pair</th><th>Target</th><th>Failed checks</th><th /></tr></thead>
            <tbody>
              {page.data.items.map((r) => {
                const id = `${r.case_id}#${r.repetition}`;
                return (
                  <tr key={id} className={r.classification === "source_only_pass" ? "row-regressed" : ""}>
                    <td className="mono">{r.case_id}{r.critical ? " *" : ""}</td>
                    <td>{r.repetition}</td>
                    <td>{r.priority}</td>
                    <td><Badge kind={`pair-${r.classification}`}>{r.classification.replaceAll("_", " ")}</Badge></td>
                    <td><Status status={r.status} /></td>
                    <td className="small">{r.evaluations.filter((e) => e.status === "FAIL").map((e) => e.evaluator_id).join(", ") || (r.response.error?.kind ?? "")}</td>
                    <td><button type="button" className="secondary" aria-expanded={open === id} onClick={() => setOpen(open === id ? null : id)}>{open === id ? "Hide" : "Compare"}</button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
      <Pager hasPrev={pager.hasPrev} hasNext={!!page.data?.next_cursor} total={page.data?.total} onPrev={pager.prev} onNext={() => pager.next(page.data?.next_cursor ?? null)} />
      {open ? (
        <div className="card nested" aria-label={`Source and target for ${open}`}>
          <ErrorBox error={pair.error} />
          {pair.loading ? <Loading /> : null}
          <div className="grid-2">
            {(pair.data?.items ?? []).filter((r) => `${r.case_id}#${r.repetition}` === open)
              .sort((a, b) => (a.side === "source" ? -1 : b.side === "source" ? 1 : 0))
              .map((r) => <SidePanel key={r.side} r={r} />)}
          </div>
        </div>
      ) : null}
    </Section>
  );
}

export function Run({ project, id }: { project: string; id: string }) {
  const detail = useLoad(() => api.evaluation(project, id), [project, id]);
  const [assessError, setAssessError] = useState<unknown>(null);
  const d = detail.data;

  async function assess() {
    setAssessError(null);
    try { await api.assess(project, id); detail.reload(); } catch (e) { setAssessError(e); }
  }

  return (
    <main className="page" id="main">
      <p>{d ? <a href={href("migrations", d.run.migration_id)}>← Migration</a> : <a href={href("migrations")}>← Migrations</a>}</p>
      <ErrorBox error={detail.error} />
      {detail.loading && !d ? <Loading /> : null}
      {d ? (
        <>
          <Section title={`Run ${d.run.run_id}`} actions={d.run.sealed ? (
            <>
              {(["markdown", "html", "json", "junit"] as const).map((f) => (
                <button key={f} type="button" className="secondary" onClick={() => void api.download(project, id, f)}>Export {f}</button>
              ))}
            </>
          ) : null}>
            <dl className="facts">
              <dt>Status</dt><dd><Status status={d.run.status} /> <span className="muted">{d.run.mode}</span></dd>
              <dt>Dataset</dt><dd><a href={href("datasets", d.run.dataset_id)}>{d.run.dataset_id}</a></dd>
              <dt>Completed</dt><dd>{when(d.run.completed_at)}</dd>
              <dt>Evidence digest</dt><dd className="mono small">{d.run.digest ?? "not sealed yet"}</dd>
            </dl>
            {!d.run.sealed ? <p className="muted">The evaluation is {d.run.status}. <button type="button" className="secondary" onClick={detail.reload}>Refresh</button></p> : null}
            {d.warnings.length ? <ul className="warnings">{d.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul> : null}
          </Section>
          {d.run.sealed ? (
            <Section title="Migration readiness" actions={<button type="button" onClick={() => void assess()}>Re-assess with migration policy</button>}>
              <ErrorBox error={assessError} />
              {d.assessment ? <ReadinessView assessment={d.assessment} /> : <Empty>Not assessed yet.</Empty>}
            </Section>
          ) : null}
          {d.metrics ? <Section title="Source vs target"><ComparisonView m={d.metrics} /></Section> : null}
          {d.compatibility ? <Section title="Request compatibility"><CompatibilityView report={d.compatibility} /></Section> : null}
          {d.run.sealed ? <Results project={project} runId={id} /> : null}
        </>
      ) : null}
    </main>
  );
}
