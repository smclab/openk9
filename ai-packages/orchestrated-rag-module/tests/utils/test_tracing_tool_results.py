#
# Copyright (c) 2020-present SMC Treviso s.r.l. All rights reserved.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#

"""The tool results a model request receives reach Phoenix one per message,
with the role, the id and the field the GenAI conventions give them."""

import json

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.utils.tracing import PhoenixInstrumentationSettings


def _two_discovers(messages, info: AgentInfo) -> ModelResponse:
    """Asks for two discovers in the same turn, then answers."""
    if len(messages) == 1:
        return ModelResponse(
            parts=[
                ToolCallPart("discover", {"query": "rup"}, tool_call_id="call-1"),
                ToolCallPart("discover", {"query": "cig"}, tool_call_id="call-2"),
            ]
        )
    return ModelResponse(parts=[TextPart("Il RUP e' Mario Rossi.")])


def _run(settings_class):
    exporter = InMemorySpanExporter()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    agent = Agent(FunctionModel(_two_discovers))
    agent.instrument = settings_class(tracer_provider=tracer_provider)

    @agent.tool_plain
    def discover(query: str) -> str:
        return f"documenti per {query}"

    result = agent.run_sync("Chi e' il RUP?")
    model_requests = [
        span for span in exporter.get_finished_spans() if span.name.startswith("chat ")
    ]
    return result, json.loads(model_requests[-1].attributes["gen_ai.input.messages"])


def test_each_tool_result_is_a_tool_message_with_content_and_id():
    _, input_messages = _run(PhoenixInstrumentationSettings)

    tool_messages = [message for message in input_messages if message["role"] == "tool"]
    assert [message["parts"] for message in tool_messages] == [
        [
            {
                "type": "tool_call_response",
                "id": "call-1",
                "name": "discover",
                "response": "documenti per rup",
            }
        ],
        [
            {
                "type": "tool_call_response",
                "id": "call-2",
                "name": "discover",
                "response": "documenti per cig",
            }
        ],
    ]


def test_the_other_messages_and_the_run_are_unchanged():
    from pydantic_ai.models.instrumented import InstrumentationSettings

    result, input_messages = _run(PhoenixInstrumentationSettings)
    plain_result, plain_messages = _run(InstrumentationSettings)

    assert result.output == plain_result.output
    assert [m for m in input_messages if m["role"] != "tool"] == [
        m
        for m in plain_messages
        if not any(p["type"] == "tool_call_response" for p in m["parts"])
    ]
