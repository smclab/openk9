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

import time

import grpc
from app.external_services.grpc.embedding import embedding_pb2, embedding_pb2_grpc
from app.external_services.grpc.searcher import searcher_pb2, searcher_pb2_grpc
from app.external_services.grpc.searcher.searcher_pb2 import SearchTokenRequest, Value
from app.utils.logger import get_logger
from fastapi import HTTPException, status
from google.protobuf import json_format
from google.protobuf.json_format import ParseDict

logger = get_logger(__name__)

UNEXPECTED_ERROR_MESSAGE = "Unexpected error"

# The indices this module creates map `vector` as a plain knn_vector, so both
# the indexed chunks and the queries stay float32.
VECTOR_DATA_TYPE = embedding_pb2.VECTOR_DATA_TYPE_FLOAT32


def query_parser(
    search_query,
    range_values,
    after_key,
    suggest_keyword,
    suggestion_category_id,
    tenant_id,
    jwt,
    extra,
    sort,
    sort_after_key,
    language,
    grpc_host,
):
    """Get opensearch query and index from grpc."""
    try:
        search_query_to_proto_list = []
        for query in search_query:
            search_query_to_proto = ParseDict(query, SearchTokenRequest())
            search_query_to_proto_list.append(search_query_to_proto)

        for option in extra:
            extra[option] = ParseDict({"value": extra[option]}, Value())

        with grpc.insecure_channel(grpc_host) as channel:
            stub = searcher_pb2_grpc.SearcherStub(channel)
            response = stub.QueryParser(
                searcher_pb2.QueryParserRequest(
                    searchQuery=search_query_to_proto_list,
                    range=range_values,
                    afterKey=after_key,
                    suggestKeyword=suggest_keyword,
                    suggestionCategoryId=suggestion_category_id,
                    tenantId=tenant_id,
                    jwt=jwt,
                    extra=extra,
                    sort=sort,
                    sortAfterKey=sort_after_key,
                    language=language,
                )
            )

        query = response.query
        query_parameters = response.queryParameters
        index_name = response.indexName

        configuration = {
            "query": query,
            "query_parameters": query_parameters,
            "index_name": index_name,
        }

        return configuration

    except grpc.RpcError as e:
        error_message = f"QueryParser gRPC communication failed: {e.details()}"
        logger.error(error_message)
        # The datasource is the authority on what a query may contain, and it
        # answers INVALID_ARGUMENT when it refuses one. That is the caller's
        # fault, not an internal failure, so its reason is forwarded instead of
        # being flattened into an opaque 500.
        if e.code() == grpc.StatusCode.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=e.details(),
            ) from e
    except Exception as e:
        logger.error(f"{UNEXPECTED_ERROR_MESSAGE} : {e}")
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=UNEXPECTED_ERROR_MESSAGE,
    )


# Characters of answer between two checks of the output guardrail, when the RAG
# configuration gives none.
DEFAULT_CHUNK_INTERVAL_CHARS = 40
# The jsonConfig gives the interval in stream pieces, counted as four characters
# each, as the migration to the typed sections does.
LEGACY_CHARS_PER_CHUNK = 4

GUARDRAIL_PROVIDER_BLOCKS = ("aws_bedrock", "google_model_armor", "openai_moderation")


def _chunk_interval_chars(value, chars_per_unit=1):
    """Characters between two checks of the output guardrail, from ``value`` units of
    ``chars_per_unit`` characters each.

    An integer of at least one, since the stream is cut at it: the jsonConfig gives its
    numbers as floats, and may give anything. A value that is not a number, or that
    makes less than one character, gives the default."""
    try:
        chars = int(float(value) * chars_per_unit)
    except (TypeError, ValueError, OverflowError):
        logger.warning(
            f"output guardrail check interval {value!r} is not a number: "
            f"{DEFAULT_CHUNK_INTERVAL_CHARS} characters used"
        )
        return DEFAULT_CHUNK_INTERVAL_CHARS
    return chars if chars > 0 else DEFAULT_CHUNK_INTERVAL_CHARS


def _optional(message, field):
    return getattr(message, field) if message.HasField(field) else None


