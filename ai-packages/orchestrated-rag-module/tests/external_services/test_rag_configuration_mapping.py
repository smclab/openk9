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

"""get_rag_configuration asks the datasource for one tenant and one RAG type,
and flattens the answer into the configuration dict the graph reads.

Every response field and every jsonConfig key lands on its own output key; a
key absent from jsonConfig falls back to its documented default, so a tenant
that configures nothing still gets a working, guarded pipeline.

A typed section of the response wins over the jsonConfig keys it replaces; a
core that does not send the section leaves them to the jsonConfig.
"""

from unittest.mock import MagicMock, patch

import grpc
import pytest
from fastapi import HTTPException
from google.protobuf.struct_pb2 import Struct

from app.external_services.grpc import grpc_client
from app.external_services.grpc.searcher import searcher_pb2

FULL_JSON_CONFIG = {
    "rerank": True,
    "metadata": {"source": "kb"},
    "analyze_query_prompt": "analizza la domanda",
    "enable_real_time_evaluation": True,
    "bypass_rag": True,
    "answer_only_with_context": False,
    "score_threshold": 0.45,
    "enable_input_guardrail": False,
    "input_guardrail_threshold": 0.8,
    "input_guardrail_provider": "aws_bedrock",
    "input_guardrail_aws_bedrock": {"guardrail_id": "in-bedrock"},
    "input_guardrail_google_model_armor": {"template_id": "in-armor"},
    "input_guardrail_openai_moderation": {"model": "in-moderation"},
    "enable_output_guardrail": False,
    "output_guardrail_type": 3,
    "output_guardrail_chunk_interval": 25,
    "output_guardrail_threshold": 0.6,
    "output_guardrail_provider": "google_model_armor",
    "output_guardrail_aws_bedrock": {"guardrail_id": "out-bedrock"},
    "output_guardrail_google_model_armor": {"template_id": "out-armor"},
    "output_guardrail_openai_moderation": {"model": "out-moderation"},
    "scope_gate_prefix_chars": 600,
    "scope_gate_domain_description": "corsi Liferay",
    "scope_gate_redirect_message": "Solo corsi Liferay.",
    "domain_threshold": 0.9,
    "guardrail_categories": ["violence", "hate"],
    "max_iterations": 2,
    "enable_verifier": True,
    "verify_unanswerable": True,
    "mcp_servers": [{"name": "hr", "url": "http://hr/mcp", "tools": ["get_balance"]}],
    "parallel_discovery": True,
    "max_parallel_subtasks": 4,
    "enable_intent_detection": False,
    "orchestrator_prompt": "cita sempre il bando",
    "discovery_prompt": "cerca anche gli allegati",
}


def _response(json_config):
    struct = Struct()
    struct.update(json_config)
    return searcher_pb2.GetRAGConfigurationsResponse(
        name="rag-1",
        chunkWindow=3,
        reformulate=True,
        prompt="usa il contesto",
        promptNoRag="rispondi da solo",
        ragToolDescription="cerca nei documenti",
        rephrasePrompt="riformula",
        jsonConfig=struct,
        enableConversationTitle=True,
        range=[0, 7],
    )


def _get_rag_configuration(get_rag_configurations, rag_type="CHAT_RAG"):
    """Call get_rag_configuration against a stub, returning the configuration
    and the stub so the request it received can be checked."""
    stub = MagicMock()
    stub.GetRAGConfigurations = get_rag_configurations

    with (
        patch.object(grpc_client.grpc, "insecure_channel") as channel,
        patch.object(
            grpc_client.searcher_pb2_grpc, "SearcherStub", return_value=stub
        ) as stub_class,
    ):
        configuration = grpc_client.get_rag_configuration(
            grpc_host="localhost:50051",
            tenant_id="tenant-1",
            rag_type=rag_type,
        )

    channel.assert_called_once_with("localhost:50051")
    stub_class.assert_called_once_with(channel.return_value.__enter__.return_value)
    return configuration, stub


