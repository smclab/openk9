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
"""The Verifier as a checker of citations (#2781).

First checks in the code, without a model: every cited number is a source of the conversation,
and the figures and proper names of a sentence are in the text of the source it cites. Then one
judgment of the model, in a single request: for every sentence, whether the cited source supports
it, another delivered source does (the fix is to change the number) or none does; for a question
that asks for a list, the items the delivered documents have and the answer leaves out; and an
answer that says the documents do not answer is judged too. The verdict, sentence by sentence,
is the correction message for the orchestrator.

The turns run in process: the real orchestrator and Discovery with a scripted model.
"""

import asyncio
import re

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag.agentic import citations, entrypoint, orchestrator, verifier
from app.rag.agentic.contracts import (
    OrchestratorOutput,
    UnsupportedClaim,
    VerificationFailed,
)
from app.rag.agentic.deps import AgenticDeps

MANUALE = {"document_id": "manuale", "title": "Manuale ferie", "content": "Le ferie sono 26 giorni."}
CONTRATTO = {"document_id": "contratto", "title": "Contratto", "content": "Il preavviso e' di 30 giorni."}
ASSENZE = {
    "document_id": "assenze",
    "title": "Regolamento assenze",
    "content": "Le assenze sono di tre tipi: ferie, permessi e malattia.",
}


def _deps(*documents, **rag_configuration):
    deps = AgenticDeps(
        rag_configuration={"enable_intent_detection": False, **rag_configuration},
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )
    for document in documents:
        deps.discovered[document["document_id"]] = dict(document)
        deps.delivered_ids.append(document["document_id"])
        citations.deliver(deps, document["document_id"], document["content"])
    return deps


def _ok(message):
    return OrchestratorOutput(status="ok", message=message)


# --------------------------------------------------------------------------- #
# The checks in the code                                                       #
# --------------------------------------------------------------------------- #
def test_a_figure_missing_from_the_cited_source_is_flagged():
    deps = _deps(MANUALE, CONTRATTO)

    findings = verifier.citation_checks(deps, "Le ferie sono 26 giorni [2].")

    assert findings == ['"Le ferie sono 26 giorni [2]." - not in source [2]: 26']


def test_a_proper_name_missing_from_the_cited_source_is_flagged():
    deps = _deps(MANUALE)

    findings = verifier.citation_checks(deps, "Le ferie le approva Mario Rossi [1].")

    assert findings == ['"Le ferie le approva Mario Rossi [1]." - not in source [1]: Mario, Rossi']


def test_a_number_out_of_the_source_list_is_flagged():
    deps = _deps(MANUALE)

    findings = verifier.citation_checks(deps, "Le ferie sono 26 giorni [4].")

    assert findings == ['"Le ferie sono 26 giorni [4]." - [4] is not a source']


def test_a_sentence_that_passes_the_checks_has_no_finding():
    deps = _deps(MANUALE, CONTRATTO)

    findings = verifier.citation_checks(
        deps, "Le ferie sono 26 giorni [1]. Il preavviso e' di 30 giorni [2]. Buona giornata."
    )

    assert findings == []


def _verifier_prompts(deps, output, completeness_verdict=None):
    """The prompts of the two requests of the Verifier, by system prompt: ``citations`` and
    ``completeness``. The citations approve; the completeness answers ``completeness_verdict``
    (``None`` approves). Returns the prompts and the merged verdict."""
    prompts = {}

    def judge(messages, info: AgentInfo) -> ModelResponse:
        system = messages[0].parts[0].content
        kind = "completeness" if system == verifier.COMPLETENESS_SYSTEM_PROMPT else "citations"
        prompts[kind] = messages[-1].parts[-1].content
        verdict = completeness_verdict if kind == "completeness" else None
        name = "VerificationOk" if verdict is None else "VerificationFailed"
        tool = next(tool for tool in info.output_tools if name in tool.name)
        return ModelResponse(parts=[ToolCallPart(tool.name, verdict or {"status": "ok"})])

    verdict = asyncio.run(verifier.verify(output=output, deps=deps, model=FunctionModel(judge)))
    return prompts, verdict


def test_the_findings_go_to_the_citation_judgment():
    deps = _deps(MANUALE, CONTRATTO)
    deps.question = "Quante ferie ho?"

    prompts, _ = _verifier_prompts(deps, _ok("Le ferie sono 26 giorni [2]."))

    finding = 'Automatic checks:\n- "Le ferie sono 26 giorni [2]." - not in source [2]: 26'
    assert finding in prompts["citations"]
    assert "Automatic checks" not in prompts["completeness"]


def test_without_findings_the_prompt_says_so():
    deps = _deps(MANUALE)
    deps.question = "Quante ferie ho?"

    prompts, _ = _verifier_prompts(deps, _ok("Le ferie sono 26 giorni [1]."))

    assert "Automatic checks: none" in prompts["citations"]


