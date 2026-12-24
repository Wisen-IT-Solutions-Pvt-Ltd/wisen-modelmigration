"""Tool-call comparison: OpenAI function calls and Claude tool_use blocks, normalized and compared.

python examples/tool_migration.py
"""

from wisen_modelmigration import compare_tool_calls
from wisen_modelmigration.providers.anthropic import AnthropicMessagesAdapter
from wisen_modelmigration.providers.openai import OpenAIResponsesAdapter

openai_response = {
    "id": "resp_1",
    "status": "completed",
    "model": "configured-openai-model",
    "output": [
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "get_order_status",
            "arguments": '{"order_id": "demo-123"}',
        }
    ],
}
claude_response = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "configured-claude-model",
    "stop_reason": "tool_use",
    "content": [
        {"type": "text", "text": "Checking."},
        {"type": "tool_use", "id": "toolu_1", "name": "get_order_status", "input": {"order_id": "DEMO-123"}},
    ],
}
source = OpenAIResponsesAdapter().normalize_response(openai_response, case_id="tool-001", side="source")
target = AnthropicMessagesAdapter().normalize_response(claude_response, case_id="tool-001", side="target")

result = compare_tool_calls(
    source.tool_calls,
    target.tool_calls,
    expected_tools=[{"name": "get_order_status", "arguments": {"order_id": "demo-123"}}],
)
print("same tools:", result.same_tools, "| same arguments:", result.same_arguments)
for issue in result.issues:
    print(f"  [{issue.side}] {issue.kind}: {issue.tool or ''} {issue.detail}")