def _guardrail_provider(section, side):
    """The provider of a typed guardrail section, as the jsonConfig carries it:
    the provider name and one block per provider, filled only for the chosen one.

    Without a provider the LLM of the tenant classifies. Model Armor checks an
    answer with its response variant.
    """
    provider_keys = {f"{side}_guardrail_provider": ""}
    for block in GUARDRAIL_PROVIDER_BLOCKS:
        provider_keys[f"{side}_guardrail_{block}"] = {}
    if not section.HasField("provider"):
        return provider_keys

    provider = section.provider
    if provider.type == searcher_pb2.GUARDRAIL_PROVIDER_TYPE_AWS_BEDROCK:
        block = "aws_bedrock"
        name = block
        params = {
            "guardrail_identifier": _optional(provider, "guardrailIdentifier"),
            "guardrail_version": _optional(provider, "guardrailVersion"),
            "model": _optional(provider, "model"),
            "region": _optional(provider, "region"),
            "api_key": _optional(provider, "apiKey"),
        }
    elif provider.type == searcher_pb2.GUARDRAIL_PROVIDER_TYPE_GOOGLE_MODEL_ARMOR:
        block = "google_model_armor"
        name = "google_model_armor_response" if side == "output" else block
        params = {
            "project_id": _optional(provider, "projectId"),
            "template_id": _optional(provider, "templateId"),
            "region": _optional(provider, "region"),
        }
        if provider.HasField("googleCredentials"):
            params["google_credentials"] = json_format.MessageToDict(
                provider.googleCredentials
            )
    else:
        block = "openai_moderation"
        name = block
        params = {"api_key": _optional(provider, "apiKey")}

    provider_keys[f"{side}_guardrail_provider"] = name
    provider_keys[f"{side}_guardrail_{block}"] = params
    return provider_keys


def _named_entries(entries):
    """Guardrail categories or intent domains of the tenant, as name/description."""
    return [{"name": entry.name, "description": entry.description} for entry in entries]


def _guardrail_categories(entries):
    """Guardrail categories of the tenant, with the response shown when one blocks."""
    return [
        {
            "name": entry.name,
            "description": entry.description,
            "response": entry.response,
        }
        for entry in entries
    ]