def test_every_field_and_json_key_reaches_its_output_key():
    configuration, _ = _get_rag_configuration(
        MagicMock(return_value=_response(FULL_JSON_CONFIG))
    )

    assert configuration == {
        "prompt": "usa il contesto",
        "prompt_no_rag": "rispondi da solo",
        "rephrase_prompt": "riformula",
        "rag_tool_description": "cerca nei documenti",
        "analyze_query_prompt": "analizza la domanda",
        "enable_real_time_evaluation": True,
        "chunk_window": 3,
        "reformulate": True,
        "enable_conversation_title": True,
        "bypass_rag": True,
        "answer_only_with_context": False,
        "score_threshold": 0.45,
        "range_values": [0, 7],
        "rerank": True,
        "metadata": {"source": "kb"},
        "guardrails_configuration": {
            "input_guardrail": {
                "enable_input_guardrail": False,
                "input_guardrail_threshold": 0.8,
                "input_guardrail_provider": "aws_bedrock",
                "input_guardrail_aws_bedrock": {"guardrail_id": "in-bedrock"},
                "input_guardrail_google_model_armor": {"template_id": "in-armor"},
                "input_guardrail_openai_moderation": {"model": "in-moderation"},
                "input_guardrail_default_response": "",
            },
            "output_guardrail": {
                "enable_output_guardrail": False,
                "output_guardrail_type": 3,
                # 25 stream pieces of four characters
                "output_guardrail_chunk_interval": 100,
                "output_guardrail_threshold": 0.6,
                "output_guardrail_provider": "google_model_armor",
                "output_guardrail_aws_bedrock": {"guardrail_id": "out-bedrock"},
                "output_guardrail_google_model_armor": {"template_id": "out-armor"},
                "output_guardrail_openai_moderation": {"model": "out-moderation"},
                "scope_gate_prefix_chars": 600,
                "scope_gate_domain_description": "corsi Liferay",
                "scope_gate_redirect_message": "Solo corsi Liferay.",
                "output_guardrail_default_response": "",
            },
            "guardrail_categories": ["violence", "hate"],
        },
        "domain_threshold": 0.9,
        "max_iterations": 2,
        "enable_verifier": True,
        "verify_unanswerable": True,
        "mcp_servers": [{"name": "hr", "url": "http://hr/mcp", "tools": ["get_balance"]}],
        "parallel_discovery": True,
        "max_parallel_subtasks": 4,
        "enable_intent_detection": False,
        "llm_candidates": None,
        "intent_domains": [],
        "orchestrator_prompt": "cita sempre il bando",
        "discovery_prompt": "cerca anche gli allegati",
    }


def test_an_empty_json_config_yields_the_defaults():
    configuration, _ = _get_rag_configuration(MagicMock(return_value=_response({})))

    assert configuration == {
        "prompt": "usa il contesto",
        "prompt_no_rag": "rispondi da solo",
        "rephrase_prompt": "riformula",
        "rag_tool_description": "cerca nei documenti",
        "analyze_query_prompt": "",
        "enable_real_time_evaluation": False,
        "chunk_window": 3,
        "reformulate": True,
        "enable_conversation_title": True,
        "bypass_rag": False,
        "answer_only_with_context": True,
        "score_threshold": 0.3,
        "range_values": [0, 7],
        # no default: the graph reads their absence as "not configured"
        "rerank": None,
        "metadata": None,
        "guardrails_configuration": {
            "input_guardrail": {
                "enable_input_guardrail": True,
                "input_guardrail_threshold": 0,
                "input_guardrail_provider": "",
                "input_guardrail_aws_bedrock": {},
                "input_guardrail_google_model_armor": {},
                "input_guardrail_openai_moderation": {},
                "input_guardrail_default_response": "",
            },
            "output_guardrail": {
                "enable_output_guardrail": True,
                "output_guardrail_type": 1,
                "output_guardrail_chunk_interval": 40,
                "output_guardrail_threshold": 0,
                "output_guardrail_provider": "",
                "output_guardrail_aws_bedrock": {},
                "output_guardrail_google_model_armor": {},
                "output_guardrail_openai_moderation": {},
                "scope_gate_prefix_chars": 250,
                "scope_gate_domain_description": "",
                "scope_gate_redirect_message": (
                    "Posso aiutarti solo su temi di questo dominio."
                ),
                "output_guardrail_default_response": "",
            },
            "guardrail_categories": [],
        },
        "domain_threshold": 0.7,
        # no default: without it the turn has no request limit
        "max_iterations": None,
        "enable_verifier": False,
        "verify_unanswerable": False,
        "mcp_servers": [],
        "parallel_discovery": False,
        # no default here: resolve_max_parallel_subtasks applies 3
        "max_parallel_subtasks": None,
        # off until the admin turns it on
        "enable_intent_detection": False,
        "llm_candidates": None,
        "intent_domains": [],
        "orchestrator_prompt": None,
        "discovery_prompt": None,
    }


