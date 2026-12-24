import { useState } from "react";
import { api } from "../api";
import { Empty, ErrorBox, Loading, Pager, Readiness, Section, Status } from "../components/ui";
import { pct, when } from "../format";
import { useCursor, useLoad } from "../hooks";
import { href } from "../router";

/** A. Migration overview: every migration with its latest evaluation and readiness decision. */
export function Migrations({ project }: { project: string }) {
  const [search, setSearch] = useState("");
  const pager = useCursor(`${project}|${search}`);
  const { data, error, loading } = useLoad(() => api.migrations(project, pager.cursor, search), [project, pager.cursor, search]);

  return (
    <main className="page" id="main">
      <Section title="Migrations">
        <div className="filters">
          <label>Search<input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Name" /></label>
        </div>
        <ErrorBox error={error} />
        {loading ? <Loading /> : null}
        {data && data.items.length === 0 ? (
          <Empty>No migrations yet. Create one with the API, the SDK or <code>wisen-migrate</code>.</Empty>
        ) : null}
        {data && data.items.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>Migration</th><th>Source → Target</th><th>Latest run</th><th>Pass rate (source / target)</th><th>Readiness</th></tr>
              </thead>
              <tbody>
                {data.items.map((m) => (
                  <tr key={m.migration_id}>
                    <td><a href={href("migrations", m.migration_id)}>{m.name}</a><div className="small muted">{when(m.created_at)}</div></td>
                    <td className="mono">{m.source} → {m.target}</td>
                    <td>
                      {m.latest_run ? (
                        <><a href={href("runs", m.latest_run.run_id)}><Status status={m.latest_run.status} /></a>{" "}
                          <span className="small muted">{m.latest_run.mode}</span></>
                      ) : <span className="muted">none</span>}
                    </td>
                    <td>{m.latest_run ? `${pct(m.latest_run.source_pass_rate)} / ${pct(m.latest_run.target_pass_rate)}` : "n/a"}</td>
                    <td><Readiness status={m.latest_run?.readiness} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        <Pager hasPrev={pager.hasPrev} hasNext={!!data?.next_cursor} onPrev={pager.prev} onNext={() => pager.next(data?.next_cursor ?? null)} />
      </Section>
    </main>
  );
}
