from text2sql_agent.tool_protocol import ToolCall, ToolResponse


def test_tool_response_carries_parsed_and_malformed_calls_for_runtime_handling():
    calls = [
        ToolCall(id="call-1", name="list_tables", arguments={}),
        ToolCall(id="call-2", name="submit_sql", arguments="{bad json"),
    ]
    response = ToolResponse(
        calls=calls,
        message={"role": "assistant", "content": [{"type": "thinking", "thinking": "secret"}]},
    )

    assert response.calls == calls
    assert response.message["role"] == "assistant"
    assert "secret" not in repr(response)
