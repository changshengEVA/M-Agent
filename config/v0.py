"""Example host configuration. Import CONFIG and pass it to build_center()."""
from m_agent.contracts.control import CenterConfig, DataFlowRule
from m_agent.contracts.workspace import WorkspaceLimits

CONFIG = CenterConfig(
    sampling_interval_ms=100,
    rules=(DataFlowRule("text-ingest", "ingest"), DataFlowRule("text-activate", "retrieve")),
    max_sample_reports=32,
    ack_retry_ms=200,
    max_flow_concurrency=16,
    run_timeout_ms=5000,
    chain_max_runs=8,
    continuation_min_interval_ms=200,
)

WORKSPACE_LIMITS = WorkspaceLimits()
