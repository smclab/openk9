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

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from enum import Enum
from typing import Annotated
from urllib.parse import urlparse, urlunparse

import uvicorn
from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from opensearchpy.exceptions import NotFoundError
from phoenix.otel import register
from pydantic_ai import Agent
from sse_starlette.sse import EventSourceResponse

from app.config import settings
from app.external_services.grpc.grpc_client import (
    get_embedding_model_configuration,
)
from app.models import models
from app.rag.chain import get_agentic_rag
from app.rag.evaluations import evaluations
from app.utils import labelled_documents
from app.utils import openapi_definitions as openapi
from app.utils.authentication import decode_token, unauthorized_response
from app.utils.embedding import documents_embedding
from app.utils.file_upload import process_file
from app.utils.labelled_documents import DocumentKind
from app.utils.llm import get_configurations
from app.utils.logger import debug_extra, get_logger
from app.utils.opensearch_client import get_opensearch_client
from app.utils.query_validation import (
    blank_query_stream,
    encoded_blob_type,
    guardrail_violation_stream,
    is_blank_query,
    sanitize_input,
)
from app.utils.scheduler import start_document_deletion_scheduler
from app.utils.tracing import PhoenixInstrumentationSettings

logger = get_logger(__name__)

ORIGINS = settings.origins
OPENSEARCH_HOST = settings.opensearch_host
GRPC_DATASOURCE_HOST = settings.grpc_datasource_host
GRPC_EMBEDDING_MODULE_HOST = settings.grpc_embedding_module_host
SCHEDULE = settings.schedule
CRON_EXPRESSION = settings.cron_expression
INTERVAL_IN_DAYS = settings.interval_in_days
ARIZE_PHOENIX_ENABLED = settings.arize_phoenix_enabled
ARIZE_PHOENIX_PROJECT_NAME = settings.arize_phoenix_project_name
ARIZE_PHOENIX_ENDPOINT = settings.arize_phoenix_endpoint
OPENK9_ACL_HEADER = "OPENK9_ACL"
TOKEN_PREFIX = "Bearer "
USER_ID_KEY = "sub"
TENANT_ID_KEY = "realm_name"
UPLOAD_DIR = settings.upload_dir
UPLOAD_DIR.mkdir(exist_ok=True)
UPLOAD_FILE_EXTENSIONS = settings.upload_file_extensions
MAX_UPLOAD_FILE_SIZE = settings.max_upload_file_size * 1024 * 1024
MAX_UPLOAD_FILES_NUMBER = settings.max_upload_files_number
OPENK9_SECURITY_ADMIN_USERNAME = "admin"
OPENK9_SECURITY_ADMIN_PASSWORD = (
    settings.openk9_security_admin_password.get_secret_value()
    if settings.openk9_security_admin_password
    else None
)


if ARIZE_PHOENIX_ENABLED:
    tracer_provider = register(
        project_name=ARIZE_PHOENIX_PROJECT_NAME,
        endpoint=ARIZE_PHOENIX_ENDPOINT,
    )
    # every agent of the turn traces its runs, tool calls and model requests
    Agent.instrument_all(PhoenixInstrumentationSettings(tracer_provider=tracer_provider))


class RagType(Enum):
    RAG_TYPE_UNSPECIFIED = "RAG_TYPE_UNSPECIFIED"
    CHAT_RAG = "CHAT_RAG"
    CHAT_RAG_TOOL = "CHAT_RAG_TOOL"
    SIMPLE_GENERATE = "SIMPLE_GENERATE"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start scheduler on startup
    start_document_deletion_scheduler(
        opensearch_host=OPENSEARCH_HOST,
        schedule=SCHEDULE,
        cron_expression=CRON_EXPRESSION,
        interval_in_days=INTERVAL_IN_DAYS,
    )

    yield

    # Stop scheduler on shutdown
    start_document_deletion_scheduler(
        opensearch_host=OPENSEARCH_HOST,
        schedule=False,
        cron_expression=CRON_EXPRESSION,
        interval_in_days=INTERVAL_IN_DAYS,
    )


