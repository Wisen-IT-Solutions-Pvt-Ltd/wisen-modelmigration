// Formatting helpers. Missing values are shown as "n/a", never as 0.

export function pct(value: number | null | undefined, digits = 1): string {
  return value === null || value === undefined ? "n/a" : `${(value * 100).toFixed(digits)}%`;
}

export function signed(value: number | null | undefined, unit = "", digits = 1): string {
  if (value === null || value === undefined) return "n/a";
  return `${value > 0 ? "+" : ""}${value.toFixed(digits)}${unit}`;
}

export function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return "n/a";
  return value >= 1000 ? `${(value / 1000).toFixed(2)} s` : `${Math.round(value)} ms`;
}

export function num(value: number | null | undefined): string {
  return value === null || value === undefined ? "n/a" : value.toLocaleString("en-US");
}

export function when(iso: string | null | undefined): string {
  if (!iso) return "n/a";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

/** Render any JSON-ish evaluator value as plain text (React escapes it). */
export function show(value: unknown, limit = 400): string {
  if (value === null || value === undefined) return "";
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
}

export const READINESS_HELP: Record<string, string> = {
  READY: "The target met every configured criterion on the recorded test conditions.",
  READY_WITH_WARNINGS: "Criteria met, with warnings that need a human decision.",
  BLOCKED: "At least one blocking criterion was not met.",
  INCONCLUSIVE: "Evidence is missing (incomplete run, too few cases, or no pricing).",
};