@pytest.mark.parametrize("rag_type", ["CHAT_RAG", "CHAT_RAG_TOOL", "SIMPLE_GENERATE"])
def test_the_request_names_the_tenant_and_the_rag_type(rag_type):
    _, stub = _get_rag_configuration(
        MagicMock(return_value=_response({})), rag_type=rag_type
    )

    stub.GetRAGConfigurations.assert_called_once_with(
        searcher_pb2.GetRAGConfigurationsRequest(tenantId="tenant-1", ragType=rag_type)
    )


class _RpcError(grpc.RpcError):
    def details(self):
        return "unavailable"


@pytest.mark.parametrize("failure", [_RpcError(), ValueError("broken answer")])
def test_any_failure_is_an_opaque_internal_error(failure):
    with pytest.raises(HTTPException) as error:
        _get_rag_configuration(MagicMock(side_effect=failure))

    assert error.value.status_code == 500
    assert error.value.detail == grpc_client.UNEXPECTED_ERROR_MESSAGE


def _struct(values):
    struct = Struct()
    struct.update(values)
    return struct


def _sections(**overrides):
    """Every typed section, with the values the jsonConfig tests use."""
    sections = {
        "prompts": searcher_pb2.RAGPrompts(
            prompt="usa il contesto",
            promptNoRag="rispondi da solo",
            rephrasePrompt="riformula",
            analyzeQueryPrompt="analizza la domanda",
            routerPrompt="cerca nei documenti",
            orchestratorInstructions="cita sempre il bando",
            discoveryInstructions="cerca anche gli allegati",
        ),
        "retrieval": searcher_pb2.RAGRetrieval(
            rangeStart=0,
            rangeEnd=7,
            chunkWindow=3,
            scoreCutoffRatio=0.45,
            rerank=True,
            metadataMapping=_struct({"source": "kb"}),
        ),
        "behaviour": searcher_pb2.RAGBehaviour(
            reformulate=True,
            bypassRag=True,
            answerOnlyWithContext=False,
            enableConversationTitle=True,
            enableRealTimeEvaluation=True,
        ),
        "orchestration": searcher_pb2.RAGOrchestration(
            maxIterations=2,
            verifierEnabled=True,
            parallelDiscovery=True,
            maxParallelSubtasks=4,
        ),
        "inputGuardrail": searcher_pb2.InputGuardrail(enabled=False, threshold=0.8),
        "outputGuardrail": searcher_pb2.OutputGuardrail(
            enabled=False,
            mode=searcher_pb2.OUTPUT_GUARDRAIL_MODE_SCOPE_GATE,
            chunkIntervalChars=100,
            threshold=0.6,
            scopeGatePrefixChars=600,
            scopeGateDomainDescription="corsi Liferay",
            scopeGateRedirectMessage="Solo corsi Liferay.",
        ),
        "intentDetection": searcher_pb2.IntentDetection(enabled=False, threshold=0.9),
    }
    sections.update(overrides)
    return sections