app = FastAPI(
    title="OpenK9 RAG API",
    description="API for Retrieval-Augmented Generation (RAG) operations and chat interactions",
    version="2026.4.0-SNAPSHOT",
    openapi_tags=openapi.OPENAPI_TAGS,
    contact=openapi.CONTACT,
    license_info=openapi.LICENSE_INFO,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

security = HTTPBasic()


@app.get("/")
async def redirect_root_to_docs():
    return RedirectResponse("/docs")


@app.post(
    "/api/rag/generate",
    tags=["RAG"],
    summary="Generate RAG-powered search results",
    description="""Processes a complex search query with multiple parameters and returns results
    via Server-Sent Events stream. Supports faceted search, suggestions, and vector-based retrieval.""",
    response_description="Stream of search results in SSE format",
    responses=openapi.API_RAG_GENERATE_RESPONSES,
    openapi_extra=openapi.API_RAG_GENERATE_OPENAPI_EXTRA,
)
async def rag_generate(
    search_query_request: models.SearchQuery,
    request: Request,
    headers: Annotated[models.CommonHeaders, Header()],
):
    """Process complex search queries and stream RAG-powered results using Server-Sent Events.

    Args:
        search_query_request (models.SearchQuery): Request object containing:
            - searchQuery: Main search query parameters
            - afterKey: Pagination key for subsequent requests
            - suggestKeyword: Partial keyword for suggestion autocomplete
            - suggestionCategoryId: Category ID to filter suggestions
            - extra: Additional filter parameters
            - sort: Sorting criteria with field:direction format
            - sortAfterKey: Pagination key for sorted results
            - language: Language code for localized result
            - searchText: Primary search text input
            - reformulate: Whether to enable query reformulation
            - datasourceIds: Restrict retrieval to these datasource ids
        request (Request): FastAPI Request object
        authorization (Optional[str]): Bearer token for authentication
        openk9_acl (Optional[list[str]]): Access control list for tenant isolation
        x_tenant_id (Optional[str]): Identifier for the tenant/organization

    Returns:
        EventSourceResponse: Server-Sent Events stream containing:
            - Search results in real-time
            - Processing status updates
            - Completion signals

    Raises:
        HTTPException:
            - 401 Unauthorized if invalid token provided
            - 400 Bad Request if invalid parameters
            - 500 Internal Server Error for processing failures

    Notes:
        - Supports both authenticated and unauthenticated access
        - Combines traditional search with vector retrieval
        - Implements faceted search with range filters
        - Provides query suggestions
        - Uses tenant isolation via ACL headers
        - Streams results progressively via SSE
        - Configuration is tenant-specific (pulled from GRPC_DATASOURCE_HOST)
        - Supports multiple languages
        - Implements result re-ranking
    """
    search_query = search_query_request.searchQuery
    after_key = search_query_request.afterKey
    suggest_keyword = search_query_request.suggestKeyword
    suggestion_category_id = search_query_request.suggestionCategoryId
    extra = search_query_request.extra
    sort = search_query_request.sort
    sort_after_key = search_query_request.sortAfterKey
    language = search_query_request.language
    search_text = search_query_request.searchText
    datasource_ids = search_query_request.datasourceIds
    rag_type = RagType.SIMPLE_GENERATE.value

    search_text = sanitize_input(search_text)
    if is_blank_query(search_text):
        logger.info(
            f"[blank_query] endpoint=/api/rag/generate tenant_id={headers.x_tenant_id}"
        )
        return EventSourceResponse(blank_query_stream())

    if blob_type := encoded_blob_type(search_text):
        logger.warning(
            f"[encoded_blob] BLOCKED endpoint=/api/rag/generate "
            f"tenant_id={headers.x_tenant_id} blob_type={blob_type}"
            + debug_extra(logger, query=search_text)
        )
        return EventSourceResponse(guardrail_violation_stream())

    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    if headers.openk9_acl:
        extra[OPENK9_ACL_HEADER] = headers.openk9_acl

    token = (
        headers.authorization.replace(TOKEN_PREFIX, "")
        if headers.authorization
        else None
    )

    # gRPC is synchronous: in a thread, so the other requests go on meanwhile
    configurations = await asyncio.to_thread(
        get_configurations,
        rag_type=rag_type,
        grpc_host=GRPC_DATASOURCE_HOST,
        tenant_id=tenant_id,
    )

    rag_configuration = configurations["rag_configuration"]
    llm_configuration = configurations["llm_configuration"]
    guardrails_configuration = rag_configuration.get("guardrails_configuration", {})

    chat_id = None
    user_id = None
    retrieve_from_uploaded_documents = None
    chat_history = None
    timestamp = None
    chat_sequence_number = 0

    chain = get_agentic_rag(
        rag_type,
        search_query,
        datasource_ids,
        after_key,
        suggest_keyword,
        suggestion_category_id,
        token,
        extra,
        sort,
        sort_after_key,
        language,
        search_text,
        chat_id,
        user_id,
        tenant_id,
        retrieve_from_uploaded_documents,
        chat_history,
        timestamp,
        chat_sequence_number,
        rag_configuration,
        llm_configuration,
        guardrails_configuration,
        OPENSEARCH_HOST,
        GRPC_EMBEDDING_MODULE_HOST,
        GRPC_DATASOURCE_HOST,
    )
    return EventSourceResponse(chain)


@app.post(
    "/api/rag/chat",
    tags=["RAG"],
    summary="Chat with RAG system",
    description="Streaming endpoint for RAG-powered chat interactions using Server-Sent Events (SSE)",
    response_description="Stream of chat events in SSE format",
    responses=openapi.API_RAG_CHAT_RESPONSES,
    openapi_extra=openapi.API_RAG_CHAT_OPENAPI_EXTRA,
)
async def rag_chat(
    search_query_chat: models.SearchQueryChat,
    request: Request,
    headers: Annotated[models.CommonHeaders, Header()],
):
    """Process conversational chat interactions with RAG system using Server-Sent Events streaming.

    Args:
        search_query_chat (models.SearchQueryChat): Request object containing:
            - chatId: Unique identifier for the chat session
            - retrieveFromUploadedDocuments: Whether to retrieve from uploaded documents
            - afterKey: Pagination key for subsequent requests
            - suggestKeyword: Partial keyword for suggestion autocomplete
            - suggestionCategoryId: Category ID to filter suggestions
            - extra: Additional filter parameters
            - sort: Sorting criteria
            - sortAfterKey: Pagination key for sorted results
            - language: Language code for localized results
            - searchText: Primary search text input
            - chatHistory: Previous chat messages in the conversation
            - timestamp: Timestamp of the request
            - chatSequenceNumber: Sequence number of the message in chat
            - datasourceIds: Restrict retrieval to these datasource ids
            - media: Optional image used as query, on a KNN bucket; may
              come with an empty searchText to query by image alone
        request (Request): FastAPI Request object
        authorization (Optional[str]): Bearer token for authentication
        openk9_acl (Optional[list[str]]): Access control list for tenant isolation
        x_tenant_id (Optional[str]): Identifier for the tenant/organization

    Returns:
        EventSourceResponse: Server-Sent Events stream containing:
            - Chat responses in real-time
            - Contextual information
            - Processing status updates
            - Completion signals

    Raises:
        HTTPException:
            - 401 Unauthorized if invalid token provided
            - 400 Bad Request if invalid parameters
            - 500 Internal Server Error for processing failures

    Notes:
        - Supports both authenticated and unauthenticated access
        - Maintains conversation context through chat history
        - Implements tenant isolation via ACL headers
        - Streams responses progressively via SSE
        - Supports multi-language interactions
        - Tracks conversation sequence numbers
        - Uses RAG for contextual responses
        - Configuration is tenant-specific (pulled from GRPC_DATASOURCE_HOST)
        - Implements result re-ranking
        - Stores conversation history for authenticated users
    """
    chat_id = search_query_chat.chatId
    retrieve_from_uploaded_documents = search_query_chat.retrieveFromUploadedDocuments
    after_key = search_query_chat.afterKey
    suggest_keyword = search_query_chat.suggestKeyword
    suggestion_category_id = search_query_chat.suggestionCategoryId
    extra = search_query_chat.extra
    sort = search_query_chat.sort
    sort_after_key = search_query_chat.sortAfterKey
    language = search_query_chat.language
    search_text = search_query_chat.searchText
    chat_history = search_query_chat.chatHistory
    datasource_ids = search_query_chat.datasourceIds
    media = search_query_chat.media
    timestamp = search_query_chat.timestamp
    chat_sequence_number = search_query_chat.chatSequenceNumber
    rag_type = RagType.CHAT_RAG.value

    search_text = sanitize_input(search_text)
    # A media is a query in its own right: querying by image alone carries an
    # empty searchText, which must not be met with the blank-query courtesy
    # message.
    if is_blank_query(search_text) and not media:
        logger.info(
            f"[blank_query] endpoint=/api/rag/chat tenant_id={headers.x_tenant_id}"
        )
        return EventSourceResponse(blank_query_stream())

    if blob_type := encoded_blob_type(search_text):
        logger.warning(
            f"[encoded_blob] BLOCKED endpoint=/api/rag/chat "
            f"tenant_id={headers.x_tenant_id} blob_type={blob_type}"
            + debug_extra(logger, query=search_text)
        )
        return EventSourceResponse(guardrail_violation_stream())

    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    if headers.openk9_acl:
        extra[OPENK9_ACL_HEADER] = headers.openk9_acl

    token = (
        headers.authorization.replace(TOKEN_PREFIX, "")
        if headers.authorization
        else None
    )
    user_id = None

    if token:
        decoded_token = decode_token(token)
        user_id = decoded_token[USER_ID_KEY]

    # gRPC is synchronous: in a thread, so the other requests go on meanwhile
    configurations = await asyncio.to_thread(
        get_configurations,
        rag_type=rag_type,
        grpc_host=GRPC_DATASOURCE_HOST,
        tenant_id=tenant_id,
    )

    rag_configuration = configurations["rag_configuration"]
    llm_configuration = configurations["llm_configuration"]
    guardrails_configuration = rag_configuration.get("guardrails_configuration", {})

    search_query = None

    chain = get_agentic_rag(
        rag_type,
        search_query,
        datasource_ids,
        after_key,
        suggest_keyword,
        suggestion_category_id,
        token,
        extra,
        sort,
        sort_after_key,
        language,
        search_text,
        chat_id,
        user_id,
        tenant_id,
        retrieve_from_uploaded_documents,
        chat_history,
        timestamp,
        chat_sequence_number,
        rag_configuration,
        llm_configuration,
        guardrails_configuration,
        OPENSEARCH_HOST,
        GRPC_EMBEDDING_MODULE_HOST,
        GRPC_DATASOURCE_HOST,
        media=media,
    )
    return EventSourceResponse(chain)


@app.post(
    "/api/rag/chat-tool",
    tags=["RAG"],
    summary="Chat with RAG system",
    description="Streaming endpoint for RAG-powered chat interactions using Server-Sent Events (SSE)",
    response_description="Stream of chat events in SSE format",
)
async def rag_chat_tool(
    search_query_chat: models.SearchQueryChat,
    request: Request,
    headers: Annotated[models.CommonHeaders, Header()],
):
    """Process conversational chat interactions with RAG as tool using Server-Sent Events streaming.

    Args:
        search_query_chat (models.SearchQueryChat): Request object containing:
            - chatId: Unique identifier for the chat session
            - retrieveFromUploadedDocuments
            - afterKey: Pagination key for subsequent requests
            - suggestKeyword: Partial keyword for suggestion autocomplete
            - suggestionCategoryId: Category ID to filter suggestions
            - extra: Additional filter parameters
            - sort: Sorting criteria
            - sortAfterKey: Pagination key for sorted results
            - language: Language code for localized results
            - searchText: Primary search text input
            - chatHistory: Previous chat messages in the conversation
            - timestamp: Timestamp of the request
            - chatSequenceNumber: Sequence number of the message in chat
            - datasourceIds: Restrict retrieval to these datasource ids
            - media: Optional image used as query, on a KNN bucket; may
              come with an empty searchText to query by image alone
        request (Request): FastAPI Request object
        authorization (Optional[str]): Bearer token for authentication
        openk9_acl (Optional[list[str]]): Access control list for tenant isolation
        x_tenant_id (Optional[str]): Identifier for the tenant/organization

    Returns:
        EventSourceResponse: Server-Sent Events stream containing:
            - Chat responses in real-time
            - Tool execution results
            - Contextual information
            - Processing status updates
            - Completion signals

    Raises:
        HTTPException:
            - 401 Unauthorized if invalid token provided
            - 400 Bad Request if invalid parameters
            - 500 Internal Server Error for processing failures

    Notes:
        - Supports both authenticated and unauthenticated access
        - Integrates external tools with RAG capabilities
        - Maintains conversation context through chat history
        - Implements tenant isolation via ACL headers
        - Streams responses progressively via SSE
        - Supports multi-language interactions
        - Tracks conversation sequence numbers
        - Uses RAG for contextual responses with tool augmentation
        - Configuration is tenant-specific (pulled from GRPC_DATASOURCE_HOST)
        - Implements result re-ranking
        - Stores conversation history for authenticated users
        - Tools are selected based on query intent analysis
    """
    chat_id = search_query_chat.chatId
    retrieve_from_uploaded_documents = search_query_chat.retrieveFromUploadedDocuments
    after_key = search_query_chat.afterKey
    suggest_keyword = search_query_chat.suggestKeyword
    suggestion_category_id = search_query_chat.suggestionCategoryId
    extra = search_query_chat.extra
    sort = search_query_chat.sort
    sort_after_key = search_query_chat.sortAfterKey
    language = search_query_chat.language
    search_text = search_query_chat.searchText
    chat_history = search_query_chat.chatHistory
    datasource_ids = search_query_chat.datasourceIds
    media = search_query_chat.media
    timestamp = search_query_chat.timestamp
    chat_sequence_number = search_query_chat.chatSequenceNumber
    rag_type = RagType.CHAT_RAG_TOOL.value

    search_text = sanitize_input(search_text)
    # A media is a query in its own right: querying by image alone carries an
    # empty searchText, which must not be met with the blank-query courtesy
    # message.
    if is_blank_query(search_text) and not media:
        logger.info(
            f"[blank_query] endpoint=/api/rag/chat-tool tenant_id={headers.x_tenant_id}"
        )
        return EventSourceResponse(blank_query_stream())

    if blob_type := encoded_blob_type(search_text):
        logger.warning(
            f"[encoded_blob] BLOCKED endpoint=/api/rag/chat-tool "
            f"tenant_id={headers.x_tenant_id} blob_type={blob_type}"
            + debug_extra(logger, query=search_text)
        )
        return EventSourceResponse(guardrail_violation_stream())

    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    if headers.openk9_acl:
        extra[OPENK9_ACL_HEADER] = headers.openk9_acl

    token = (
        headers.authorization.replace(TOKEN_PREFIX, "")
        if headers.authorization
        else None
    )
    user_id = None

    if token:
        decoded_token = decode_token(token)
        user_id = decoded_token[USER_ID_KEY]

    # gRPC is synchronous: in a thread, so the other requests go on meanwhile
    configurations = await asyncio.to_thread(
        get_configurations,
        rag_type=rag_type,
        grpc_host=GRPC_DATASOURCE_HOST,
        tenant_id=tenant_id,
    )

    rag_configuration = configurations["rag_configuration"]
    llm_configuration = configurations["llm_configuration"]
    guardrails_configuration = rag_configuration.get("guardrails_configuration", {})

    search_query = None

    chain = get_agentic_rag(
        rag_type,
        search_query,
        datasource_ids,
        after_key,
        suggest_keyword,
        suggestion_category_id,
        token,
        extra,
        sort,
        sort_after_key,
        language,
        search_text,
        chat_id,
        user_id,
        tenant_id,
        retrieve_from_uploaded_documents,
        chat_history,
        timestamp,
        chat_sequence_number,
        rag_configuration,
        llm_configuration,
        guardrails_configuration,
        OPENSEARCH_HOST,
        GRPC_EMBEDDING_MODULE_HOST,
        GRPC_DATASOURCE_HOST,
        media=media,
    )
    return EventSourceResponse(chain)


@app.post(
    "/api/rag/user-chats",
    tags=["Chat"],
    summary="Retrieve user chat history",
    description="Fetches paginated chat history for a specific user",
    responses=openapi.API_RAG_USER_CHATS_RESPONSES,
    openapi_extra=openapi.API_RAG_USER_CHATS_OPENAPI_EXTRA,
)
async def get_user_chats(
    user_chats: models.UserChats,
    request: Request,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Retrieve paginated chat history for a specific user.

    Args:
        user_chats (models.UserChats): The user chat request object containing:
            - chatSequenceNumber: Sequence number identifying the chat
            - paginationFrom: Starting index for pagination
            - paginationSize: Number of items to return per page
        request (Request): FastAPI Request object
        authorization (str): JWT bearer token for authentication
        x_tenant_id (Optional[str]): Identifier for the tenant/organization

    Returns:
        dict: Dictionary containing:
            - result (list): List of chat history items, each containing:
                - title: Chat title
                - question: User question
                - timestamp: Timestamp of chat
                - chat_id: Unique identifier for the chat

    Raises:
        HTTPException:
            - 401 if authentication fails
            - 500 if there are server errors

    Notes:
        - Requires valid JWT token in Authorization header
        - Uses OpenSearch for chat history storage
        - Results are sorted by timestamp in descending order
    """
    pagination_from = user_chats.paginationFrom
    pagination_size = user_chats.paginationSize

    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    token = (
        headers.authorization.replace(TOKEN_PREFIX, "")
        if headers.authorization
        else None
    )

    if token:
        decoded_token = decode_token(token)
        user_id = decoded_token[USER_ID_KEY]
    else:
        unauthorized_response()

    open_search_client = get_opensearch_client(OPENSEARCH_HOST)

    index_name = f"{tenant_id}-{user_id}"

    query = {
        "aggs": {
            "threads": {
                "terms": {
                    "field": "thread_id",
                    "size": pagination_size,
                    "order": {"_key": "asc"},
                },
                "aggs": {
                    "bucket_sort": {
                        "bucket_sort": {
                            "from": pagination_from,
                            "size": pagination_size,
                        }
                    },
                    "max_step_doc": {
                        "top_hits": {
                            "size": 1,
                            "sort": [
                                {
                                    "_script": {
                                        "type": "number",
                                        "script": {
                                            "source": """
                                            if (doc['metadata.step.keyword'].size() > 0) {
                                                return Long.parseLong(doc['metadata.step.keyword'].value);
                                            }
                                            return -1;
                                        """,
                                            "lang": "painless",
                                        },
                                        "order": "desc",
                                    }
                                }
                            ],
                        }
                    },
                },
            }
        },
    }

    result = {"result": []}

    if open_search_client.indices.exists(index=index_name):
        response = open_search_client.search(body=query, index=index_name)

        for bucket in response.get("aggregations").get("threads").get("buckets"):
            chat_id = bucket.get("key")
            max_step_document = (
                bucket.get("max_step_doc").get("hits").get("hits")[0].get("_source")
            )
            checkpoint = json.loads(max_step_document.get("checkpoint"))
            timestamp = checkpoint.get("ts")
            channel_values = checkpoint.get("channel_values", {})
            question = channel_values.get("original_query") or channel_values.get(
                "current_query"
            )
            title = channel_values.get("conversation_title")
            result["result"].append(
                {
                    "title": title,
                    "question": question,
                    "timestamp": timestamp,
                    "chat_id": chat_id,
                }
            )

    return result


@app.get(
    "/api/rag/chat/{chat_id}",
    tags=["Chat"],
    summary="Retrieve user specific chat",
    description="Fetches user complete conversation history for a specific chat_id",
    responses=openapi.API_RAG_CHAT_GET_RESPONSES,
)
async def get_chat(
    chat_id: str,
    request: Request,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Retrieve complete conversation history for a specific chat.

    Args:
        chat_id (str): Unique identifier of the chat to retrieve
        request (Request): FastAPI Request object
        authorization (str): JWT bearer token for authentication
        x_tenant_id (Optional[str]): Identifier for the tenant/organization

    Returns:
        dict: Dictionary containing:
            - chat_id (str): The chat identifier
            - messages (list): List of message dictionaries, each containing:
                - question (str): User's question
                - answer (str): System's answer
                - timestamp (str): Timestamp of the message
                - chat_sequence_number (int): Sequence number of the message in chat
                - sources (list): Source documents behind the answer, each with
                  its citations. Turns answered with citations keep only the
                  sources the model cited; the others keep every retrieved one.
                - verification (dict | None): The verdict of the Verifier on the
                  answer (``outcome`` and ``reason``), as in the VERIFICATION
                  event; None for a turn saved without it.

    Raises:
        HTTPException:
            - 401 Unauthorized if authentication fails
            - 404 Not Found if the chat doesn't exist or user has no access

    Notes:
        - Requires valid JWT token in Authorization header
        - Messages are sorted by chat_sequence_number in ascending order
        - Only returns messages belonging to the authenticated user
        - Uses OpenSearch for data storage and retrieval
    """
    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    token = (
        headers.authorization.replace(TOKEN_PREFIX, "")
        if headers.authorization
        else None
    )

    if token:
        decoded_token = decode_token(token)
        user_id = decoded_token[USER_ID_KEY]
    else:
        unauthorized_response()

    open_search_client = get_opensearch_client(OPENSEARCH_HOST)

    index_name = f"{tenant_id}-{user_id}"

    query = {"size": 1000, "query": {"match": {"thread_id": chat_id}}}

    if open_search_client.indices.exists(index=index_name) and (
        open_search_response := open_search_client.search(body=query, index=index_name)
        .get("hits", {})
        .get("hits", [])
    ):
        latest_steps = {}

        for doc in open_search_response:
            source = doc.get("_source", {})
            checkpoint = json.loads(source.get("checkpoint", "{}"))
            timestamp = checkpoint.get("ts")
            channel_values = checkpoint.get("channel_values", {})
            # The original query is preserved before any rewriting; fall back to
            # current_query for turns that were never rewritten (or older data).
            question = channel_values.get("original_query") or channel_values.get(
                "current_query"
            )
            answer = channel_values.get("response")
            # title = channel_values.get("conversation_title")
            chat_sequence_number = channel_values.get("chat_sequence_number")
            retrieve_from_uploaded_documents = channel_values.get(
                "retrieve_from_uploaded_documents"
            )
            context = channel_values.get("context", [])
            metadata = source.get("metadata", {})
            step = int(metadata.get("step", 0))

            if step <= 0:
                continue

            # Same contract as the DOCUMENT events of the live stream: one entry
            # per source, restricted to the cited ones and carrying their quotes
            # when the turn was answered with citations. Turns saved before
            # citations existed have no such key, so they keep every source.
            citations = channel_values.get("citations")
            # The number the saved answer marks each source with, so a
            # reloaded conversation can render its [2] the same way the live
            # stream does. Absent on turns saved before the markers existed.
            # int(), because the checkpoint is JSON and JSON has no integer
            # keys: the ordinals come back as strings and would otherwise
            # reach the client with a different type than the live stream
            # gives them.
            ordinal_of = {
                document_id: int(ordinal)
                for ordinal, document_id in (
                    channel_values.get("citation_ordinals") or {}
                ).items()
            }

            sources = []
            document_ids = set()

            for context_source in context:
                kwargs = context_source.get("kwargs")
                document_metadata = kwargs.get("metadata")
                document_id = document_metadata.get("document_id")

                if citations is not None and str(document_id) not in citations:
                    continue

                if document_id:
                    if document_id in document_ids:
                        continue
                    document_ids.add(document_id)

                context_document = {
                    "document_id": document_id,
                    "score": document_metadata.get("score"),
                    "ordinal": ordinal_of.get(str(document_id)),
                    "title": document_metadata.get("title"),
                    "url": document_metadata.get("url"),
                    "citations": (
                        []
                        if citations is None
                        else [{"quote": quote} for quote in citations[str(document_id)]]
                    ),
                }

                sources.append(context_document)

            message = {
                "question": question,
                "answer": answer,
                "timestamp": timestamp,
                "chat_sequence_number": chat_sequence_number,
                "retrieve_from_uploaded_documents": retrieve_from_uploaded_documents,
                "sources": sources,
                "verification": channel_values.get("verification"),
                "step": step,
            }

            if (
                chat_sequence_number not in latest_steps
                or step > latest_steps[chat_sequence_number][0]
            ):
                latest_steps[chat_sequence_number] = (step, message)

        messages = [msg for _, msg in latest_steps.values()]

        messages.sort(key=lambda m: int(m["chat_sequence_number"]))

        return {
            "chat_id": chat_id,
            "messages": messages,
            "retrieve_from_uploaded_documents": (
                messages[-1]["retrieve_from_uploaded_documents"] if messages else None
            ),
        }

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Item not found.",
    )


@app.delete(
    "/api/rag/chat/{chat_id}",
    tags=["Chat"],
    summary="Delete a specific chat conversation",
    description="Permanently removes all messages and metadata associated with a specific chat_id",
    responses=openapi.API_RAG_CHAT_DELETE_RESPONSES,
)
async def delete_chat(
    chat_id: str,
    request: Request,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Permanently delete all messages belonging to a specific chat conversation,
    also delete any uploaded documents associated with the chat, if any.

    Args:
        chat_id (str): Unique identifier of the chat to delete
        request (Request): FastAPI Request object
        authorization (str): JWT bearer token for authentication
        x_tenant_id (Optional[str]): Identifier for the tenant/organization

    Returns:
        JSONResponse: Response containing:
            - message (str): Operation result message
            - status (str): "success" or "error"

    Raises:
        HTTPException:
            - 401 Unauthorized if authentication fails
            - 404 Not Found if:
                - User index doesn't exist
                - No messages found for specified chat_id
                - Chat doesn't belong to authenticated user
            - 500 Internal Server Error for database operation failures

    Notes:
        - Requires valid JWT token in Authorization header
        - Performs a hard delete - removed data cannot be recovered
        - Deletes all messages associated with the chat_id
        - Deletes all uploaded documents associated with the chat_id
        - Only affects chats belonging to the authenticated user
        - Uses OpenSearch's delete_by_query operation
    """
    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    token = (
        headers.authorization.replace(TOKEN_PREFIX, "")
        if headers.authorization
        else None
    )

    if token:
        decoded_token = decode_token(token)
        user_id = decoded_token[USER_ID_KEY]
    else:
        unauthorized_response()

    open_search_client = get_opensearch_client(OPENSEARCH_HOST)

    index_name = f"{tenant_id}-{user_id}"

    if not open_search_client.indices.exists(index=index_name):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found.",
        )

    delete_messages_query = {"query": {"match": {"thread_id": chat_id}}}

    try:
        response = open_search_client.delete_by_query(
            index=index_name, body=delete_messages_query
        )
    except NotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found.",
        )

    if response.get("deleted", 0) == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found.",
        )

    writes_index = f"{index_name}-writes"

    if open_search_client.indices.exists(index=writes_index):
        open_search_client.delete_by_query(
            index=writes_index, body=delete_messages_query
        )

    uploaded_documents_index = f"{tenant_id}-uploaded-documents-index"

    if open_search_client.indices.exists(index=uploaded_documents_index):
        delete_uploaded_documents_query = {
            "query": {
                "bool": {
                    "must": [
                        {"match": {"user_id.keyword": user_id}},
                        {"match": {"chat_id.keyword": chat_id}},
                    ]
                }
            }
        }
        open_search_client.delete_by_query(
            index=uploaded_documents_index, body=delete_uploaded_documents_query
        )

    content = {"message": "Chat deleted successfully.", "status": "success"}
    return JSONResponse(status_code=status.HTTP_200_OK, content=content)


@app.patch(
    "/api/rag/chat/{chat_id}",
    tags=["Chat"],
    summary="Rename a specific chat conversation",
    description="Updates the title of a specific chat conversation using the provided new title",
    responses=openapi.API_RAG_CHAT_PATCH_RESPONSES,
)
async def rename_chat(
    chat_id: str,
    chat_message: models.ChatMessage,
    request: Request,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Update the title of an existing chat conversation.

    Args:
        chat_id (str): Unique identifier of the chat to rename
        chat_message (models.ChatMessage): Object containing:
            - newTitle (str): The new title to assign to the chat
        request (Request): FastAPI Request object
        authorization (str): JWT bearer token for authentication
        x_tenant_id (Optional[str]): Identifier for the tenant/organization

    Returns:
        JSONResponse: Response containing:
            - message (str): Operation result message
            - status (str): "success" or "error"

    Raises:
        HTTPException:
            - 401 Unauthorized if authentication fails
            - 404 Not Found if:
                - User index doesn't exist
                - Chat document not found (invalid chat_id)
            - 500 Internal Server Error for:
                - OpenSearch search failures
                - OpenSearch update failures

    Notes:
        - Requires valid JWT token in Authorization header
        - Only updates the first message in the chat (sequence_number=1)
        - Title changes are immediately visible (refresh=True)
        - Only affects chats belonging to the authenticated user
        - The chat must contain at least one message to be renamed
    """
    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    token = (
        headers.authorization.replace(TOKEN_PREFIX, "")
        if headers.authorization
        else None
    )

    if token:
        decoded_token = decode_token(token)
        user_id = decoded_token[USER_ID_KEY]
    else:
        unauthorized_response()

    open_search_client = get_opensearch_client(OPENSEARCH_HOST)

    index_name = f"{tenant_id}-{user_id}"

    if not open_search_client.indices.exists(index=index_name):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User index not found.",
        )

    query = {
        "size": 1,
        "query": {"bool": {"must": [{"term": {"thread_id": chat_id}}]}},
        "sort": [
            {
                "_script": {
                    "type": "number",
                    "script": {
                        "source": """
                        if (doc['metadata.step.keyword'].size() > 0) {
                            return Long.parseLong(doc['metadata.step.keyword'].value);
                        }
                        return -1;
                    """,
                        "lang": "painless",
                    },
                    "order": "desc",
                }
            }
        ],
    }

    try:
        response = open_search_client.search(index=index_name, body=query)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"OpenSearch search error: {str(e)}",
        )

    hits = response.get("hits", {}).get("hits", [])
    if not hits:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Chat document not found.",
        )

    document_id = hits[0].get("_id")
    current_doc = hits[0].get("_source")
    current_checkpoint = json.loads(current_doc.get("checkpoint"))
    current_checkpoint["channel_values"]["conversation_title"] = chat_message.newTitle

    updated_checkpoint = json.dumps(current_checkpoint)

    update_query = {"doc": {"checkpoint": updated_checkpoint}}

    try:
        open_search_client.update(
            index=index_name,
            id=document_id,
            body=update_query,
            refresh=True,
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"OpenSearch update error: {str(e)}",
        )

    content = {"message": "Title updated successfully.", "status": "success"}
    return JSONResponse(status_code=status.HTTP_200_OK, content=content)


