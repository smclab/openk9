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
"""
Intent detection: the domains of the tenant a question belongs to, as in agentic-rag-module.

The detected domains become the domain filter of the Discovery searches. Two levels:

1. the question is searched among the domain documents of the tenant
   (``<tenant_id>-domain-documents-index``) with a pure KNN query, and every
   domain with a document at ``domain_threshold`` or more is kept;
2. if none reaches the threshold, the model classifies the question among the
   first ``llm_candidates`` domains of the tenant by score, with their
   descriptions.

Only the domains of the tenant (``intent_domains``) count, on both levels. A
tenant without domains or without domain documents has nothing to detect:
neither the embedding nor the model is paid for.
"""

import asyncio
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from app.external_services.grpc.grpc_client import get_embedding_model_configuration
from app.rag.agentic import retrieval
from app.rag.agentic.deps import AgenticDeps
from app.utils.logger import get_logger, log_context

logger = get_logger(__name__)

DOMAIN_INSTRUCTION = """You are a user intent classification system.

Your task is to:
1. Analyze the user's query
2. Identify the main intents
3. Assign the query to the one available domain it belongs to most
4. If no domain seems appropriate, return an empty string

---

AVAILABLE DOMAINS (name: description):
{possible_domains}

---

RULES:
- You must choose EXACTLY one domain from the provided ones
- Do not invent new domains
- If the query is ambiguous, choose the most likely domain
- If the query cannot be clearly classified, return an empty string
- Do not add any extra text outside the required format
"""


class Domain(BaseModel):
    domain: Optional[List[str]] = Field(default=None, description="Detected domain")

    @field_validator("domain", mode="before")
    @classmethod
    def force_list(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            return None if v.strip() == "" else [v]
        return v


def intent_detection_enabled(rag_type: str, rag_configuration: dict) -> bool:
    """Intent detection runs for the chat RAG types when the tenant turns it on with
    ``enable_intent_detection``."""
    if rag_type == "SIMPLE_GENERATE":
        return False
    return bool(rag_configuration.get("enable_intent_detection", False))


def llm_candidates(intent_domains: list[dict], documents: list[dict], limit) -> list[dict]:
    """The domains of the tenant offered to the model: first the ones with a domain document
    among ``documents``, by their best score, then the others in the order of the tenant; the
    first ``limit`` of them, all with None."""
    best_scores = {}
    for document in documents:
        domain, score = document["domain"], document["score"]
        best_scores[domain] = max(score, best_scores.get(domain, score))
    ranked = sorted(
        intent_domains,
        key=lambda d: (d["name"] not in best_scores, -best_scores.get(d["name"], 0)),
    )
    return ranked if limit is None else ranked[:limit]


def _format_domains(intent_domains: list[dict]) -> str:
    return "\n".join(
        f"- {d['name']}: {d['description']}" if d["description"] else f"- {d['name']}"
        for d in intent_domains
    )


async def classify_domain_with_llm(
    model, query: str, candidates, usage=None, conversation_id=None
) -> List[str]:
    """The domains the model gives to ``query`` among ``candidates``, the domains of the
    tenant as name and description. A name that is not among them is dropped: as a filter
    it would match no document."""
    from pydantic_ai import Agent

    agent = Agent(
        model,
        name="intent_detection",
        output_type=Domain,
        system_prompt=DOMAIN_INSTRUCTION.format(possible_domains=_format_domains(candidates)),
    )
    result = await agent.run(query, usage=usage, conversation_id=conversation_id)
    answer = result.output.domain or []
    names = {d["name"] for d in candidates}
    domains = [d for d in answer if d in names]
    if domains != answer:
        logger.warning(f"[input_domain] model domains {answer} not of the tenant: kept {domains}")
    return domains


async def detect_domains(*, query: str, deps: AgenticDeps) -> tuple[list[str], list[str]]:
    """
    Detect the domains of ``query``.

    :return: ``(configured, detected)``: the domains of the tenant, which the
        Discovery may choose from, and the ones detected for ``query``, the
        domain filter of the searches. Empty detected domains mean no filter.
    """
    context = log_context(tenant_id=deps.tenant_id, user_id=deps.user_id, chat_id=deps.chat_id)
    intent_domains = deps.rag_configuration.get("intent_domains") or []
    if not intent_domains:
        logger.info(f"[input_domain] domain=None source=not_configured {context}")
        return [], []

    index = f"{deps.tenant_id}-domain-documents-index"
    # OpenSearch and the embedding service answer in a thread, off the event loop
    if not await asyncio.to_thread(
        retrieval.get_domains, opensearch_host=deps.opensearch_host, index=index
    ):
        logger.info(f"[input_domain] domain=None source=no_domain_documents {context}")
        return [], []

    configured = [d["name"] for d in intent_domains]
    threshold = deps.rag_configuration.get("domain_threshold")
    embedding_model_configuration = await asyncio.to_thread(
        get_embedding_model_configuration,
        grpc_host=deps.grpc_host_datasource,
        tenant_id=deps.tenant_id,
    )
    documents = await asyncio.to_thread(
        retrieval.retrieve_domain_documents,
        opensearch_host=deps.opensearch_host,
        grpc_host_embedding=deps.grpc_host_embedding,
        embedding_model_configuration=embedding_model_configuration,
        index=index,
        search_text=query,
    )
    # a domain document with a domain the tenant does not have would filter on a domain no
    # content belongs to: it is ignored
    documents = [d for d in documents if d["domain"] in configured]
    logger.debug(f"[input_domain] retrieved {len(documents)} docs threshold={threshold}")
    for document in documents:
        logger.debug(f"[input_domain] doc domain={document['domain']} score={document['score']}")

    detected = list(dict.fromkeys(d["domain"] for d in documents if d["score"] >= threshold))
    source = "threshold"
    if not detected:
        candidates = llm_candidates(
            intent_domains, documents, deps.rag_configuration.get("llm_candidates")
        )
        logger.debug(
            f"[input_domain] no domain above threshold, model among "
            f"{[d['name'] for d in candidates]}"
        )
        if candidates:
            detected = await classify_domain_with_llm(
                deps.orchestrator_model,
                query,
                candidates,
                usage=deps.usage,
                conversation_id=deps.chat_id,
            )
        source = "llm"
    logger.info(f"[input_domain] domain={detected or None} source={source} {context}")
    return configured, detected
