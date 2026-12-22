## Description

The **Orchestrated RAG Module** is the successor of `agentic-rag-module`: a
Retrieval-Augmented Generation service in which an orchestrator agent delegates
the search to a Discovery agent, possibly more than once, and answers only from
the documents it receives. The agents run on PydanticAI; the HTTP API and the
chat storage are those of `agentic-rag-module`, and so is most of the RAG
configuration, so an installation uses one module or the other behind the same
gateway.

## How it answers

`/api/rag/generate`, `/api/rag/chat` and `/api/rag/chat-tool` answer through
the orchestrator: input guardrail, intent detection, then the orchestrator,
which delegates each search to a Discovery agent, possibly more than once, and
answers only from the documents delivered to it, marking each sentence with the
number of its source. The answer is streamed as it is written, through the
output guardrail. The architecture page of the documentation,
`docs/docs/architecture/orchestrated-rag-module.md`, describes the turn.

Chat management (`/api/rag/user-chats`, `/api/rag/chat/{chat_id}`), uploads,
`embed-domains`, `embed-guardrails` (deprecated), the internal API of the
guardrail and domain documents (`/internal/documents/{kind}`, called by the
datasource), `/api/rag/evaluate` and `/health` work as in `agentic-rag-module`.

### Choosing the module

An installation uses this module or `agentic-rag-module`, never both. The API
Gateway sends the RAG requests to the host of its `openk9.rag.host` Helm value
(`io.openk9.apigw.rag-url`): the README of the
`helm-charts/03-gen-ai/openk9-orchestrated-rag-module` chart explains how to
switch and how to go back. Locally, `./k9.sh up --with=gen-ai
--with=orchestrated-rag` starts this module in place of the other one.

### Language models

The documents are found only through tools, so the model of the tenant must
support tool calling. `hugging-face-custom` does not: its endpoint takes only
`input_str`. A tenant that uses it gets a single `ERROR` event, and the log
says which provider cannot call tools. An endpoint with tool calling and an
OpenAI-compatible API works through the `openai` provider. With `bypass_rag`
the orchestrator has no tools, and `hugging-face-custom` answers.

### Questions with an image

A question can carry an image (`media`), with or without text. Images work
only on a bucket with vector search (`retrieve_type` KNN): every search of the
turn carries the image, with the text when there is one. An image alone skips
the input guardrail, the intent detection and the orchestrator, and the answer
sums up the text of the documents found.

On a bucket with hybrid or text search the core does not search images. The
module checks the bucket before the turn starts: the turn ends at once with an
`ERROR` event whose `message` asks to ask the question without the image. With
`bypass_rag` a question with text is never searched, so it is answered on any
bucket.

## SSE events

Each event is a JSON object with a `chunk` and a `type`.

| Type        | When                                  | `chunk`                                                        |
|-------------|---------------------------------------|----------------------------------------------------------------|
| `STATUS`    | before `START`, once per phase        | the phase of the turn, see below                               |
| `START`     | before the first piece of the answer  | empty                                                          |
| `CHUNK`     | while the answer is written           | a piece of the answer, with the `[n]` markers of its sources when `retrieve_citations` is on |
| `REPLACE`   | after the answer, with the Verifier, when it rejected the answer and the correction passed the output guardrail | the whole corrected answer, which replaces the text of the `CHUNK` events |
| `VERIFICATION` | after the answer (and its `REPLACE`), with the Verifier, for an answer with status `ok`, or `unanswerable` with `verify_unanswerable` | the verdict on the answer the user keeps: `outcome` is `verified`, `rejected` (with the reason of the Verifier in `reason`) or `verifier_error` (the Verifier failed; `reason` is `null`) |
| `SOURCES`   | after the answer and its verdict, when it cites sources and `retrieve_citations` is on | every cited source: `ordinal`, `document_id`, `title`, `url` |
| `TITLE`     | after the answer and its verdict, first turn of a logged user's chat | the generated title             |
| `DOCUMENT`  | after the answer and its verdict, one per cited source | `ordinal` and `citations` (quotes) when `retrieve_citations` is on, `score`, `title`, `url`, `domain` |
| `GUARDRAIL` | instead of the answer, when the input guardrail blocks the question | `Guardrail violation`            |
| `CANCEL`    | instead of the rest of the answer, when the output guardrail or the scope gate blocks it; no `END` follows | `Inappropriate content`, or the redirect message of the scope gate |
| `ERROR`     | on a failure                          | an opaque message; `message` carries the reason of a refusal   |
| `END`       | at the end                            | empty                                                          |