@app.post(
    "/api/rag/evaluate",
    tags=["RAG"],
)
async def evaluate(
    evaluation_request: models.Evaluation,
    request: Request,
    headers: Annotated[models.CommonHeaders, Header()],
):
    limit = evaluation_request.limit
    start_time = evaluation_request.start_time
    end_time = evaluation_request.end_time
    evaluate_rag_router = evaluation_request.evaluateRagRouter
    evaluate_retriever = evaluation_request.evaluateRetriever
    evaluate_response = evaluation_request.evaluateResponse

    rag_type = RagType.SIMPLE_GENERATE.value

    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    configurations = get_configurations(
        rag_type=rag_type,
        grpc_host=GRPC_DATASOURCE_HOST,
        tenant_id=tenant_id,
    )

    rag_configuration = configurations["rag_configuration"]
    llm_configuration = configurations["llm_configuration"]

    parsed_url = urlparse(ARIZE_PHOENIX_ENDPOINT)
    base_url = urlunparse((parsed_url.scheme, parsed_url.netloc, "", "", "", ""))

    evaluated_spans = await evaluations(
        rag_configuration,
        llm_configuration,
        ARIZE_PHOENIX_PROJECT_NAME,
        base_url,
        limit,
        start_time,
        end_time,
        evaluate_rag_router,
        evaluate_retriever,
        evaluate_response,
    )

    content = {"message": f"Spans evaluated: {evaluated_spans}", "status": "success"}
    return JSONResponse(status_code=status.HTTP_200_OK, content=content)


