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
Contratti tipati tra i livelli dell'orchestrazione agentica (design §4).

Sono normali ``pydantic.BaseModel`` (stesso stile di ``app/models/models.py``). In PydanticAI
diventano ``output_type`` degli agent o parametri tipati dei tool.
"""

from typing import Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator

# ── Orchestratore → sub-agent (contratto comune a TUTTI i sub-agent-tool) ──


class SubAgentRequest(BaseModel):
    """Richiesta dell'orchestratore verso un sub-agent (oggi: Discovery Agent)."""

    question: str = Field(
        ..., description="Sotto-domanda autoconsistente per il sub-agent"
    )
    hints: str = Field(
        "",
        description="Indicazioni dell'orchestratore: dominio atteso, vincoli, cosa cercare",
    )


# ── Discovery Agent → Retriever (funzione vera) ──


class RetrieveRequest(BaseModel):
    """Parametri di retrieval scelti dal Discovery Agent.

    ``top_k`` / ``range`` / ``chunk_window`` NON stanno qui: vengono da ``RAGConfiguration``.
    """

    question: str = Field(..., description="Query di retrieval")
    domains: Optional[list[str]] = Field(
        None,
        description=(
            "Filtro dominio. I valori ammessi sono iniettati come XML <domains> nel system "
            "prompt del Discovery e validati a runtime contro i domini del tenant. Un dominio "
            "inventato viene scartato (= nessun filtro)."
        ),
    )


# ── Discovery Agent — output dell'LLM (sceglie SOLO gli id) ──


class DiscoveryUnanswerable(BaseModel):
    """L'LLM del Discovery dichiara che i documenti trovati non permettono di rispondere."""

    reason: str = Field(
        ..., description="Perche' non e' rispondibile dai documenti trovati"
    )


class DiscoverySelection(BaseModel):
    """L'LLM del Discovery seleziona i candidati pertinenti, per numero, tra i risultati del
    retriever: il codice traduce i numeri negli id."""

    candidates: list[int] = Field(
        ..., description="The numbers of the chosen candidates, as the retriever shows them"
    )


#: output_type del Discovery Agent (union tipata)
DiscoveryLLMOutput = Union[DiscoveryUnanswerable, DiscoverySelection]


def _heading(label: str, title: Optional[str], domain: Optional[str]) -> str:
    """«Label — Titolo (dominio)», con titolo e dominio solo se ci sono."""
    return label + (f" — {title}" if title else "") + (f" ({domain})" if domain else "")


class Candidate(BaseModel):
    """Un candidato del retriever come lo legge il Discovery: un blocco di testo con il suo numero
    locale, il titolo, il dominio e l'anteprima. L'id resta nel codice."""

    number: int
    document_id: str
    title: Optional[str] = None
    domain: Optional[str] = None
    preview: str = ""

    def render(self) -> str:
        return f"{_heading(f'Candidate [{self.number}]', self.title, self.domain)}\n{self.preview}"


# ── Post-processing del Discovery: id → contenuto (chunk raggruppati per document_id) ──


class DiscoveredDocument(BaseModel):
    """Documento assemblato dal post-processing deterministico del Discovery.

    Niente ``score``: confonde il modello (design §4).
    """

    document_id: str
    content: str = Field(
        ..., description="chunk uniti (riuso di get_context_window_merged)"
    )
    title: Optional[str] = Field(
        None, description="opzionale: dipende dal dynamic_metadata del tenant"
    )
    domain: Optional[str] = None


class DeliveredSource(BaseModel):
    """Un documento consegnato come lo legge l'orchestratore: un blocco di testo con il numero di
    fonte, quello dei marcatori, il titolo, il dominio e il testo con gli a capo veri. L'id resta
    nel codice."""

    source: int
    document_id: str
    content: str
    title: Optional[str] = None
    domain: Optional[str] = None

    def render(self) -> str:
        return f"{_heading(f'Source [{self.source}]', self.title, self.domain)}\n{self.content}"


class ToolSource(BaseModel):
    """Il risultato di un tool MCP come lo legge l'orchestratore: una fonte numerata come un
    documento, con il titolo composto dal codice (tool e argomenti) e il server al posto del
    dominio."""

    source: int
    title: str
    server: str
    content: str

    def render(self) -> str:
        return f"{_heading(f'Source [{self.source}]', self.title, self.server)}\n{self.content}"


class DiscoveryResult(BaseModel):
    """Cio' che l'orchestratore riceve dal Discovery Agent: id + chunk dei doc scelti."""

    documents: list[DiscoveredDocument] = Field(default_factory=list)


#: Ciò che arriva effettivamente all'orchestratore dal tool di delega
DiscoveryOutcome = Union[DiscoveryUnanswerable, DiscoveryResult]


# ── Documenti citati, per l'evento SSE DOCUMENT ──