def get_rag_configuration(grpc_host, tenant_id, rag_type):
    """
    Retrieve RAG (Retrieval-Augmented Generation) configuration from gRPC service.

    This function communicates with a gRPC service to fetch RAG-specific configuration
    for a particular virtual host/tenant and RAG type, including prompts, chunking settings,
    and retrieval parameters.

    :param grpc_host: gRPC server host address for the configuration service
    :type grpc_host: str
    :param tenant_id: Virtual host identifier for tenant-specific configuration
    :type tenant_id: str
    :param rag_type: Type of RAG configuration to retrieve (e.g., "CHAT_RAG", "DOCUMENT_RAG")
    :type rag_type: str

    :return: Dictionary containing complete RAG configuration for the specified type and tenant
    :rtype: dict

    :raises HTTPException 500: If gRPC communication fails or unexpected error occurs

    :Example:

    .. code-block:: python

        config = get_rag_configuration(
            grpc_host="localhost:50051",
            tenant_id="tenant1.example.com",
            rag_type="CHAT_RAG"
        )

        # Returns:
        # {
        #     "prompt": "You are a helpful assistant...",
        #     "prompt_no_rag": "Answer based on your knowledge...",
        #     "rephrase_prompt": "Rephrase the following question...",
        #     "rag_tool_description": "Searches through documents...",
        #     "chunk_window": 512,
        #     "reformulate": True,
        #     "rerank": False,
        #     "metadata": {}
        # }

    .. note::
        - Supports different RAG types for various use cases
        - Configuration is tenant-specific based on tenant_id
        - Includes multiple prompt templates for different scenarios
        - Handles document chunking and retrieval optimization
        - Converts protobuf JSON configuration to Python dictionary
        - Reads each typed section of the response; a section the core does not
          send yet falls back to the jsonConfig keys, with their defaults
        - Supports metadata for extended configuration options

    .. warning::
        - gRPC communication failures will result in HTTP 500 errors
        - Ensure gRPC server is running and accessible at grpc_host
        - Virtual host must correspond to a configured tenant with RAG settings
        - RAG type must match available configurations on the server

    .. seealso::
        - :class:`searcher_pb2.GetRAGConfigurationsRequest` gRPC request message
        - :class:`searcher_pb2_grpc.SearcherStub` gRPC service stub
        - :func:`json_format.MessageToDict` for protobuf to dictionary conversion
        - :func:`get_llm_configuration` For retrieving LLM-specific configurations

    Configuration Dictionary Fields:
        * **prompt** (str): Primary prompt template for RAG-enhanced responses
        * **prompt_no_rag** (str): Prompt template for when the RAG tool is not called
        * **rephrase_prompt** (str): Prompt template for query rephrasing
        * **rag_tool_description** (str): Description of the RAG tool for RAG as tool
        * **chunk_window** (int): Size of text chunks for document processing and retrieval
        * **reformulate** (bool): Whether to enable query reformulation for better retrieval
        * **enable_conversation_title** (bool): Whether to enable conversation title
        * **rerank** (bool): Whether to enable re-ranking of retrieved results
        * **metadata** (dict): Additional metadata
    """
    try:
        with grpc.insecure_channel(grpc_host) as channel:
            stub = searcher_pb2_grpc.SearcherStub(channel)
            response = stub.GetRAGConfigurations(
                searcher_pb2.GetRAGConfigurationsRequest(
                    tenantId=tenant_id, ragType=rag_type
                )
            )

        json_config = json_format.MessageToDict(response.jsonConfig)

        # Each typed section wins over the jsonConfig; a core that does not send
        # the section yet leaves the values to the jsonConfig, with their defaults.
        if response.HasField("prompts"):
            prompts = response.prompts
            prompt = prompts.prompt
            prompt_no_rag = prompts.promptNoRag
            rephrase_prompt = prompts.rephrasePrompt
            rag_tool_description = prompts.routerPrompt
            analyze_query_prompt = prompts.analyzeQueryPrompt
            orchestrator_prompt = _optional(prompts, "orchestratorInstructions")
            discovery_prompt = _optional(prompts, "discoveryInstructions")
        else:
            prompt = response.prompt
            prompt_no_rag = response.promptNoRag
            rephrase_prompt = response.rephrasePrompt
            rag_tool_description = response.ragToolDescription
            analyze_query_prompt = json_config.get("analyze_query_prompt", "")
            orchestrator_prompt = json_config.get("orchestrator_prompt")
            discovery_prompt = json_config.get("discovery_prompt")

        if response.HasField("retrieval"):
            retrieval = response.retrieval
            chunk_window = retrieval.chunkWindow
            range_values = [retrieval.rangeStart, retrieval.rangeEnd]
            score_threshold = retrieval.scoreCutoffRatio
            rerank = retrieval.rerank
            metadata = (
                json_format.MessageToDict(retrieval.metadataMapping)
                if retrieval.HasField("metadataMapping")
                else None
            )
        else:
            chunk_window = response.chunkWindow
            range_values = response.range
            score_threshold = json_config.get("score_threshold", 0.3)
            rerank = json_config.get("rerank")
            metadata = json_config.get("metadata")

        if response.HasField("behaviour"):
            behaviour = response.behaviour
            reformulate = behaviour.reformulate
            enable_conversation_title = behaviour.enableConversationTitle
            enable_real_time_evaluation = behaviour.enableRealTimeEvaluation
            bypass_rag = behaviour.bypassRag
            answer_only_with_context = behaviour.answerOnlyWithContext
        else:
            reformulate = response.reformulate
            enable_conversation_title = response.enableConversationTitle
            enable_real_time_evaluation = json_config.get(
                "enable_real_time_evaluation", False
            )
            bypass_rag = json_config.get("bypass_rag", False)
            answer_only_with_context = json_config.get("answer_only_with_context", True)

        if response.HasField("orchestration"):
            orchestration = response.orchestration
            max_iterations = _optional(orchestration, "maxIterations")
            enable_verifier = orchestration.verifierEnabled
            parallel_discovery = orchestration.parallelDiscovery
            max_parallel_subtasks = orchestration.maxParallelSubtasks
        else:
            max_iterations = json_config.get("max_iterations")
            enable_verifier = json_config.get("enable_verifier", False)
            parallel_discovery = json_config.get("parallel_discovery", False)
            max_parallel_subtasks = json_config.get("max_parallel_subtasks")

        if response.HasField("inputGuardrail"):
            section = response.inputGuardrail
            input_guardrail = {
                "enable_input_guardrail": section.enabled,
                "input_guardrail_threshold": section.threshold,
                **_guardrail_provider(section, "input"),
                "input_guardrail_default_response": section.defaultResponse,
            }
        else:
            input_guardrail = {
                "enable_input_guardrail": json_config.get(
                    "enable_input_guardrail", True
                ),
                "input_guardrail_threshold": json_config.get(
                    "input_guardrail_threshold", 0
                ),
                "input_guardrail_provider": json_config.get(
                    "input_guardrail_provider", ""
                ),
                "input_guardrail_aws_bedrock": json_config.get(
                    "input_guardrail_aws_bedrock", {}
                ),
                "input_guardrail_google_model_armor": json_config.get(
                    "input_guardrail_google_model_armor", {}
                ),
                "input_guardrail_openai_moderation": json_config.get(
                    "input_guardrail_openai_moderation", {}
                ),
                # the jsonConfig has no default response: the fixed message
                "input_guardrail_default_response": "",
            }

        if response.HasField("outputGuardrail"):
            section = response.outputGuardrail
            output_guardrail = {
                "enable_output_guardrail": section.enabled,
                "output_guardrail_type": section.mode,
                "output_guardrail_chunk_interval": _chunk_interval_chars(
                    section.chunkIntervalChars
                ),
                "output_guardrail_threshold": section.threshold,
                **_guardrail_provider(section, "output"),
                "scope_gate_prefix_chars": section.scopeGatePrefixChars,
                "scope_gate_domain_description": section.scopeGateDomainDescription,
                "scope_gate_redirect_message": section.scopeGateRedirectMessage,
                "output_guardrail_default_response": section.defaultResponse,
            }
        else:
            output_guardrail = {
                "enable_output_guardrail": json_config.get(
                    "enable_output_guardrail", True
                ),
                "output_guardrail_type": json_config.get("output_guardrail_type", 1),
                "output_guardrail_chunk_interval": _chunk_interval_chars(
                    json_config.get("output_guardrail_chunk_interval", 10),
                    LEGACY_CHARS_PER_CHUNK,
                ),
                "output_guardrail_threshold": json_config.get(
                    "output_guardrail_threshold", 0
                ),
                "output_guardrail_provider": json_config.get(
                    "output_guardrail_provider", ""
                ),
                "output_guardrail_aws_bedrock": json_config.get(
                    "output_guardrail_aws_bedrock", {}
                ),
                "output_guardrail_google_model_armor": json_config.get(
                    "output_guardrail_google_model_armor", {}
                ),
                "output_guardrail_openai_moderation": json_config.get(
                    "output_guardrail_openai_moderation", {}
                ),
                "scope_gate_prefix_chars": json_config.get(
                    "scope_gate_prefix_chars", 250
                ),
                "scope_gate_domain_description": json_config.get(
                    "scope_gate_domain_description", ""
                ),
                "scope_gate_redirect_message": json_config.get(
                    "scope_gate_redirect_message",
                    "Posso aiutarti solo su temi di questo dominio.",
                ),
                "output_guardrail_default_response": "",
            }

        if response.HasField("intentDetection"):
            intent_detection = response.intentDetection
            enable_intent_detection = intent_detection.enabled
            domain_threshold = intent_detection.threshold
            llm_candidates = (
                intent_detection.llmCandidates
                if intent_detection.HasField("llmCandidates")
                else None
            )
        else:
            enable_intent_detection = json_config.get("enable_intent_detection", False)
            domain_threshold = json_config.get("domain_threshold", 0.7)
            llm_candidates = None

        guardrail_categories = _guardrail_categories(
            response.guardrailCategories
        ) or json_config.get("guardrail_categories", [])

        guardrails_configuration = {
            "input_guardrail": input_guardrail,
            "output_guardrail": output_guardrail,
            "guardrail_categories": guardrail_categories,
        }

        configuration = {
            "prompt": prompt,
            "prompt_no_rag": prompt_no_rag,
            "rephrase_prompt": rephrase_prompt,
            "rag_tool_description": rag_tool_description,
            "analyze_query_prompt": analyze_query_prompt,
            "enable_real_time_evaluation": enable_real_time_evaluation,
            "chunk_window": chunk_window,
            "reformulate": reformulate,
            "enable_conversation_title": enable_conversation_title,
            "bypass_rag": bypass_rag,
            "answer_only_with_context": answer_only_with_context,
            "score_threshold": score_threshold,
            "range_values": range_values,
            "rerank": rerank,
            "metadata": metadata,
            "guardrails_configuration": guardrails_configuration,
            "domain_threshold": domain_threshold,
            "max_iterations": max_iterations,
            "enable_verifier": enable_verifier,
            # no typed field yet: the key comes from the jsonConfig, which the core still sends
            "verify_unanswerable": json_config.get("verify_unanswerable", False),
            # MCP servers of the tenant (#2797): from the jsonConfig until the core sends a section
            "mcp_servers": json_config.get("mcp_servers", []),
            "parallel_discovery": parallel_discovery,
            "max_parallel_subtasks": max_parallel_subtasks,
            "enable_intent_detection": enable_intent_detection,
            "llm_candidates": llm_candidates,
            "intent_domains": _named_entries(response.intentDomains),
            "orchestrator_prompt": orchestrator_prompt,
            "discovery_prompt": discovery_prompt,
        }

        return configuration

    except grpc.RpcError as e:
        error_message = f"GetRAGConfigurations gRPC communication failed: {e.details()}"
        logger.error(error_message)
    except Exception as e:
        logger.error(f"{UNEXPECTED_ERROR_MESSAGE} : {e}")
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=UNEXPECTED_ERROR_MESSAGE,
    )