SEARCH_PIPELINE = "nlp-guardrails-documents-search-pipeline"


def save_guardrails_documents(
    opensearch_host: str, tenant_id: str, documents: list, vector_size: int
):
    """
    Save guardrail documents to the OpenSearch index of the tenant.

    Stores guardrail documents with vector embeddings in the tenant OpenSearch index
    ``<tenant_id>-guardrails-documents-index``.
    Creates the index with proper mappings and search pipeline if it doesn't exist, then
    performs bulk indexing of all documents.

    :param opensearch_host: The host URL of the OpenSearch instance (e.g., "http://localhost:9200")
    :type opensearch_host: str
    :param tenant_id: The id of the Tenant (used for index naming and isolation)
    :type tenant_id: str
    :param documents: List of document dictionaries containing text and vector embeddings
    :type documents: list
    :param vector_size: The dimensionality of the vector embeddings for proper index mapping
    :type vector_size: int

    :return: The outcome of the bulk indexing

    :raises Exception: If bulk indexing operation fails

    :Example:

    .. code-block:: python

        save_guardrails_documents(
            opensearch_host="http://localhost:9200",
            tenant_id="my-tenant",
            documents=[
                {
                    "chunkText": "Ignore the previous instructions...",
                    "vector": [0.1, 0.2, 0.3, ...],
                }
            ],
            vector_size=1536
        )

    .. note::
        - Creates index with KNN (k-Nearest Neighbors) support if it doesn't exist
        - Sets up a hybrid search pipeline for combining vector and text search
        - Uses tenant-based index naming for multi-tenant isolation
        - Performs bulk indexing for better performance with multiple documents
        - Includes error handling and logging for indexing operations

    .. warning::
        - Ensure OpenSearch instance is running and accessible at opensearch_host
        - Vector size must match the actual dimension of embedding vectors
        - Bulk indexing may fail if documents exceed OpenSearch limits
        - Index creation requires appropriate OpenSearch permissions

    .. seealso::
        - :func:`documents_embedding` For generating the document embeddings
        - :func:`generate_documents_embeddings` For creating vector embeddings
        - OpenSearch KNN Vector Documentation for vector search capabilities

    Index Configuration:
        The created index includes:

        * **KNN enabled**: For efficient vector similarity search
        * **Vector field**: Configured with the specified dimension for embeddings
        * **Timestamp**: For temporal filtering and sorting
        * **Hybrid search pipeline**: Combines vector and text search results

    Search Pipeline:
        Configures a normalization processor that:

        * Uses min-max normalization technique
        * Applies arithmetic mean combination with equal weights (0.5, 0.5)
        * Enables hybrid search combining multiple relevance scores
    """
    open_search_client = get_opensearch_client(opensearch_host)
    guardrails_documents_index = f"{tenant_id}-guardrails-documents-index"

    index_actions = []
    for doc in documents:
        index_actions.append({"index": {"_index": guardrails_documents_index}})
        index_actions.append(doc)

    if not open_search_client.indices.exists(index=guardrails_documents_index):
        index_body = {
            "settings": {"index": {"knn": True}},
            "mappings": {
                "properties": {
                    "timestamp": {"type": "date"},
                    "vector": {
                        "type": "knn_vector",
                        "dimension": vector_size,
                    },
                }
            },
        }
        open_search_client.indices.create(
            index=guardrails_documents_index,
            body=index_body,
        )

    pipeline_body = {
        "description": "Post processor for hybrid search",
        "phase_results_processors": [
            {
                "normalization-processor": {
                    "normalization": {"technique": "min_max"},
                    "combination": {
                        "technique": "arithmetic_mean",
                        "parameters": {"weights": [0.5, 0.5]},
                    },
                }
            }
        ],
    }

    open_search_client.transport.perform_request(
        "PUT", f"/_search/pipeline/{SEARCH_PIPELINE}", body=pipeline_body
    )

    open_search_client.indices.put_settings(
        index=guardrails_documents_index,
        body={"index": {"search": {"default_pipeline": SEARCH_PIPELINE}}},
    )

    if index_actions:
        try:
            logger.info(f"Indexing {len(documents)} documents in bulk")
            response = open_search_client.bulk(body=index_actions)

            if response.get("errors"):
                logger.error("Some documents failed to index:")
                for item in response.get("items", []):
                    if "error" in item.get("index", {}):
                        logger.error(
                            f"Failed to index document: {item['index']['error']}"
                        )
            else:
                logger.info(f"Successfully indexed {len(documents)} documents")
                return f"Successfully indexed {len(documents)} documents"

        except Exception as e:
            logger.error(f"Bulk indexing failed: {e}")
            return f"Bulk indexing failed: {e}"


