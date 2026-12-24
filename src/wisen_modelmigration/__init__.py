"""wisen-modelmigration: test your model migration before your users do.

Migration qualification for OpenAI and Anthropic Claude models: request compatibility analysis,
paired evaluation with deterministic assertions, structured-output and tool-call conformance,
latency, usage and cost evidence, regression detection and policy-based readiness decisions.

Importing this package never imports a provider SDK and never makes a network call.
"""

from ._version import __version__
from .compatibility.analyzer import CompatibilityIssue, CompatibilityReport, CompatibilityStatus, check_compatibility
from .compatibility.prompts import PromptAssessment, assess_config_prompts, assess_prompt_migration
from .compatibility.schemas import analyze_schema
from .compatibility.tools import compare_tool_definitions
from .config import MigrationProject, load_policy, load_pricing, load_project
from .datasets.loader import dataset_from_obj, load_dataset, save_dataset
from .datasets.validator import DatasetProblem, validate_dataset
from .evaluation.assertions import evaluator_types, register_assertion, unregister_assertion
from .evaluation.checkpoint import JsonlCheckpoint, MemoryCheckpoint
from .evaluation.engine import evaluate_response
from .evaluation.judges import JudgeConfig, JudgeReport, calibrate_judge, run_judges
from .evaluation.runner import MigrationRunner, seal, verify
from .evaluation.structured import SchemaValidationResult, evaluate_schema
from .evaluation.tools import ToolCallComparison, check_tool_calls, compare_tool_calls
from .exceptions import (
    BudgetExceededError,
    ConfigurationError,
    DatasetError,
    EvaluatorError,
    LiveModeNotAuthorizedError,
    MigrationError,
    MissingCredentialsError,
    PricingError,
    ProviderError,
    UnsupportedComparisonError,
    UsageError,
)
from .metrics.latency import LatencyStats, compare_latency, latency_stats
from .metrics.pricing import CostComparison, CostEstimate, ModelPrice, PricingSnapshot, compare_costs, estimate_cost
from .metrics.statistics import mcnemar, percentile, wilson_interval
from .metrics.usage import UsageTotals, normalize_anthropic_usage, normalize_openai_usage, sum_usage
from .migration.assessment import assess_migration
from .migration.regression import RunComparison, compare_runs
from .models.configuration import (
    CapabilityProfile,
    ExecutionLimits,
    MigrationConfig,
    ModelTarget,
    NamedToolChoice,
    OutputSchema,
    PromptAdaptation,
    RequestPolicy,
    ToolDefinition,
)
from .models.datasets import (
    AssertionSpec,
    ConversationTurn,
    ExpectedToolCall,
    MigrationDataset,
    TestCase,
    ToolFixture,
)
from .models.policies import Approval, MigrationPolicy, ReadinessAssessment, ReadinessStatus
from .models.responses import NormalizedResponse, ToolCallRecord, UsageRecord
from .models.results import EvaluationReport, EvaluationResult, EvaluationStatus, PairedCaseResult
from .providers.recorded import RecordingEntry, RecordingSet
from .sdk.client import Migration, MigrationClient

__all__ = [
    "Approval",
    "AssertionSpec",
    "BudgetExceededError",
    "CapabilityProfile",
    "CompatibilityIssue",
    "CompatibilityReport",
    "CompatibilityStatus",
    "ConfigurationError",
    "ConversationTurn",
    "CostComparison",
    "CostEstimate",
    "DatasetError",
    "DatasetProblem",
    "EvaluationReport",
    "EvaluationResult",
    "EvaluationStatus",
    "EvaluatorError",
    "ExecutionLimits",
    "ExpectedToolCall",
    "JsonlCheckpoint",
    "JudgeConfig",
    "JudgeReport",
    "LatencyStats",
    "LiveModeNotAuthorizedError",
    "MemoryCheckpoint",
    "Migration",
    "MigrationClient",
    "MigrationConfig",
    "MigrationDataset",
    "MigrationError",
    "MigrationPolicy",
    "MigrationProject",
    "MigrationRunner",
    "MissingCredentialsError",
    "ModelPrice",
    "ModelTarget",
    "NamedToolChoice",
    "NormalizedResponse",
    "OutputSchema",
    "PairedCaseResult",
    "PricingError",
    "PricingSnapshot",
    "PromptAdaptation",
    "PromptAssessment",
    "ProviderError",
    "ReadinessAssessment",
    "ReadinessStatus",
    "RecordingEntry",
    "RecordingSet",
    "RequestPolicy",
    "RunComparison",
    "SchemaValidationResult",
    "TestCase",
    "ToolCallComparison",
    "ToolCallRecord",
    "ToolDefinition",
    "ToolFixture",
    "UnsupportedComparisonError",
    "UsageError",
    "UsageRecord",
    "UsageTotals",
    "__version__",
    "analyze_schema",
    "assess_config_prompts",
    "assess_migration",
    "assess_prompt_migration",
    "calibrate_judge",
    "check_compatibility",
    "check_tool_calls",
    "compare_costs",
    "compare_latency",
    "compare_runs",
    "compare_tool_calls",
    "compare_tool_definitions",
    "dataset_from_obj",
    "estimate_cost",
    "evaluate_response",
    "evaluate_schema",
    "evaluator_types",
    "latency_stats",
    "load_dataset",
    "load_policy",
    "load_pricing",
    "load_project",
    "mcnemar",
    "normalize_anthropic_usage",
    "normalize_openai_usage",
    "percentile",
    "register_assertion",
    "run_judges",
    "save_dataset",
    "seal",
    "sum_usage",
    "unregister_assertion",
    "validate_dataset",
    "verify",
    "wilson_interval",
]
