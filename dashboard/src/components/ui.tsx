import type { ReactNode } from "react";
import { READINESS_HELP, pct } from "../format";

// Model output and dataset text are rendered as React text nodes (escaped). No component in
// this dashboard uses dangerouslySetInnerHTML.

export function Badge({ kind, children, title }: { kind: string; children: ReactNode; title?: string }) {
  return <span className={`badge badge-${kind.toLowerCase()}`} title={title}>{children}</span>;
}

export function Readiness({ status }: { status: string | null | undefined }) {
  if (!status) return <span className="muted">not assessed</span>;
  return <Badge kind={`ready-${status}`} title={READINESS_HELP[status]}>{status.replaceAll("_", " ")}</Badge>;
}

export function Status({ status }: { status: string }) {
  return <Badge kind={`status-${status}`}>{status}</Badge>;
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return <p className="muted" role="status" aria-live="polite">{label}…</p>;
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  const message = error instanceof Error ? error.message : "Something went wrong.";
  return <div className="error" role="alert">{message}</div>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="muted empty">{children}</p>;
}

export function Section({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="card" aria-label={title}>
      <header className="card-head">
        <h2>{title}</h2>
        {actions ? <div className="actions">{actions}</div> : null}
      </header>
      {children}
    </section>
  );
}

/** Paired horizontal bars for a source/target rate. A missing value is drawn as "n/a", not as zero. */
export function PairBars({ label, source, target, sourceLabel = "source", targetLabel = "target" }:
  { label: string; source: number | null; target: number | null; sourceLabel?: string; targetLabel?: string }) {
  const bar = (value: number | null, cls: string, name: string) => (
    <div className="pair-row">
      <span className="pair-name">{name}</span>
      <span className="pair-track" aria-hidden="true">
        {value === null ? null : <span className={`pair-fill ${cls}`} style={{ width: `${Math.max(0, Math.min(1, value)) * 100}%` }} />}
      </span>
      <span className="pair-value">{pct(value)}</span>
    </div>
  );
  return (
    <figure className="pair" aria-label={`${label}: source ${pct(source)}, target ${pct(target)}`}>
      <figcaption>{label}</figcaption>
      {bar(source, "fill-source", sourceLabel)}
      {bar(target, "fill-target", targetLabel)}
    </figure>
  );
}

export function Pager({ hasPrev, hasNext, onPrev, onNext, total }:
  { hasPrev: boolean; hasNext: boolean; onPrev: () => void; onNext: () => void; total?: number | null }) {
  return (
    <nav className="pager" aria-label="Pagination">
      {total !== undefined && total !== null ? <span className="muted">{total} total</span> : null}
      <button type="button" onClick={onPrev} disabled={!hasPrev}>Previous</button>
      <button type="button" onClick={onNext} disabled={!hasNext}>Next</button>
    </nav>
  );
}