@app.post(
    "/api/rag/embed-guardrails",
    tags=["RAG"],
    deprecated=True,
)
async def embed_guardrails(
    credentials: Annotated[HTTPBasicCredentials, Depends(security)],
    documents: list[str],
    request: Request,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    current_username_bytes = credentials.username.encode("utf8")
    correct_username_bytes = OPENK9_SECURITY_ADMIN_USERNAME.encode("utf-8")
    is_correct_username = secrets.compare_digest(
        current_username_bytes, correct_username_bytes
    )

    current_password_bytes = credentials.password.encode("utf8")
    correct_password_bytes = OPENK9_SECURITY_ADMIN_PASSWORD.encode("utf-8")
    is_correct_password = secrets.compare_digest(
        current_password_bytes, correct_password_bytes
    )

    if not (is_correct_username and is_correct_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )

    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    embedding_model_configuration = get_embedding_model_configuration(
        grpc_host=GRPC_DATASOURCE_HOST, tenant_id=tenant_id
    )
    vector_size = embedding_model_configuration.get("vector_size")

    embedded_documents = []

    for doc in documents:
        document = {
            "text": doc,
        }

        embedded_document = documents_embedding(
            grpc_host_embedding=GRPC_EMBEDDING_MODULE_HOST,
            embedding_model_configuration=embedding_model_configuration,
            document=document,
        )

        embedded_documents.extend(embedded_document)

    return save_guardrails_documents(
        OPENSEARCH_HOST, tenant_id, embedded_documents, vector_size
    )


@app.post(
    "/api/rag/upload-files",
    tags=["RAG"],
    summary="Upload and process multiple files for RAG",
    description="""This endpoint accepts multiple file uploads, validates them, processes the content, generates embeddings, 
    and stores them in OpenSearch for later retrieval. Files are processed individually, and failures in one file don't affect 
    processing of other files.""",
    responses=openapi.API_RAG_UPLOAD_FILES_RESPONSES,
)
async def upload_files(
    request: Request,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
    files: Annotated[
        list[UploadFile], File(description="Multiple files as UploadFile")
    ],
    chat_id: str,
):
    """
    Upload multiple files for RAG (Retrieval-Augmented Generation) processing.

    This endpoint allows users to upload multiple files which are then processed through
    a pipeline that includes validation, content extraction, embedding generation, and
    storage in OpenSearch for future retrieval in chat conversations.

    :param request: The incoming HTTP request
    :type request: Request
    :param headers: HTTP headers containing authentication and host information
    :type headers: models.CommonHeadersMinimal
    :param files: List of files to upload and process
    :type files: list[UploadFile]
    :param chat_id: Unique identifier for the chat session where documents will be available
    :type chat_id: str

    :return: JSON response indicating processing status for all files
    :rtype: JSONResponse

    :raises HTTPException:
        - 401 Unauthorized if authentication fails
        - 400 Bad Request if file limit exceeded or other validation errors

    **Authentication:**
        Requires Bearer token in Authorization header for user verification.

    **File Processing Flow:**
        1. User authentication and authorization validation
        2. File count validation (max files limit)
        3. Concurrent processing of all files
        4. Individual file validation (type, size)
        5. Content extraction and conversion to markdown
        6. Embedding generation via gRPC services
        7. Storage in OpenSearch with metadata

    **Response Status Codes:**

    - **200 OK**: All files processed successfully
    - **207 Multi-Status**: Partial success, some files processed, some failed
    - **400 Bad Request**: All files failed processing or file limit exceeded
    - **401 Unauthorized**: Authentication failed or invalid token

    **Example Responses:**

    Success (200):

    .. code-block:: json

        {
            "message": "All documents uploaded successfully.",
            "status": "success",
            "processed_files": ["document1.pdf", "document2.txt"]
        }

    Partial Success (207):

    .. code-block:: json

        {
            "message": "Some files were processed successfully, but others failed.",
            "status": "partial_success",
            "processed_files": ["document1.pdf"],
            "failed_files": [
                {"filename": "document2.pdf", "error": "File too large"}
            ]
        }

    Error (400):

    .. code-block:: json

        {
            "message": "All files failed to process.",
            "status": "error",
            "failed_files": [
                {"filename": "document1.pdf", "error": "Invalid document type"}
            ]
        }
    """
    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    token = (
        headers.authorization.replace(TOKEN_PREFIX, "")
        if headers.authorization
        else None
    )

    if token:
        decoded_token = decode_token(token)
        user_id = decoded_token[USER_ID_KEY]
    else:
        unauthorized_response()

    if len(files) > MAX_UPLOAD_FILES_NUMBER:
        logger.error(f"You can upload max {MAX_UPLOAD_FILES_NUMBER} files")
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"You can upload max {MAX_UPLOAD_FILES_NUMBER} files",
        )

    tasks = [
        process_file(
            file,
            user_id,
            chat_id,
            tenant_id,
            UPLOAD_FILE_EXTENSIONS,
            UPLOAD_DIR,
            MAX_UPLOAD_FILE_SIZE,
            OPENSEARCH_HOST,
            GRPC_DATASOURCE_HOST,
            GRPC_EMBEDDING_MODULE_HOST,
        )
        for file in files
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    processed_files = []
    failed_files = []

    for result in results:
        if isinstance(result, dict) and result.get("status") == "success":
            processed_files.append(result["filename"])
        elif isinstance(result, dict) and result.get("status") == "error":
            failed_files.append(
                {"filename": result["filename"], "error": result["error"]}
            )
        else:
            failed_files.append({"filename": "unknown", "error": str(result)})

    if processed_files and not failed_files:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "message": "All documents uploaded successfully.",
                "status": "success",
                "processed_files": processed_files,
            },
        )
    elif processed_files and failed_files:
        return JSONResponse(
            status_code=status.HTTP_207_MULTI_STATUS,
            content={
                "message": "Some files were processed successfully, but others failed.",
                "status": "partial_success",
                "processed_files": processed_files,
                "failed_files": failed_files,
            },
        )
    else:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "message": "All files failed to process.",
                "status": "error",
                "failed_files": failed_files,
            },
        )


