import { api } from "../api";
import { Badge, Empty, ErrorBox, Loading, Pager, Readiness, Section, Status } from "../components/ui";
import { pct, when } from "../format";
import { useCursor, useLoad } from "../hooks";
import { href } from "../router";
import type { CompatibilityReport } from "../types";

export function CompatibilityView({ report }: { report: CompatibilityReport }) {
  const issues = report.issues.filter((i) => i.severity !== "info");
  return (
    <>
      <p><Badge kind={`compat-${report.status}`}>{report.status.replaceAll("_", " ")}</Badge></p>
      {issues.length === 0 ? <Empty>No blocking, adaptation or unverified findings.</Empty> : (
        <ul className="findings">
          {issues.map((i, n) => (
            <li key={`${i.code}-${n}`} className={`finding sev-${i.severity}`}>
              <div><Badge kind={`sev-${i.severity}`}>{i.severity}</Badge> <strong className="mono">{i.code}</strong> — {i.title}</div>
              {i.source || i.target ? <div className="small muted">{i.source ? `Source: ${i.source}` : ""} {i.target ? `Target: ${i.target}` : ""}</div> : null}
              <p>{i.finding}</p>
              <p className="small"><strong>Recommendation:</strong> {i.recommendation}</p>
            </li>
          ))}
        </ul>
      )}
      <p className="small muted">{report.disclaimer}</p>
    </>
  );
}

export function MigrationDetail({ project, id }: { project: string; id: string }) {
  const detail = useLoad(() => api.migration(project, id), [project, id]);
  const pager = useCursor(`${project}|${id}`);
  const runs = useLoad(() => api.runs(project, id, pager.cursor), [project, id, pager.cursor]);
  const m = detail.data;

  return (
    <main className="page" id="main">
      <p><a href={href("migrations")}>← Migrations</a></p>
      <ErrorBox error={detail.error} />
      {detail.loading ? <Loading /> : null}
      {m ? (
        <>
          <Section title={m.migration.name}>
            <dl className="facts">
              <dt>Source</dt><dd className="mono">{m.migration.source}</dd>
              <dt>Target</dt><dd className="mono">{m.migration.target}</dd>
              <dt>Configuration</dt><dd className="mono small">{m.migration.config_fingerprint}</dd>
              <dt>Created</dt><dd>{when(m.migration.created_at)}</dd>
              {m.migration.description ? <><dt>Description</dt><dd>{m.migration.description}</dd></> : null}
            </dl>
          </Section>
          <Section title="Request compatibility"><CompatibilityView report={m.compatibility} /></Section>
          {m.prompts.findings.length > 0 ? (
            <Section title="Prompt migration findings">
              <ul>{m.prompts.findings.map((f, n) => (
                <li key={n}><Badge kind={`sev-${f.severity === "warning" ? "adaptation" : "info"}`}>{f.severity}</Badge> {f.message}
                  {f.evidence.length ? <span className="muted"> ({f.evidence.join(", ")})</span> : null}</li>
              ))}</ul>
            </Section>
          ) : null}
        </>
      ) : null}
      <Section title="Evaluation runs">
        <ErrorBox error={runs.error} />
        {runs.loading ? <Loading /> : null}
        {runs.data && runs.data.items.length === 0 ? <Empty>No evaluation runs yet.</Empty> : null}
        {runs.data && runs.data.items.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Run</th><th>Mode</th><th>Status</th><th>Pairs</th><th>Source</th><th>Target</th><th>Readiness</th><th>Dataset</th><th>Completed</th></tr></thead>
              <tbody>
                {runs.data.items.map((r) => (
                  <tr key={r.run_id}>
                    <td><a className="mono" href={href("runs", r.run_id)}>{r.run_id}</a></td>
                    <td>{r.mode}</td>
                    <td><Status status={r.status} /></td>
                    <td>{r.paired_cases ?? "n/a"}</td>
                    <td>{pct(r.source_pass_rate)}</td>
                    <td>{pct(r.target_pass_rate)}</td>
                    <td><Readiness status={r.latest_readiness} /></td>
                    <td><a href={href("datasets", r.dataset_id)}>dataset</a></td>
                    <td>{when(r.completed_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        <Pager hasPrev={pager.hasPrev} hasNext={!!runs.data?.next_cursor} onPrev={pager.prev} onNext={() => pager.next(runs.data?.next_cursor ?? null)} />
        <p><a href={href("compare")}>Compare two runs →</a></p>
      </Section>
    </main>
  );
}
