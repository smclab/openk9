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
"""A question with an image on a bucket with hybrid search (#2771).

The core searches an image only on a KNN token (#2267, #2333): the datasource refuses any other
with INVALID_ARGUMENT, and the gRPC client of the module turns the refusal into a 400. The user
gets a message they can understand in the ``message`` field of the ERROR event, while the
technical reason of the core stays in the log.
"""

import asyncio
import json
import logging
from unittest.mock import MagicMock, patch

import grpc
import pytest
from fastapi import HTTPException
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from app.models import models
from app.rag.agentic import entrypoint, guardrails, intent, retrieval

IMAGE = models.Media(data="aVZCT1J3MEtHZ28=", contentType="image/png")
#: the reason the datasource gives, as written by QueryMediaValidator of the core
CORE_DETAIL = "media is only supported on KNN tokens, got tokenType=HYBRID"


class _RpcError(grpc.RpcError):
    """gRPC error with the code and details the datasource would send back."""

    def __init__(self, code, details):
        self._code = code
        self._details = details

    def code(self):
        return self._code

    def details(self):
        return self._details


def _refused_by_the_datasource(details):
    """Patch the searcher stub so that every QueryParser call is refused with ``details``."""
    stub = patch("app.external_services.grpc.grpc_client.searcher_pb2_grpc.SearcherStub")
    channel = patch("app.external_services.grpc.grpc_client.grpc.insecure_channel")
    return stub, channel, _RpcError(grpc.StatusCode.INVALID_ARGUMENT, details)


def _discovery(messages, info: AgentInfo) -> ModelResponse:
    """The Discovery searches the question."""
    return ModelResponse(parts=[ToolCallPart("retriever", {"question": "cosa mostra?"})])


async def _orchestrator(messages, info: AgentInfo):
    """The orchestrator, which streams, delegates the question to the Discovery."""
    yield {0: DeltaToolCall(name="discover", json_args='{"question": "cosa mostra?"}')}


def _turn(monkeypatch, *, search_text, retrieve_type="HYBRID"):
    """The events of a whole turn whose searches reach a datasource that refuses the image."""

    async def safe(**_):
        return guardrails.SAFE

    async def no_domains(**_):
        return [], []

    monkeypatch.setattr(guardrails, "input_guardrail", safe)
    monkeypatch.setattr(intent, "detect_domains", no_domains)
    monkeypatch.setattr(
        entrypoint, "build_model",lambda _: FunctionModel(_discovery, stream_function=_orchestrator)
    )
    monkeypatch.setattr(retrieval, "get_opensearch_client", lambda host: MagicMock())

    async def collect():
        return [
            json.loads(event)
            async for event in entrypoint.get_agentic_rag(
                rag_type="CHAT_RAG",
                search_query=None,
                datasource_ids=None,
                after_key=None,
                suggest_keyword=None,
                suggestion_category_id=None,
                jwt=None,
                extra=None,
                sort=None,
                sort_after_key=None,
                language=None,
                search_text=search_text,
                chat_id=None,
                user_id=None,
                tenant_id="t1",
                retrieve_from_uploaded_documents=False,
                chat_history=None,
                timestamp=None,
                chat_sequence_number=1,
                rag_configuration={},
                llm_configuration={"retrieve_type": retrieve_type, "context_window": 100_000},
                guardrails_configuration={},
                opensearch_host="http://os",
                grpc_host_embedding="em:9000",
                grpc_host_datasource="ds:9000",
                media=IMAGE,
            )
        ]

    stub, channel, error = _refused_by_the_datasource(CORE_DETAIL)
    with stub as mock_stub, channel:
        mock_stub.return_value.QueryParser.side_effect = error
        events = asyncio.run(collect())
    return events, mock_stub.return_value.QueryParser


@pytest.mark.parametrize("search_text", ["", "cosa mostra questa foto?"], ids=["alone", "text"])
def test_the_user_understands_why_the_image_is_refused(monkeypatch, caplog, search_text):
    with caplog.at_level(logging.INFO, logger="app"):
        events, query_parser = _turn(monkeypatch, search_text=search_text)

    # the image reached the datasource on the hybrid token of the bucket
    token = query_parser.call_args.args[0].searchQuery[0]
    assert token.tokenType == "HYBRID"
    assert token.HasField("media")

    assert events[-1] == {
        "chunk": entrypoint.UNEXPECTED_ERROR_MESSAGE,
        "type": "ERROR",
        "message": retrieval.MEDIA_NEEDS_VECTOR_SEARCH_MESSAGE,
    }
    assert CORE_DETAIL not in json.dumps(events)
    assert CORE_DETAIL in caplog.text


def test_another_refusal_of_the_image_keeps_the_reason_of_the_core(monkeypatch):
    # only the refusal of an image on a token that is not KNN gets the message of the module:
    # an image the core refuses for itself, on a KNN token, keeps its reason
    details = "media.contentType must be image/*, got application/pdf"
    monkeypatch.setattr(retrieval, "get_opensearch_client", lambda host: MagicMock())
    stub, channel, error = _refused_by_the_datasource(details)

    with stub as mock_stub, channel, pytest.raises(HTTPException) as raised:
        mock_stub.return_value.QueryParser.side_effect = error
        retrieval.retrieve_documents(
            query="foto",
            search_text="foto",
            retrieve_type="KNN",
            tenant_id="t1",
            opensearch_host="http://os",
            grpc_host="ds:9000",
            context_window=100_000,
            range_values=[0, 5],
            media=IMAGE,
        )

    assert raised.value.status_code == 400
    assert raised.value.detail == details