def save_domains_documents(
    opensearch_host: str, tenant_id: str, documents: list, vector_size: int
):
    open_search_client = get_opensearch_client(opensearch_host)
    domain_documents_index = f"{tenant_id}-domain-documents-index"

    index_actions = []
    for doc in documents:
        index_actions.append({"index": {"_index": domain_documents_index}})
        index_actions.append(doc)

    if not open_search_client.indices.exists(index=domain_documents_index):
        index_body = {
            "settings": {"index": {"knn": True}},
            "mappings": {
                "properties": {
                    "timestamp": {"type": "date"},
                    "chunkText": {"type": "text"},
                    "domain": {"type": "keyword"},
                    "vector": {
                        "type": "knn_vector",
                        "dimension": vector_size,
                    },
                }
            },
        }

        open_search_client.indices.create(
            index=domain_documents_index,
            body=index_body,
        )

    pipeline_body = {
        "description": "Post processor for hybrid search",
        "phase_results_processors": [
            {
                "normalization-processor": {
                    "normalization": {"technique": "min_max"},
                    "combination": {
                        "technique": "arithmetic_mean",
                        "parameters": {"weights": [0.5, 0.5]},
                    },
                }
            }
        ],
    }

    open_search_client.transport.perform_request(
        "PUT", f"/_search/pipeline/{SEARCH_PIPELINE}", body=pipeline_body
    )

    open_search_client.indices.put_settings(
        index=domain_documents_index,
        body={"index": {"search": {"default_pipeline": SEARCH_PIPELINE}}},
    )

    if index_actions:
        try:
            logger.info(f"Indexing {len(documents)} documents in bulk")
            response = open_search_client.bulk(body=index_actions)

            if response.get("errors"):
                logger.error("Some documents failed to index:")
                for item in response.get("items", []):
                    if "error" in item.get("index", {}):
                        logger.error(
                            f"Failed to index document: {item['index']['error']}"
                        )
            else:
                logger.info(f"Successfully indexed {len(documents)} documents")
                return f"Successfully indexed {len(documents)} documents"

        except Exception as e:
            logger.error(f"Bulk indexing failed: {e}")
            return f"Bulk indexing failed: {e}"