The `STATUS` phases, in the order they can come:

| Phase         | Meaning                                                       |
|---------------|---------------------------------------------------------------|
| `planning`    | the orchestrator decides whether and what to search           |
| `discovering` | a search is delegated to the Discovery                        |
| `retrieving`  | the Discovery searches OpenSearch                             |
| `generating`  | the answer is about to start                                  |

A turn that does not search does not announce `discovering` or `retrieving`.

With the Verifier the answer streams as without it, through the output
guardrail; the Verifier judges it once complete, and an answer the guardrail
blocks is not judged. A rejected answer gets one correction, which passes the
output guardrail like the first answer and arrives as `REPLACE`, followed by
its own verdict; if the guardrail blocks the correction, the first answer
stays, with `outcome` `rejected`. A correction may search again: then a new
`SOURCES` event, with every source of the turn, comes before `REPLACE`. A
client that does not know `REPLACE` and `VERIFICATION` shows the first
answer, without its verdict. The verdict is saved with the turn, and
`/api/rag/chat/{chat_id}` returns it as `verification` in every message
(`null` for a turn saved without the Verifier).
These names differ from the ones the roadmap #2193 anticipated (`planning`,
`retrieving`, `querying_data`, `evaluating`).

## RAG configuration

The module reads the RAG configuration of the tenant (`CHAT_RAG`,
`CHAT_RAG_TOOL`, `SIMPLE_GENERATE`). The fields of its own live in the
`jsonConfig`.

Fields of this module:

