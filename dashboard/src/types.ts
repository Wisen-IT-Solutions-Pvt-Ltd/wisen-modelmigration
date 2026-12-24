// Shapes returned by the wisen-modelmigration REST API (only the fields the dashboard reads).

export interface Project {
  id: number;
  slug: string;
  name: string;
  content_capture: string;
  live_evaluations_enabled: boolean;
}

export interface Me {
  user: { id: number; email: string; display_name: string | null; org_role: string } | null;
  api_key_project?: string | null;
  projects: { project: Project; role: string | null }[];
}

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
  total: number | null;
}

export interface LatestRun {
  run_id: string;
  status: string;
  mode: string;
  source_pass_rate: number | null;
  target_pass_rate: number | null;
  completed_at: string | null;
  readiness: string | null;
}

export interface MigrationInfo {
  migration_id: string;
  name: string;
  description: string | null;
  source: string;
  target: string;
  config_fingerprint: string;
  created_at: string;
  latest_run: LatestRun | null;
}

export interface CompatibilityIssue {
  code: string;
  severity: "blocking" | "adaptation" | "unverified" | "info";
  title: string;
  side: string;
  parameter: string | null;
  source: string | null;
  target: string | null;
  finding: string;
  recommendation: string;
}

export interface CompatibilityReport {
  status: string;
  source: string;
  target: string;
  issues: CompatibilityIssue[];
  disclaimer: string;
}

export interface PromptFinding {
  code: string;
  severity: string;
  message: string;
  evidence: string[];
}

export interface MigrationDetail {
  migration: MigrationInfo;
  config: Record<string, unknown> & { request_policy?: { instructions?: string | null } };
  compatibility: CompatibilityReport;
  prompts: { findings: PromptFinding[]; similarity: number | null };
}

export interface RunInfo {
  run_id: string;
  migration_id: string;
  dataset_id: string;
  mode: string;
  status: string;
  sealed: boolean;
  digest: string | null;
  source_pass_rate: number | null;
  target_pass_rate: number | null;
  paired_cases: number | null;
  job_id: string | null;
  error_code: string | null;
  created_at: string;
  completed_at: string | null;
  latest_readiness: string | null;
}

export interface SideMetrics {
  label: string;
  results: number;
  passed: number;
  failed: number;
  errored: number;
  skipped: number;
  inconclusive: number;
  pass_rate: number | null;
  pass_rate_interval: { low: number; high: number } | null;
  schema_pass_rate: number | null;
  schema_cases: number;
  tool_pass_rate: number | null;
  tool_cases: number;
  error_rate: number | null;
  timeout_rate: number | null;
  refusals: number;
  truncations: number;
  median_latency_ms: number | null;
  p95_latency_ms: number | null;
  latency_samples: number;
  input_tokens: number;
  output_tokens: number;
  cost: string | null;
  cost_complete: boolean;
  critical_failures: string[];
}

export interface KeyMetrics {
  run_id: string;
  status: string;
  source: SideMetrics;
  target: SideMetrics;
  paired_cases: number;
  incomplete_pairs: number;
  pass_rate_change_points: number | null;
  regressed_cases: string[];
  improved_cases: string[];
  mcnemar_p_value: number | null;
  significant: boolean;
  latency_median_change_percent: number | null;
  latency_conclusive: boolean;
  cost_difference: string | null;
  cost_percent_difference: number | null;
  cost_complete: boolean;
  currency: string | null;
  compatibility: string | null;
}

export interface Criterion {
  name: string;
  status: "met" | "not_met" | "missing_evidence" | "not_configured";
  message: string;
  blocking: boolean;
}

export interface Assessment {
  status: "READY" | "READY_WITH_WARNINGS" | "BLOCKED" | "INCONCLUSIVE";
  policy_name: string;
  policy_version: string;
  assessed_at: string;
  criteria: Criterion[];
  blockers: string[];
  warnings: string[];
  missing_evidence: string[];
  recommendations: string[];
  disclaimer: string;
}

export interface EvaluationDetail {
  run: RunInfo;
  metrics: KeyMetrics | null;
  compatibility: CompatibilityReport | null;
  warnings: string[];
  assessment: Assessment | null;
  limits?: Record<string, unknown>;
}

export interface EvaluatorResult {
  evaluator_id: string;
  category: string;
  status: string;
  expected: unknown;
  observed: unknown;
  reason: string | null;
  critical: boolean;
}

export interface ToolCall {
  tool_name: string;
  arguments: Record<string, unknown> | null;
  arguments_valid_json: boolean;
  schema_valid: boolean | null;
  fixture_matched: boolean | null;
}

export interface SideResult {
  case_id: string;
  side: "source" | "target";
  repetition: number;
  status: string;
  failure_domain: string | null;
  critical: boolean;
  classification: string;
  priority: string;
  tags: string[];
  evaluations: EvaluatorResult[];
  response: {
    provider: string;
    model: string;
    outcome: string;
    finish_reason: string | null;
    text: string | null;
    refusal: string | null;
    tool_calls: ToolCall[];
    latency_ms: number | null;
    attempts: number;
    content_redacted: boolean;
    skip_reason: string | null;
    error: { kind: string; status_code: number | null } | null;
    usage: { input_tokens: number | null; output_tokens: number | null; reasoning_tokens: number | null } | null;
  };
}

export interface TestCaseData {
  id: string;
  name?: string | null;
  input: string | { role: string; content?: string | null }[];
  expected_output?: string | null;
  expected_keywords?: string[];
  expected_schema?: unknown;
  expected_tool_calls?: { name: string }[];
  assertions?: { type: string }[];
  tags?: string[];
  priority?: string;
  match?: string;
}

export interface DatasetDetail {
  dataset: { dataset_id: string; name: string; version: string; fingerprint: string; case_count: number };
  tags: Record<string, number>;
  priorities: Record<string, number>;
  problems: { severity: string; case_id: string | null; message: string }[];
}

export interface CaseChange {
  case_id: string;
  classification: string;
  kind: string;
  detail: string;
  critical: boolean;
}

export interface MetricChange {
  metric: string;
  baseline: number | null;
  candidate: number | null;
  change: number | null;
  classification: string;
  note: string | null;
}

export interface RunComparison {
  baseline_run_id: string;
  candidate_run_id: string;
  side: string;
  dataset_changed: boolean;
  config_changed: boolean;
  compared_cases: number;
  regressions: CaseChange[];
  improvements: CaseChange[];
  unchanged: number;
  inconclusive: CaseChange[];
  metrics: MetricChange[];
  notes: string[];
  disclaimer: string;
}

export interface Job {
  job_id: string;
  kind: string;
  status: string;
  result_ref: string | null;
  error_code: string | null;
}