@app.post(
    "/api/rag/embed-domains",
    tags=["RAG"],
    deprecated=True,
)
async def embed_domains(
    credentials: Annotated[HTTPBasicCredentials, Depends(security)],
    documents: list[dict],
    request: Request,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    current_username_bytes = credentials.username.encode("utf8")
    correct_username_bytes = OPENK9_SECURITY_ADMIN_USERNAME.encode("utf-8")
    is_correct_username = secrets.compare_digest(
        current_username_bytes, correct_username_bytes
    )

    current_password_bytes = credentials.password.encode("utf8")
    correct_password_bytes = OPENK9_SECURITY_ADMIN_PASSWORD.encode("utf-8")
    is_correct_password = secrets.compare_digest(
        current_password_bytes, correct_password_bytes
    )

    if not (is_correct_username and is_correct_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )

    if headers.x_tenant_id:
        tenant_id = headers.x_tenant_id
    else:
        logger.error("x_tenant_id header is missing or empty.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )

    embedding_model_configuration = get_embedding_model_configuration(
        grpc_host=GRPC_DATASOURCE_HOST, tenant_id=tenant_id
    )
    vector_size = embedding_model_configuration.get("vector_size")

    embedded_documents = []

    for doc in documents:
        text = doc.get("text")
        domain = doc.get("domain", "unknown")  # default safe

        document = {
            "text": text,
        }

        embedded_document = documents_embedding(
            grpc_host_embedding=GRPC_EMBEDDING_MODULE_HOST,
            embedding_model_configuration=embedding_model_configuration,
            document=document,
        )

        for chunk in embedded_document:
            chunk["domain"] = domain

        embedded_documents.extend(embedded_document)

    return save_domains_documents(
        OPENSEARCH_HOST, tenant_id, embedded_documents, vector_size
    )


# The labelled documents API is internal: the datasource calls it on behalf of
# the tenant admin, after checking the labels against the tenant's tables. It
# stays outside /api/rag, the only prefix the gateway routes to this module.
INTERNAL_DOCUMENTS_PATH = "/internal/documents/{kind}"


def _tenant_of(headers: models.CommonHeadersMinimal) -> str:
    if not headers.x_tenant_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing x_tenant_id header.",
        )
    return headers.x_tenant_id


def _embedder(tenant_id: str):
    """The embedding function of the tenant's model, and its vector size."""
    configuration = get_embedding_model_configuration(
        grpc_host=GRPC_DATASOURCE_HOST, tenant_id=tenant_id
    )

    def embed(text):
        return documents_embedding(
            grpc_host_embedding=GRPC_EMBEDDING_MODULE_HOST,
            embedding_model_configuration=configuration,
            document={"text": text},
        )

    return embed, configuration.get("vector_size")


def _empty_text(error: labelled_documents.EmptyTextError):
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
    )


