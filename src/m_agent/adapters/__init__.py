"""External HTTP model and Gmail adapters (config, JSON client, Embedding, SSE, Gmail OAuth2)."""
from m_agent.adapters.clock_tool import ClockTool, format_clock_reading
from m_agent.adapters.config import Endpoint, GmailConfig, LabConfig, load_gmail_client_json, read_env
from m_agent.adapters.embedding import EmbeddingClient
from m_agent.adapters.gmail import GmailClient, GmailError, GmailOAuthManager, GmailToolSuite
from m_agent.adapters.http_json import ModelAPIError, post_json
from m_agent.adapters.llm_stream import OpenAIStreamBackend, parse_sse_line, parse_sse_lines

__all__ = [
    "ClockTool",
    "EmbeddingClient",
    "Endpoint",
    "GmailClient",
    "GmailConfig",
    "GmailError",
    "GmailOAuthManager",
    "GmailToolSuite",
    "LabConfig",
    "ModelAPIError",
    "OpenAIStreamBackend",
    "format_clock_reading",
    "load_gmail_client_json",
    "parse_sse_line",
    "parse_sse_lines",
    "post_json",
    "read_env",
]