def test_lists_and_refusals_are_judged_in_a_request_of_their_own():
    """With one judgment for everything gpt-4.1-mini checked the citations only: the lists and
    the "not found" answers have a request of their own, with the question, the answer and the
    documents."""
    deps = _deps(ASSENZE)
    deps.question = "Quali tipi di assenza ci sono?"
    answer = "Le assenze sono ferie e permessi [1]."

    prompts, _ = _verifier_prompts(deps, _ok(answer))

    assert set(prompts) == {"citations", "completeness"}
    assert prompts["completeness"].startswith(f"User question:\n{deps.question}")
    assert answer in prompts["completeness"]
    assert ASSENZE["content"] in prompts["completeness"]


def test_the_two_verdicts_become_one():
    deps = _deps(ASSENZE)
    deps.question = "Quali tipi di assenza ci sono?"
    missing = {"reason": "incomplete list", "missing_items": ["malattia [1]"]}

    _, verdict = _verifier_prompts(deps, _ok("Le assenze sono ferie e permessi [1]."), missing)

    assert isinstance(verdict, VerificationFailed)
    assert verdict.reason == "incomplete list"
    assert verdict.missing_items == ["malattia [1]"]


def test_each_prompt_asks_for_its_own_checks():
    citations_rule = verifier.VERIFIER_SYSTEM_PROMPT
    completeness_rule = verifier.COMPLETENESS_SYSTEM_PROMPT

    assert '"cite"' in citations_rule
    assert "missing_items" not in citations_rule
    assert "missing_items" in completeness_rule
    assert "do not cover" in completeness_rule and "do not answer" in completeness_rule
    assert "Do not reject an answer for being incomplete" not in citations_rule