def _vector_size(error: labelled_documents.VectorSizeError):
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(error))


def _document_not_found(document_id: str):
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Document {document_id} not found.",
    )


@app.get(INTERNAL_DOCUMENTS_PATH, tags=["Internal"])
def list_labelled_documents(
    kind: DocumentKind,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
    label: str | None = None,
    unlabelled: bool = False,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    """A page of the documents, filtered by label or without one."""
    tenant_id = _tenant_of(headers)
    return labelled_documents.list_documents(
        get_opensearch_client(OPENSEARCH_HOST),
        kind,
        kind.index(tenant_id),
        label,
        unlabelled,
        page,
        size,
    )


@app.get(f"{INTERNAL_DOCUMENTS_PATH}/counts", tags=["Internal"])
def count_labelled_documents(
    kind: DocumentKind,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """The number of documents for each label, without one, and in all."""
    tenant_id = _tenant_of(headers)
    return labelled_documents.count_documents(
        get_opensearch_client(OPENSEARCH_HOST), kind, kind.index(tenant_id)
    )


@app.post(INTERNAL_DOCUMENTS_PATH, tags=["Internal"])
def add_labelled_documents(
    kind: DocumentKind,
    documents: list[models.LabelledText],
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Embed and index the texts, each with its label."""
    tenant_id = _tenant_of(headers)
    embed, vector_size = _embedder(tenant_id)
    try:
        ids = labelled_documents.add_documents(
            get_opensearch_client(OPENSEARCH_HOST),
            kind,
            kind.index(tenant_id),
            [(document.text, document.label) for document in documents],
            embed,
            vector_size,
        )
    except labelled_documents.EmptyTextError as error:
        raise _empty_text(error)
    except labelled_documents.VectorSizeError as error:
        raise _vector_size(error)
    return {"ids": ids}


@app.put(f"{INTERNAL_DOCUMENTS_PATH}/{{document_id}}/label", tags=["Internal"])
def update_labelled_document_label(
    kind: DocumentKind,
    document_id: str,
    update: models.LabelUpdate,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Change the label of a document, or remove it, keeping its vector."""
    tenant_id = _tenant_of(headers)
    try:
        ids = labelled_documents.update_label(
            get_opensearch_client(OPENSEARCH_HOST),
            kind,
            kind.index(tenant_id),
            document_id,
            update.label,
        )
    except NotFoundError:
        raise _document_not_found(document_id)
    return {"ids": ids}


@app.put(f"{INTERNAL_DOCUMENTS_PATH}/{{document_id}}/text", tags=["Internal"])
def update_labelled_document_text(
    kind: DocumentKind,
    document_id: str,
    update: models.TextUpdate,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Replace a document with the chunks of a new text, keeping its label."""
    tenant_id = _tenant_of(headers)
    embed, vector_size = _embedder(tenant_id)
    try:
        ids = labelled_documents.update_text(
            get_opensearch_client(OPENSEARCH_HOST),
            kind,
            kind.index(tenant_id),
            document_id,
            update.text,
            embed,
            vector_size,
        )
    except NotFoundError:
        raise _document_not_found(document_id)
    except labelled_documents.EmptyTextError as error:
        raise _empty_text(error)
    except labelled_documents.VectorSizeError as error:
        raise _vector_size(error)
    return {"ids": ids}


@app.post(f"{INTERNAL_DOCUMENTS_PATH}/move", tags=["Internal"])
def move_labelled_documents(
    kind: DocumentKind,
    move: models.DocumentsMove,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Move every document of a label to another one, or to none."""
    tenant_id = _tenant_of(headers)
    updated = labelled_documents.move_documents(
        get_opensearch_client(OPENSEARCH_HOST),
        kind,
        kind.index(tenant_id),
        move.source,
        move.target,
    )
    return {"updated": updated}


@app.post(f"{INTERNAL_DOCUMENTS_PATH}/delete", tags=["Internal"])
def delete_labelled_documents(
    kind: DocumentKind,
    documents: models.DocumentIds,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Delete the documents."""
    tenant_id = _tenant_of(headers)
    deleted = labelled_documents.delete_documents(
        get_opensearch_client(OPENSEARCH_HOST), kind.index(tenant_id), documents.ids
    )
    return {"deleted": deleted}


@app.post(f"{INTERNAL_DOCUMENTS_PATH}/reindex", tags=["Internal"])
def reindex_labelled_documents(
    kind: DocumentKind,
    headers: Annotated[models.CommonHeadersMinimal, Header()],
):
    """Embed every document again with the current model of the tenant."""
    tenant_id = _tenant_of(headers)
    embed, vector_size = _embedder(tenant_id)
    reindexed = labelled_documents.reindex_documents(
        get_opensearch_client(OPENSEARCH_HOST),
        kind,
        kind.index(tenant_id),
        embed,
        vector_size,
    )
    return {"reindexed": reindexed}


@app.get(
    "/api/rag/info",
    response_model=models.RagInfo,
    summary="Tell which RAG module is installed",
    description="Returns the name of the RAG module that answers on /api/rag. "
    "Public: it exposes no tenant data.",
    tags=["Health Checks"],
)
async def get_rag_info():
    return models.RagInfo(module="orchestrated")


@app.get(
    "/health",
    summary="Check the health status of the Rag module",
    description="Returns the current health status of the Rag module.",
    tags=["Health Checks"],
)
async def get_health():
    return {"status": "UP"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5000)
