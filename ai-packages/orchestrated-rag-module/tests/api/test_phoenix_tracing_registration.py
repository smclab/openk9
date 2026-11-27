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


"""Registering the Phoenix tracer provider, as the server does when Arize
Phoenix is enabled, works with the installed OpenTelemetry exporters."""

import httpx
from openai import AsyncOpenAI
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from phoenix.otel import register
from pydantic_ai import Agent
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider


def test_phoenix_tracer_provider_registers():
    tracer_provider = register(
        project_name="openk9",
        endpoint="http://phoenix:6006/v1/traces",
        set_global_tracer_provider=False,
        verbose=False,
    )

    try:
        assert tracer_provider is not None
    finally:
        tracer_provider.shutdown()


def test_a_model_request_leaves_one_span():
    """Even with every installed OpenInference instrumentation turned on, an OpenAI
    chat request is traced once: by PydanticAI, not again by the OpenAI client."""
    tracer_provider = register(
        project_name="openk9",
        endpoint="http://phoenix:6006/v1/traces",
        set_global_tracer_provider=False,
        auto_instrument=True,
        verbose=False,
    )
    exporter = InMemorySpanExporter()
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))

    def chat_completion(request):
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            },
        )

    client = AsyncOpenAI(
        api_key="test",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(chat_completion)),
    )
    model = OpenAIChatModel("gpt-4o-mini", provider=OpenAIProvider(openai_client=client))
    agent = Agent(model)
    agent.instrument = InstrumentationSettings(tracer_provider=tracer_provider)

    try:
        agent.run_sync("hello")
        names = [span.name for span in exporter.get_finished_spans()]
        assert names == ["chat gpt-4o-mini", "invoke_agent agent"], names
    finally:
        tracer_provider.shutdown()