class DocumentRef(BaseModel):
    """Riferimento a un documento citato, per l'evento SSE DOCUMENT."""

    #: ``None`` solo per una fonte della history di un utente anonimo il cui client non manda l'id
    document_id: Optional[str] = None
    title: Optional[str] = None
    url: Optional[str] = None
    score: Optional[float] = None
    domain: Optional[str] = None
    #: numero della fonte nei marcatori ``[n]`` della risposta; ``None`` se la risposta non ne ha
    ordinal: Optional[int] = None
    #: citazioni testuali prese dalla fonte, con ``retrieve_citations`` attivo
    quotes: Optional[list[str]] = None


# ── Orchestratore — output finale ──


class OrchestratorOutput(BaseModel):
    """Output finale dell'orchestratore (output_type dell'Agent)."""

    status: Literal["ok", "unanswerable"]
    message: str
    used_sources: list[int] = Field(
        default_factory=list,
        description="the source numbers of the documents your answer takes its statements from",
    )
    citations: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "quotes per marked source number, copied verbatim from the source; "
            "only when the instructions ask for them"
        ),
    )

    @field_validator("used_sources", mode="before")
    @classmethod
    def lenient_used_sources(cls, v):
        # as the quotes: a malformed list is dropped, not allowed to fail the turn; a number
        # written as "[3]" or "3" still counts (the numbers are checked against the sources)
        if not isinstance(v, list):
            return []
        numbers = []
        for item in v:
            try:
                numbers.append(int(str(item).strip("[] ")))
            except ValueError:
                continue
        return numbers

    @field_validator("citations", mode="before")
    @classmethod
    def lenient_citations(cls, v):
        # a streamed run cannot ask the model to fix its output: malformed quotes are dropped,
        # not allowed to fail the turn (the quotes are checked against the sources anyway)
        if not isinstance(v, dict):
            return {}
        return {
            str(key): [q for q in (raw if isinstance(raw, list) else [raw]) if isinstance(q, str)]
            for key, raw in v.items()
        }

    @field_validator("status", mode="before")
    @classmethod
    def error_is_an_answer(cls, v):
        # a real failure is an exception, decided by the code: an "error" written by the model is
        # an answer like any other, and goes to the Verifier. Turned into "ok" rather than
        # refused, because a streamed run cannot ask the model to fix its output
        return "ok" if v == "error" else v


# Output dell'orchestratore con ``retrieve_citations`` attivo: la risposta porta i marcatori
# ``[n]``. Chiesti solo nel prompt, il modello li scriveva di rado (0 risposte su 10 con
# gpt-4.1-mini, 9 su 10 chiedendoli anche nella descrizione del campo). La nota sta in un
# commento perche' pydantic-ai manda la docstring al modello come descrizione dello strumento
# di output: qui, al posto di quella di OrchestratorOutput, toglieva i marcatori.
class MarkedOrchestratorOutput(OrchestratorOutput):
    """Output finale dell'orchestratore (output_type dell'Agent)."""

    message: str = Field(
        description=(
            "the answer for the user; end every sentence taken from a document with the source "
            "number of that document in square brackets, before the full stop, like this: "
            "SMC opera dal 1995 [2]"
        ),
    )


# ── Verifier (opzionale) — output dell'LLM che valuta OrchestratorOutput ──


class VerificationOk(BaseModel):
    """La verifica passa: l'output dell'orchestratore e' adeguato."""

    status: Literal["ok"] = "ok"


class UnsupportedClaim(BaseModel):
    """Frase della risposta che la fonte citata non sostiene, con l'azione per ripararla."""

    claim: str = Field(..., description="The answer's sentence, quoted as written")
    action: Literal["cite", "search", "remove"] = Field(
        ...,
        description=(
            "cite: another delivered source supports it, give its number in `source`; "
            "search: the documents do not mention it, a further search may find it; "
            "remove: the documents contradict it, or it cannot come from documents at all"
        ),
    )
    source: Optional[int] = Field(
        None, description="For cite: the number of the delivered source that supports it"
    )


class VerificationFailed(BaseModel):
    """La verifica fallisce: diventa il messaggio di ``ModelRetry`` con le istruzioni di
    riparazione per l'orchestratore (vedi ``orchestrator.repair_instructions``)."""

    reason: str = Field(
        ..., description="Perche' la risposta non e' adeguata → alimenta ModelRetry"
    )
    unsupported_claims: list[UnsupportedClaim] = Field(
        default_factory=list,
        description="Every sentence of the answer that the source it cites does not support",
    )
    missing_items: list[str] = Field(
        default_factory=list,
        description=(
            "Every item the delivered documents contain and the answer leaves out, each with "
            "its source number, like this: malattia [3]"
        ),
    )


#: output_type del Verifier (union tipata)
VerifierOutput = Union[VerificationOk, VerificationFailed]