def get_llm_configuration(grpc_host, tenant_id):
    """Get llm configuration from grpc."""
    try:
        with grpc.insecure_channel(grpc_host) as channel:
            stub = searcher_pb2_grpc.SearcherStub(channel)
            response = stub.GetLLMConfigurations(
                searcher_pb2.GetLLMConfigurationsRequest(
                    tenantId=tenant_id,
                )
            )

        api_url = response.apiUrl
        api_key = response.apiKey
        retrieve_type = response.retrieveType
        context_window = response.contextWindow
        retrieve_citations = response.retrieveCitations
        model_type = response.providerModel.provider
        model = response.providerModel.model
        json_config = json_format.MessageToDict(response.jsonConfig)
        rerank = json_config.get("rerank")
        watsonx_project_id = json_config.get("watsonx_project_id")
        chat_vertex_ai_credentials = json_config.get("credentials")
        chat_vertex_ai_model_garden = json_config.get("chat_vertex_ai_model_garden")
        aws_bedrock = json_config.get("aws_bedrock")
        reasoning = json_config.get("reasoning")
        keep_alive = json_config.get("keep_alive")
        num_gpu = json_config.get("num_gpu")

        configuration = {
            "api_url": api_url,
            "api_key": api_key,
            "model_type": model_type,
            "model": model,
            "context_window": context_window,
            "retrieve_citations": retrieve_citations,
            "rerank": rerank,
            "retrieve_type": retrieve_type,
            "watsonx_project_id": watsonx_project_id,
            "chat_vertex_ai_credentials": chat_vertex_ai_credentials,
            "chat_vertex_ai_model_garden": chat_vertex_ai_model_garden,
            "aws_bedrock": aws_bedrock,
            "reasoning": reasoning,
            "keep_alive": keep_alive,
            "num_gpu": num_gpu,
        }

        return configuration

    except grpc.RpcError as e:
        error_message = f"GetLLMConfigurations gRPC communication failed: {e.details()}"
        logger.error(error_message)
    except Exception as e:
        logger.error(f"{UNEXPECTED_ERROR_MESSAGE} : {e}")
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=UNEXPECTED_ERROR_MESSAGE,
    )