# The jsonConfig a core without the typed sections sends for _sections().
EQUIVALENT_JSON_CONFIG = {
    "rerank": True,
    "metadata": {"source": "kb"},
    "analyze_query_prompt": "analizza la domanda",
    "enable_real_time_evaluation": True,
    "bypass_rag": True,
    "answer_only_with_context": False,
    "score_threshold": 0.45,
    "enable_input_guardrail": False,
    "input_guardrail_threshold": 0.8,
    "input_guardrail_provider": "",
    "enable_output_guardrail": False,
    "output_guardrail_type": 3,
    "output_guardrail_chunk_interval": 25,
    "output_guardrail_threshold": 0.6,
    "output_guardrail_provider": "",
    "scope_gate_prefix_chars": 600,
    "scope_gate_domain_description": "corsi Liferay",
    "scope_gate_redirect_message": "Solo corsi Liferay.",
    "enable_intent_detection": False,
    "domain_threshold": 0.9,
    "guardrail_categories": [
        {"name": "violence", "description": "violenza", "response": ""}
    ],
    "max_iterations": 2,
    "enable_verifier": True,
    "parallel_discovery": True,
    "max_parallel_subtasks": 4,
    "orchestrator_prompt": "cita sempre il bando",
    "discovery_prompt": "cerca anche gli allegati",
}


def _typed_response(json_config=None, **fields):
    response = _response(json_config or {})
    for name, value in fields.items():
        if isinstance(value, list):
            getattr(response, name).extend(value)
        else:
            getattr(response, name).CopyFrom(value)
    return response


def _configuration_of(response):
    configuration, _ = _get_rag_configuration(MagicMock(return_value=response))
    return configuration


def test_the_sections_and_the_equivalent_json_config_give_the_same_configuration():
    typed = _configuration_of(
        _typed_response(
            guardrailCategories=[
                searcher_pb2.GuardrailCategory(name="violence", description="violenza")
            ],
            **_sections(),
        )
    )
    legacy = _configuration_of(_response(EQUIVALENT_JSON_CONFIG))

    assert typed == legacy


def test_a_typed_field_wins_over_the_json_config():
    response = _typed_response(
        {"output_guardrail_threshold": 0.2, "score_threshold": 0.1},
        **_sections(),
    )

    configuration = _configuration_of(response)

    output_guardrail = configuration["guardrails_configuration"]["output_guardrail"]
    assert output_guardrail["output_guardrail_threshold"] == pytest.approx(0.6)
    assert configuration["score_threshold"] == pytest.approx(0.45)


def test_without_the_sections_the_json_config_is_read():
    configuration = _configuration_of(_response({"enable_input_guardrail": False}))

    input_guardrail = configuration["guardrails_configuration"]["input_guardrail"]
    assert input_guardrail["enable_input_guardrail"] is False


def test_the_renamed_fields_are_read_from_their_new_name():
    response = _typed_response(
        {"score_threshold": 0.9},
        prompts=searcher_pb2.RAGPrompts(routerPrompt="cerca nei bandi"),
        retrieval=searcher_pb2.RAGRetrieval(scoreCutoffRatio=0),
        outputGuardrail=searcher_pb2.OutputGuardrail(
            mode=searcher_pb2.OUTPUT_GUARDRAIL_MODE_STREAMING
        ),
    )

    configuration = _configuration_of(response)

    assert configuration["rag_tool_description"] == "cerca nei bandi"
    # 0 disables the cut and must not fall back to the jsonConfig
    assert configuration["score_threshold"] == 0
    output_guardrail = configuration["guardrails_configuration"]["output_guardrail"]
    assert output_guardrail["output_guardrail_type"] == 2


@pytest.mark.parametrize(
    ("chars", "interval"), [(100, 100), (41, 41), (1, 1), (0, 40), (-5, 40)]
)
def test_the_check_interval_in_characters_is_kept_or_defaults(chars, interval):
    response = _typed_response(
        outputGuardrail=searcher_pb2.OutputGuardrail(chunkIntervalChars=chars)
    )

    configuration = _configuration_of(response)

    output_guardrail = configuration["guardrails_configuration"]["output_guardrail"]
    assert output_guardrail["output_guardrail_chunk_interval"] == interval