| Field                   | Default | Effect |
|-------------------------|---------|--------|
| `max_iterations`        | none    | Retries of the orchestrator on an invalid answer (1 without it). The request limit of each run of the orchestrator (the answer, and the correction after a rejection of the Verifier) always applies and comes from the caps of the code: six delegations, each with its searches, its selection and the round of the orchestrator that asks for it, plus the final answer and its retries (32 with up to one retry). Over the limit the answer fails; the correction leaves the first answer, rejected |
| `enable_verifier`       | `false` | The Verifier checks every sentence of the streamed answer against the source it cites, and in a second model request, in parallel, the lists for missing items and the statements that the documents do not cover something; the orchestrator corrects a rejected answer once (`REPLACE` and `VERIFICATION` events); off with `bypass_rag`, since there are no documents to check against |
| `verify_unanswerable`   | `false` | With the Verifier on, it also judges a "not found" answer when the turn delivered documents, and sends it back when they answer the question; the two requests of the Verifier more for those turns |
| `parallel_discovery`    | `false` | The orchestrator is told to delegate independent sub-questions together, with several `discover` calls in the same response, which run in parallel; without it they run one at a time |
| `max_parallel_subtasks` | `3`     | Sub-questions searched in parallel with `parallel_discovery`, between 1 and 4 |
| `enable_intent_detection` | `false` | Detect the domains of the question among the domains of the tenant and filter the searches on them; skipped anyway for a tenant without domains, without domain documents or with `enable_real_time_evaluation` |
| `orchestrator_prompt`   | none    | Instructions of the tenant added after the default prompt of the orchestrator; not used with `bypass_rag`, where the prompt comes from `prompt_no_rag` |
| `discovery_prompt`      | none    | Instructions of the tenant added after the default prompt of every Discovery |
| `mcp_servers`           | none    | MCP servers whose tools the orchestrator can call next to `discover`: see [Tools of MCP servers](#tools-of-mcp-servers) |

Fields shared with `agentic-rag-module`, with the same meaning: `bypass_rag`
and `prompt_no_rag`, `chunk_window`, `range_values`, `metadata`,
`score_threshold`, `domain_threshold`, `enable_conversation_title`,
`enable_real_time_evaluation` (as there, the turn also skips the input
guardrail and the intent detection) and the guardrails configuration. As
there, `retrieve_citations` is a field of the LLM configuration, not of the
RAG configuration: it turns on together the `[n]` markers, the `SOURCES`
event and the quotes on the `DOCUMENT` events. With it off the answer has no
marker and the `DOCUMENT` events are the documents the orchestrator declares
it used, by source number in `used_sources`, with no `ordinal`. With it on an
answer without markers falls back to `used_sources` too.

Fields of `agentic-rag-module` this module ignores: `prompt` (use
`orchestrator_prompt` and `discovery_prompt`), `reformulate`,
`rephrase_prompt` and `analyze_query_prompt` (the orchestrator resolves
follow-up questions by itself), `answer_only_with_context` (the answer always
comes from the documents). `rag_tool_description` is used only by the routing
judge of the evaluations.

For a tenant that comes from `agentic-rag-module`: its `prompt` is the whole
prompt of the answer, while `orchestrator_prompt` and `discovery_prompt` are
added to the default prompts, which carry the rules on searching and citing.
Do not copy it: move into `orchestrator_prompt` only the instructions of the
tenant on the answer (tone, language, constraints), and into
`discovery_prompt` only those on the search.

### Tools of MCP servers

With `mcp_servers` in the `jsonConfig` the orchestrator can read live data
from external systems through the tools of their MCP servers (Streamable HTTP
transport only):

```json
"mcp_servers": [
  {
    "name": "hr",
    "url": "https://hr.example.com/mcp",
    "headers": {"Authorization": "env:MCP_TOKEN_HR"},
    "tools": ["get_leave_balance"],
    "max_calls_per_turn": 3,
    "timeout_seconds": 10
  }
]
```

| Field | Default | Effect |
|-------|---------|--------|
| `name` | required | Letters and digits, at most 20; the tools reach the model as `mcp_<name>_<tool>` |
| `url` | required | Endpoint of the server |
| `headers` | none | Headers of every request; a value `env:VAR` is read from the environment variable `VAR` of the module, so that the credentials stay out of the configuration. A variable that is not set drops its header, with a warning |
| `tools` | required | The tools of the server the orchestrator sees: the others are not offered |
| `max_calls_per_turn` | `3` | Calls to the tools of the server in a turn, between 1 and 10; each adds one request to the request limit of the orchestrator |
| `timeout_seconds` | `10` | Time for each call, up to 300: a server that runs its own agents, such as a text-to-SQL pipeline, needs more than the default. The connection, opened at the start of every turn, waits at most 5 seconds |

- Every request carries the identity of the user: `X-OpenK9-Tenant` and
  `X-OpenK9-User` (empty for an anonymous user). The configuration cannot
  override them. The server decides which data the user may read.
- Every result is a numbered source, like a document: `Source [n] —
  tool(arguments) (server)` and its text, which the answer cites with `[n]`
  and the Verifier reads. The text is saved with the chat in the source list
  and left out of the saved history, like the text of the documents. On the
  `DOCUMENT` event the source has a title and no document id. The same call
  (tool and arguments) keeps its number in the conversation, with the text of
  its last result.
- A server that cannot be reached at the start of the turn still offers its
  allowed tools, and their calls answer that the data is not available, as a
  call that fails or exceeds the time does: the answer says that the data is
  not available rather than that it was not found. An error of the tool, such
  as an argument it does not accept, reaches the model as it is.
- With `bypass_rag` the orchestrator has no tools, MCP ones included.
- The calls are traced like the other tools, in the span of the orchestrator.

The configuration is read from the `jsonConfig` until the core sends it in a
section of its own.

## Configuration

### Environment Variables
```bash
# CORS Configuration
ORIGINS=*

# Service Endpoints
# Single host, or a comma-separated list for a multi-node cluster
# (e.g. opensearch-node-1:9200,opensearch-node-2:9200)
# Each entry accepts an http:// or https:// scheme; without one, http is assumed
OPENSEARCH_HOST=opensearch_host:port
GRPC_DATASOURCE_HOST=grpc_datasource_host:port
GRPC_EMBEDDING_MODULE_HOST=grpc_embedding_module_host:port

# OpenSearch basic authentication, applied only when both are set
OPENSEARCH_USERNAME=opensearch
OPENSEARCH_PASSWORD=opensearch_password

# OpenSearch TLS, honoured only when at least one host uses https://
OPENSEARCH_VERIFY_CERTS=true
OPENSEARCH_CA_CERTS=/etc/opensearch-certs/ca.pem

# Observability
ARIZE_PHOENIX_ENABLED=true
ARIZE_PHOENIX_PROJECT_NAME=arize_phoenix_project_name
ARIZE_PHOENIX_ENDPOINT=arize_phoenix_endpoint

# Logging level of this application: INFO (default) or DEBUG
LOGGING_LEVEL=INFO

# Logging level of the third-party libraries: INFO (default) or DEBUG
DEPENDENCIES_LOGGING_LEVEL=INFO

# Security
OPENK9_ACL_HEADER=OPENK9_ACL

# Credentials of the MCP servers, named by the env: values of mcp_servers
MCP_TOKEN_HR=Bearer token_of_the_hr_server
```

### Headers
| Header | Purpose | Required |
|--------|---------|----------|
| `Authorization` | JWT Bearer token | Optional |
| `X-Forwarded-Host` | Tenant identification | Optional |
| `OPENK9_ACL` | Access control list | Optional |
| `X-Tenant-ID` | Tenant override | Optional |


## Local Development
Dependencies are managed with [uv](https://docs.astral.sh/uv/):
`pyproject.toml` declares the direct dependencies and `uv.lock` pins the whole
tree. PyTorch comes in two variants, the `cpu` and `gpu` dependency groups:
`uv sync` and `uv run` install `cpu` together with the `dev` group.

```bash
# 1. Clone and setup
git clone <repo>
cd orchestrated-rag-module
uv sync

# 2. Start development server
uv run uvicorn app.server:app --host 0.0.0.0 --port 5000 --reload

# 3. Run the unit tests
uv run pytest tests
```

For the CUDA variant, replace the default `cpu` group with `gpu` and pass
the same flags to `uv run`, otherwise it switches back to the CPU wheels:
`uv sync --no-default-groups --group gpu --group dev`.

`uv run` generates the gRPC stubs from the `.proto` files under
`app/external_services/grpc/`, and generates them again whenever a `.proto`
changes or a stub is missing.

To change a dependency, edit `pyproject.toml` and run `uv lock`; to upgrade a
single package, run `uv lock --upgrade-package <package>`. Commit `uv.lock`
together with `pyproject.toml`: the Docker build installs with `--locked` and
fails if the two are out of sync.

## Deployment with Docker

The released image is on Docker Hub as `smclab/openk9-orchestrated-rag-module`.
The Helm chart in `helm-charts/03-gen-ai/openk9-orchestrated-rag-module` uses it
by default.

### Using Makefile Commands

The module includes a comprehensive Makefile for easy Docker management:

```bash
# Verify required tools (git, docker) and environment
make check_commands

# Load and validate configurations
make load_config

# Build Docker image with configured base image and version, installing pytorch-cpu
make build_pytorch_cpu

# Build Docker image with configured base image and version, installing pytorch with CUDA
make build_pytorch_gpu

# Run the unit tests in the Docker test stage (MODE=cpu by default)
make test

# Start Docker Compose services in detached mode
make start

# Stop running Docker Compose services
make stop

# Show help
make help
```