def get_embedding_model_configuration(grpc_host, tenant_id):
    """Get embedding model configuration from grpc."""
    try:
        with grpc.insecure_channel(grpc_host) as channel:
            stub = searcher_pb2_grpc.SearcherStub(channel)
            response = stub.GetEmbeddingModelConfigurations(
                searcher_pb2.GetEmbeddingModelConfigurationsRequest(
                    tenantId=tenant_id,
                )
            )

        api_url = response.apiUrl
        api_key = response.apiKey
        model_type = response.providerModel.provider
        model = response.providerModel.model
        vector_size = response.vectorSize
        json_config = json_format.MessageToDict(response.jsonConfig)

        configuration = {
            "tenant_id": tenant_id,
            "api_url": api_url,
            "api_key": api_key,
            "model_type": model_type,
            "model": model,
            "vector_size": vector_size,
            "json_config": json_config,
        }

        return configuration

    except grpc.RpcError as e:
        error_message = (
            f"GetEmbeddingModelConfigurations gRPC communication failed: {e.details()}"
        )
        logger.error(error_message)
    except Exception as e:
        logger.error(f"{UNEXPECTED_ERROR_MESSAGE} : {e}")
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=UNEXPECTED_ERROR_MESSAGE,
    )


def generate_documents_embeddings(
    grpc_host, tenant_id, chunk, embedding_model, document
):
    """
    Generate embeddings for uploaded documents using gRPC embedding service.

    This function sends document text to a gRPC embedding service which processes the text
    into chunks and generates vector embeddings for each chunk. The embeddings are used
    for semantic search and similarity matching in vector databases.

    :param grpc_host: gRPC server host address for the embedding service
    :type grpc_host: str
    :param tenant_id: Tenant the content belongs to
    :type tenant_id: str
    :param chunk: Chunking configuration parameters for text segmentation
    :type chunk: dict
    :param embedding_model: Embedding model configuration to use for vector generation
    :type embedding_model: dict
    :param document: Document dictionary containing text content and metadata
    :type document: dict

    :return: List of document chunks with generated vector embeddings and metadata
    :rtype: list[dict]

    :raises HTTPException 500: If gRPC communication fails or unexpected error occurs

    :Example:

    .. code-block:: python

        embedded_docs = generate_documents_embeddings(
            grpc_host="localhost:50053",
            tenant_id="tenant_1",
            chunk={"type": 1, "jsonConfig": json_config},
            embedding_model={
                "apiKey": api_key,
                "providerModel": provider_model,
                "jsonConfig": json_config,
            },
            document={
                "filename": "report.pdf",
                "file_extension": ".pdf",
                "user_id": "user_123",
                "chat_id": "chat_456",
                "text": "This is the document content..."
            }
        )

        # Returns:
        # [
        #     {
        #         "filename": "report.pdf",
        #         "file_extension": ".pdf",
        #         "user_id": "user_123",
        #         "chat_id": "chat_456",
        #         "chunk_number": 1,
        #         "total_chunks": 3,
        #         "chunkText": "This is the first chunk...",
        #         "vector": [0.1, 0.2, 0.3, ...]
        #     },
        #     ...
        # ]

    .. note::
        - Automatically chunks large documents into smaller segments for processing
        - Preserves document metadata across all generated chunks
        - Each chunk includes positional information (chunk_number, total_chunks)
        - Vectors are typically high-dimensional arrays (e.g., 768, 1536 dimensions)
        - Used for storing documents in vector databases for semantic search

    .. warning::
        - gRPC communication failures will result in HTTP 500 errors
        - Ensure embedding gRPC server is running and accessible at grpc_host
        - Large documents may generate many chunks, impacting storage and performance
        - Vector dimensions must match the expected size in the target vector database

    .. seealso::
        - :class:`embedding_pb2.EmbedContentRequest` gRPC request message
        - :class:`embedding_pb2_grpc.EmbeddingStub` gRPC service stub
        - :func:`get_embedding_model_configuration` For retrieving embedding model settings
        - :func:`save_uploaded_documents` For storing embedded documents in OpenSearch

    Return List Structure:
        Each item in the returned list contains:

        * **filename** (str): Original filename of the source document
        * **file_extension** (str): File extension indicating document type
        * **document_id** (str): Document identifier
        * **user_id** (str): User identifier who uploaded the document
        * **chat_id** (str): Chat session identifier for document association
        * **chunk_number** (int): Sequential position of this chunk in the document
        * **total_chunks** (int): Total number of chunks generated from the document
        * **chunkText** (str): The actual text content of this specific chunk
        * **vector** (list[float]): Embedding vector representation of the chunk text
    """
    try:
        with grpc.insecure_channel(grpc_host) as channel:
            stub = embedding_pb2_grpc.EmbeddingStub(channel)
            embedded_chunks = stub.EmbedContent(
                embedding_pb2.EmbedContentRequest(
                    tenantId=tenant_id,
                    chunk=chunk,
                    embeddingModel=embedding_model,
                    vectorDataType=VECTOR_DATA_TYPE,
                    text=document["text"],
                )
            )

            document_id = document.get("document_id")
            user_id = document.get("user_id")
            chat_id = document.get("chat_id")
            filename = document.get("filename")
            file_extension = document.get("file_extension")

            documents = []
            # the stream is consumed inside the channel context: one message
            # per chunk, in order, and no message at all for a text that
            # produces no chunk
            for embedded_chunk in embedded_chunks:
                timestamp = int(time.time() * 1000)
                documents.append(
                    {
                        "timestamp": timestamp,
                        "document_id": document_id,
                        "user_id": user_id,
                        "chat_id": chat_id,
                        "filename": filename,
                        "file_extension": file_extension,
                        "chunk_number": embedded_chunk.number,
                        "total_chunks": embedded_chunk.total,
                        "chunkText": embedded_chunk.text,
                        "vector": list(embedded_chunk.f32.values),
                    }
                )

            return documents

    except grpc.RpcError as e:
        error_message = f"EmbedContent gRPC communication failed: {e.details()}"
        logger.error(error_message)
    except Exception as e:
        logger.error(f"{UNEXPECTED_ERROR_MESSAGE} : {e}")
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=UNEXPECTED_ERROR_MESSAGE,
    )