@pytest.mark.parametrize(
    ("pieces", "interval"),
    [
        (10, 40),
        (25, 100),
        (0, 40),
        # less than one character would cut the stream at 0, forever
        (0.2, 40),
        (0.25, 1),
        ("25", 100),
        ("venticinque", 40),
        (None, 40),
    ],
)
def test_the_json_config_interval_in_pieces_becomes_characters(pieces, interval):
    configuration = _configuration_of(
        _response({"output_guardrail_chunk_interval": pieces})
    )

    output_guardrail = configuration["guardrails_configuration"]["output_guardrail"]
    assert output_guardrail["output_guardrail_chunk_interval"] == interval
    # the jsonConfig numbers are floats, and the stream is cut at this index
    assert type(output_guardrail["output_guardrail_chunk_interval"]) is int


@pytest.mark.parametrize(
    ("side", "provider", "name", "block", "params"),
    [
        (
            "input",
            searcher_pb2.GuardrailProviderConfig(
                type=searcher_pb2.GUARDRAIL_PROVIDER_TYPE_OPENAI_MODERATION,
                apiKey="sk-moderation",
            ),
            "openai_moderation",
            "openai_moderation",
            {"api_key": "sk-moderation"},
        ),
        (
            "input",
            searcher_pb2.GuardrailProviderConfig(
                type=searcher_pb2.GUARDRAIL_PROVIDER_TYPE_AWS_BEDROCK,
                apiKey="bedrock-key",
                region="eu-north-1",
                model="eu.anthropic.claude-haiku-4-5",
                guardrailIdentifier="gr-1",
                guardrailVersion="2",
            ),
            "aws_bedrock",
            "aws_bedrock",
            {
                "guardrail_identifier": "gr-1",
                "guardrail_version": "2",
                "model": "eu.anthropic.claude-haiku-4-5",
                "region": "eu-north-1",
                "api_key": "bedrock-key",
            },
        ),
        (
            "input",
            searcher_pb2.GuardrailProviderConfig(
                type=searcher_pb2.GUARDRAIL_PROVIDER_TYPE_GOOGLE_MODEL_ARMOR,
                projectId="progetto",
                templateId="modello",
                region="europe-west4",
                googleCredentials=_struct({"type": "service_account"}),
            ),
            "google_model_armor",
            "google_model_armor",
            {
                "project_id": "progetto",
                "template_id": "modello",
                "region": "europe-west4",
                "google_credentials": {"type": "service_account"},
            },
        ),
        (
            "output",
            searcher_pb2.GuardrailProviderConfig(
                type=searcher_pb2.GUARDRAIL_PROVIDER_TYPE_GOOGLE_MODEL_ARMOR,
                projectId="progetto",
                templateId="modello",
                region="europe-west4",
            ),
            # an answer is checked with the response variant
            "google_model_armor_response",
            "google_model_armor",
            {
                "project_id": "progetto",
                "template_id": "modello",
                "region": "europe-west4",
            },
        ),
    ],
)
def test_the_provider_comes_from_the_section(side, provider, name, block, params):
    section_class = (
        searcher_pb2.InputGuardrail if side == "input" else searcher_pb2.OutputGuardrail
    )
    stale_blocks = {
        f"{side}_guardrail_provider": "aws_bedrock",
        f"{side}_guardrail_aws_bedrock": {"api_key": "vecchia"},
    }
    response = _typed_response(
        stale_blocks,
        **{f"{side}Guardrail": section_class(enabled=True, provider=provider)},
    )

    configuration = _configuration_of(response)

    guardrail = configuration["guardrails_configuration"][f"{side}_guardrail"]
    assert guardrail[f"{side}_guardrail_provider"] == name
    for other in ("aws_bedrock", "google_model_armor", "openai_moderation"):
        expected = params if other == block else {}
        assert guardrail[f"{side}_guardrail_{other}"] == expected


def test_without_a_provider_the_llm_of_the_tenant_classifies():
    response = _typed_response(
        {"input_guardrail_provider": "openai_moderation"},
        inputGuardrail=searcher_pb2.InputGuardrail(enabled=True),
    )

    configuration = _configuration_of(response)

    input_guardrail = configuration["guardrails_configuration"]["input_guardrail"]
    assert input_guardrail["input_guardrail_provider"] == ""
    assert input_guardrail["input_guardrail_openai_moderation"] == {}


