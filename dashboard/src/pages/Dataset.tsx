import { useState } from "react";
import { api } from "../api";
import { Badge, Empty, ErrorBox, Loading, Pager, Section } from "../components/ui";
import { show } from "../format";
import { useCursor, useLoad } from "../hooks";
import type { TestCaseData } from "../types";

function expectations(c: TestCaseData): string[] {
  const out: string[] = [];
  if (c.expected_output) out.push(`${c.match ?? "exact"}: ${show(c.expected_output, 80)}`);
  if (c.expected_keywords?.length) out.push(`keywords: ${c.expected_keywords.join(", ")}`);
  if (c.expected_schema) out.push("JSON schema");
  if (c.expected_tool_calls?.length) out.push(`tools: ${c.expected_tool_calls.map((t) => t.name).join(", ")}`);
  for (const a of c.assertions ?? []) out.push(a.type);
  return out;
}

function inputPreview(c: TestCaseData): string {
  if (typeof c.input === "string") return show(c.input, 160);
  return `${c.input.length} turns · last: ${show(c.input[c.input.length - 1]?.content ?? "", 120)}`;
}

/** B. Dataset explorer: cases, tags, priorities, expectations and validation findings. */
export function Dataset({ project, id }: { project: string; id: string }) {
  const detail = useLoad(() => api.dataset(project, id), [project, id]);
  const [tag, setTag] = useState("");
  const [priority, setPriority] = useState("");
  const pager = useCursor(`${id}|${tag}|${priority}`);
  const cases = useLoad(() => api.cases(project, id, { tag, priority }, pager.cursor), [project, id, tag, priority, pager.cursor]);
  const d = detail.data;

  return (
    <main className="page" id="main">
      <p><a href="#/migrations">← Migrations</a></p>
      <ErrorBox error={detail.error} />
      {detail.loading ? <Loading /> : null}
      {d ? (
        <Section title={`Dataset ${d.dataset.name} v${d.dataset.version}`}>
          <dl className="facts">
            <dt>Cases</dt><dd>{d.dataset.case_count}</dd>
            <dt>Fingerprint</dt><dd className="mono small">{d.dataset.fingerprint}</dd>
            <dt>Priorities</dt><dd>{Object.entries(d.priorities).map(([k, v]) => `${k} ${v}`).join(" · ")}</dd>
          </dl>
          {d.problems.length ? (
            <details><summary>{d.problems.length} validation finding(s)</summary>
              <ul>{d.problems.map((p, i) => <li key={i}><Badge kind={`sev-${p.severity === "error" ? "blocking" : "unverified"}`}>{p.severity}</Badge> {p.case_id ?? "dataset"}: {p.message}</li>)}</ul>
            </details>
          ) : null}
        </Section>
      ) : null}
      <Section title="Test cases">
        <div className="filters">
          <label>Tag<select value={tag} onChange={(e) => setTag(e.target.value)}>
            <option value="">all</option>{Object.keys(d?.tags ?? {}).map((t) => <option key={t}>{t}</option>)}</select></label>
          <label>Priority<select value={priority} onChange={(e) => setPriority(e.target.value)}>
            <option value="">all</option>{["critical", "high", "medium", "low"].map((p) => <option key={p}>{p}</option>)}</select></label>
        </div>
        <ErrorBox error={cases.error} />
        {cases.loading ? <Loading /> : null}
        {cases.data && cases.data.items.length === 0 ? <Empty>No cases match.</Empty> : null}
        {cases.data && cases.data.items.length > 0 ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Case</th><th>Priority</th><th>Tags</th><th>Input</th><th>Expectations</th></tr></thead>
              <tbody>{cases.data.items.map((c) => (
                <tr key={c.id}>
                  <td className="mono">{c.id}</td>
                  <td>{c.priority ?? "medium"}</td>
                  <td>{(c.tags ?? []).map((t) => <Badge key={t} kind="tag">{t}</Badge>)}</td>
                  <td className="small">{inputPreview(c)}</td>
                  <td className="small">{expectations(c).join(" · ") || <span className="muted">response status only</span>}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ) : null}
        <Pager hasPrev={pager.hasPrev} hasNext={!!cases.data?.next_cursor} total={cases.data?.total} onPrev={pager.prev} onNext={() => pager.next(cases.data?.next_cursor ?? null)} />
      </Section>
    </main>
  );
}