def generate_query_embedding(grpc_host, tenant_id, embedding_model, text):
    """
    Embed a query text into a single vector using the gRPC embedding service.

    Unlike :func:`generate_documents_embeddings`, a query is not chunked: the
    service answers with exactly one vector, comparable with the vectors in
    the index.

    :param grpc_host: gRPC server host address for the embedding service
    :type grpc_host: str
    :param tenant_id: Tenant the query belongs to
    :type tenant_id: str
    :param embedding_model: Embedding model configuration to use for vector generation
    :type embedding_model: dict
    :param text: Query text to embed
    :type text: str

    :return: The query vector, or None when the query has nothing to embed
    :rtype: list[float] | None

    :raises HTTPException 500: If gRPC communication fails or unexpected error occurs

    .. note::
        - A text that is empty once cleaned (whitespace, emoji, non-latin
          scripts) carries nothing to embed: the service answers
          INVALID_ARGUMENT and this returns None, so the caller can skip the
          retrieval instead of searching with a meaningless vector.

    .. seealso::
        - :class:`embedding_pb2.EmbedQueryRequest` gRPC request message
        - :func:`get_embedding_model_configuration` For retrieving embedding model settings
    """
    try:
        with grpc.insecure_channel(grpc_host) as channel:
            stub = embedding_pb2_grpc.EmbeddingStub(channel)
            response = stub.EmbedQuery(
                embedding_pb2.EmbedQueryRequest(
                    tenantId=tenant_id,
                    embeddingModel=embedding_model,
                    vectorDataType=VECTOR_DATA_TYPE,
                    text=text,
                )
            )

        return list(response.f32.values)

    except grpc.RpcError as e:
        if e.code() == grpc.StatusCode.INVALID_ARGUMENT:
            logger.debug(f"EmbedQuery has nothing to embed: {e.details()}")
            return None

        error_message = f"EmbedQuery gRPC communication failed: {e.details()}"
        logger.error(error_message)
    except Exception as e:
        logger.error(f"{UNEXPECTED_ERROR_MESSAGE} : {e}")
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=UNEXPECTED_ERROR_MESSAGE,
    )