def test_the_categories_of_the_tenant_win_over_the_json_config():
    response = _typed_response(
        {"guardrail_categories": [{"name": "vecchia", "description": ""}]},
        guardrailCategories=[
            searcher_pb2.GuardrailCategory(name="hate", description="odio"),
            searcher_pb2.GuardrailCategory(name="violence", description="violenza"),
        ],
    )

    configuration = _configuration_of(response)

    assert configuration["guardrails_configuration"]["guardrail_categories"] == [
        {"name": "hate", "description": "odio", "response": ""},
        {"name": "violence", "description": "violenza", "response": ""},
    ]


def test_without_categories_of_the_tenant_the_json_config_ones_are_read():
    categories = [{"name": "violence", "description": "violenza"}]

    configuration = _configuration_of(_response({"guardrail_categories": categories}))

    assert configuration["guardrails_configuration"]["guardrail_categories"] == (
        categories
    )


def test_the_intent_detection_section_and_the_domains_are_read():
    response = _typed_response(
        {"domain_threshold": 0.1, "enable_intent_detection": True},
        intentDetection=searcher_pb2.IntentDetection(
            enabled=False, threshold=0.8, llmCandidates=3
        ),
        intentDomains=[
            searcher_pb2.IntentDomain(name="bandi", description="bandi di gara")
        ],
    )

    configuration = _configuration_of(response)

    assert configuration["enable_intent_detection"] is False
    assert configuration["domain_threshold"] == pytest.approx(0.8)
    assert configuration["llm_candidates"] == 3
    assert configuration["intent_domains"] == [
        {"name": "bandi", "description": "bandi di gara"}
    ]


def test_unset_optional_fields_stay_unset():
    response = _typed_response(
        {"metadata": {"source": "kb"}},
        retrieval=searcher_pb2.RAGRetrieval(rangeEnd=7),
        intentDetection=searcher_pb2.IntentDetection(enabled=True),
    )

    configuration = _configuration_of(response)

    assert configuration["metadata"] is None
    assert configuration["llm_candidates"] is None


def test_the_orchestration_section_is_read():
    response = _typed_response(
        {"max_parallel_subtasks": 4, "parallel_discovery": False},
        orchestration=searcher_pb2.RAGOrchestration(
            parallelDiscovery=True, maxParallelSubtasks=2
        ),
    )

    configuration = _configuration_of(response)

    assert configuration["parallel_discovery"] is True
    assert configuration["max_parallel_subtasks"] == 2
    # unset: one retry and no cap on the LLM requests of the turn
    assert configuration["max_iterations"] is None


def test_unset_instructions_stay_unset():
    response = _typed_response(
        {"orchestrator_prompt": "vecchie istruzioni"},
        prompts=searcher_pb2.RAGPrompts(prompt="usa il contesto"),
    )

    configuration = _configuration_of(response)

    assert configuration["orchestrator_prompt"] is None
    assert configuration["discovery_prompt"] is None


def test_the_responses_of_the_guardrails_come_from_the_typed_fields():
    response = _typed_response(
        guardrailCategories=[
            searcher_pb2.GuardrailCategory(
                name="violence", description="violenza", response="Non posso."
            )
        ],
        inputGuardrail=searcher_pb2.InputGuardrail(defaultResponse="Domanda bloccata."),
        outputGuardrail=searcher_pb2.OutputGuardrail(
            defaultResponse="Risposta bloccata."
        ),
    )

    guardrails = _configuration_of(response)["guardrails_configuration"]

    assert guardrails["guardrail_categories"][0]["response"] == "Non posso."
    assert (
        guardrails["input_guardrail"]["input_guardrail_default_response"]
        == "Domanda bloccata."
    )
    assert (
        guardrails["output_guardrail"]["output_guardrail_default_response"]
        == "Risposta bloccata."
    )


def test_the_response_of_a_json_config_category_is_kept():
    categories = [{"name": "violence", "description": "violenza", "response": "No."}]

    configuration = _configuration_of(_response({"guardrail_categories": categories}))

    guardrails = configuration["guardrails_configuration"]
    assert guardrails["guardrail_categories"] == categories
    assert guardrails["input_guardrail"]["input_guardrail_default_response"] == ""
    assert guardrails["output_guardrail"]["output_guardrail_default_response"] == ""