# --------------------------------------------------------------------------- #
# The verdict becomes the correction                                           #
# --------------------------------------------------------------------------- #
def _turn(found, answers, verdicts, *, status="ok", **rag_configuration):
    """A turn with the Verifier on, after the answer (#2784): the orchestrator searches, then
    answers ``answers[i]`` at its i-th attempt (the answer, then the correction); the same model
    judges as Verifier with ``verdicts`` in turn (``None`` approves). Returns the output the user
    keeps, the correction prompts and the Verifier prompts."""
    retry_prompts, verifier_prompts = [], []
    verdicts = list(verdicts)

    def model(messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        names = {tool.name: tool for tool in info.output_tools}
        if any("VerificationOk" in name for name in names):
            verifier_prompts.append(last.content)
            verdict = verdicts.pop(0) if verdicts else None
            kind = "VerificationOk" if verdict is None else "VerificationFailed"
            name = next(name for name in names if kind in name)
            return ModelResponse(parts=[ToolCallPart(name, verdict or {"status": "ok"})])
        prompts = [p.content for m in messages for p in m.parts if p.part_kind == "user-prompt"]
        attempt = len(prompts) - 1  # the correction comes as a new prompt
        # the answer searches first; the correction answers with the documents already found
        if last.part_kind == "user-prompt" and not attempt:
            return ModelResponse(parts=[ToolCallPart("discover", {"request": {"question": "q"}})])
        retry_prompts[:] = prompts[1:]
        args = {"status": status if not attempt else "ok", "message": answers[attempt]}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    def discovery_model(messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        if last.part_kind == "tool-return":
            selection = next(t for t in info.output_tools if "Selection" in t.name)
            chosen = [int(n) for n in re.findall(r"^Candidate \[(\d+)\]", last.content, re.M)]
            return ModelResponse(parts=[ToolCallPart(selection.name, {"candidates": chosen})])
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": "q"})])

    deps = _deps(enable_verifier=True, max_iterations=1, **rag_configuration)
    deps.orchestrator_model = FunctionModel(model)
    deps.discovery_model = FunctionModel(discovery_model)
    deps.retrieve_fn = lambda **_: [dict(document) for document in found]
    return _verified_turn(deps), retry_prompts, verifier_prompts


def _verified_turn(deps, model=None):
    """The answer, then the Verifier and its correction as the turn runs them: the output the
    user keeps."""

    async def turn():
        output, refs, result = await orchestrator.run_orchestrator(
            question="domanda", deps=deps, model=model
        )
        answer = {"output": output, "refs": refs, "result": result}
        async for _ in entrypoint.verification_events(answer, deps=deps, guard={}):
            pass
        return answer["output"]

    return asyncio.run(turn())


def test_a_sentence_with_the_wrong_number_is_fixed_by_changing_the_number():
    """Scenario: una frase con il numero sbagliato si corregge cambiando numero."""
    cite = {
        "reason": "wrong source",
        "unsupported_claims": [
            {"claim": "26 giorni di ferie [2].", "action": "cite", "source": 1}
        ],
    }

    output, retry_prompts, verifier_prompts = _turn(
        [MANUALE, CONTRATTO], ["26 giorni di ferie [2].", "26 giorni di ferie [1]."], [cite]
    )

    assert "not in source [2]: 26" in verifier_prompts[0]
    assert '"26 giorni di ferie [2].": source [1] supports it: cite [1] instead of [2].' in (
        retry_prompts[0]
    )
    assert output.message == "26 giorni di ferie [1]."


def test_an_incomplete_list_goes_back():
    """Scenario: un elenco incompleto torna indietro."""
    missing = {"reason": "incomplete list", "missing_items": ["malattia [1]"]}

    output, retry_prompts, _ = _turn(
        [ASSENZE],
        ["Le assenze sono ferie e permessi [1].", "Ferie, permessi e malattia [1]."],
        [missing],
    )

    assert "Items of the documents the answer leaves out" in retry_prompts[0]
    assert "- malattia [1]" in retry_prompts[0]
    assert output.message == "Ferie, permessi e malattia [1]."


def test_a_false_not_found_goes_back():
    """Scenario: un falso «non ho trovato» torna indietro."""
    refusal = {
        "reason": "the documents answer",
        "unsupported_claims": [
            {"claim": "I documenti non parlano delle ferie.", "action": "remove"}
        ],
        "missing_items": ["Le ferie sono 26 giorni [1]"],
    }

    output, retry_prompts, verifier_prompts = _turn(
        [MANUALE],
        ["I documenti non parlano delle ferie.", "Le ferie sono 26 giorni [1]."],
        [refusal],
        status="unanswerable",
        verify_unanswerable=True,
    )

    assert "I documenti non parlano delle ferie." in verifier_prompts[0]
    assert "- Le ferie sono 26 giorni [1]" in retry_prompts[0]
    assert output.message == "Le ferie sono 26 giorni [1]."


def test_a_not_found_is_not_judged_without_verify_unanswerable():
    """Senza ``verify_unanswerable`` un «non ho trovato» passa senza giudizio, anche con documenti
    consegnati: niente chiamata in piu' al Verifier."""
    output, retry_prompts, verifier_prompts = _turn(
        [MANUALE], ["I documenti non parlano delle ferie."], [], status="unanswerable"
    )

    assert verifier_prompts == []
    assert retry_prompts == []
    assert output.status == "unanswerable"


def test_an_unanswerable_without_documents_is_not_judged(monkeypatch):
    async def boom(**_):
        raise AssertionError("with no document delivered there is nothing to check a refusal on")

    monkeypatch.setattr(orchestrator.verifier, "verify", boom)

    def model(messages, info: AgentInfo) -> ModelResponse:
        args = {"status": "unanswerable", "message": "Non ho trovato nulla."}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    output = _verified_turn(
        _deps(enable_verifier=True, verify_unanswerable=True), FunctionModel(model)
    )

    assert output.status == "unanswerable"


def test_the_repair_says_what_to_do_with_every_sentence():
    verdict = VerificationFailed(
        reason="r",
        unsupported_claims=[
            UnsupportedClaim(claim="A [2].", action="cite", source=1),
            UnsupportedClaim(claim="B.", action="cite", source=3),
            UnsupportedClaim(claim="C [1].", action="search"),
            UnsupportedClaim(claim="D [1].", action="remove"),
        ],
        missing_items=["E [2]"],
    )

    lines = orchestrator.repair_instructions(verdict).splitlines()

    assert '- "A [2].": source [1] supports it: cite [1] instead of [2].' in lines
    assert '- "B.": source [3] supports it: cite [3].' in lines
    assert any(line.startswith('- "C [1].": call `discover`') for line in lines)
    assert '- "D [1].": remove it from the answer.' in lines
    assert "- E [2]" in lines


# --------------------------------------------------------------------------- #
# #2782: statements of absence                                                 #
# --------------------------------------------------------------------------- #
TEMPO_PIENO = {
    "document_id": "manuale",
    "title": "Manuale ferie",
    "content": "26 giorni per i dipendenti a tempo pieno.",
}
ABSENCE_ANSWER = "26 giorni per il tempo pieno [1]; i documenti non riportano il caso del part-time."


def test_a_correct_statement_of_absence_is_approved():
    """Scenario: una frase di assenza corretta viene approvata."""
    deps = _deps(TEMPO_PIENO)
    deps.question = "Quante ferie ha un part-time?"

    prompts, _ = _verifier_prompts(deps, _ok(ABSENCE_ANSWER))

    # the code finds nothing to flag, and the citation prompt says the statement needs no source:
    # whether it is true is the judgment of the completeness request
    assert "Automatic checks: none" in prompts["citations"]
    rule = verifier.VERIFIER_SYSTEM_PROMPT
    assert "do not cover" in rule and "needs no source" in rule


def test_a_false_statement_of_absence_is_rejected():
    """Scenario: una frase di assenza falsa viene bocciata."""
    rule = verifier.COMPLETENESS_SYSTEM_PROMPT.split("do not cover something", 1)[1]
    rule = rule.split("\n\n", 1)[0]

    assert "If one of them covers it" in rule
    assert '"remove"' in rule and "missing_items" in rule
