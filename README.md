![sorpedia](images/sorpedia-full.png)
# Sørpedia

Demo web store for Sør-Tre, a Norwegian hardware store.

## Goal

Give customers the same guidance online as in the store. Every product has a verified version from Sør-Tre and an open version that verified buyers can edit. The mascot Søren answers questions with a local language model. Price, stock, product name and ID always come from the database.

The store is in Norwegian, with an English toggle. It runs locally only (ADR-002 in [docs/architecture/architecture.md](docs/architecture/architecture.md)).

## What is in it

| Part | What it does | Where |
|---|---|---|
| Store | Catalogue, search, product pages with the source of every specification, compare, cart and a simulated checkout | [public/index.php](public/index.php), [src/Catalog.php](src/Catalog.php), [src/Search.php](src/Search.php) |
| Open version | Verified buyers fill in missing specifications; staff merge, reject or roll back each change set | [src/Catalog.php](src/Catalog.php), [src/Gulv.php](src/Gulv.php) |
| Søren | Product chat on a local model in Ollama, with the facts, prices and stock checked by the server | [src/Chat.php](src/Chat.php), [src/ShopAnswer.php](src/ShopAnswer.php) |
| Byggelab | Builders that check whether a set of products works together, with unknown shown as unknown | [src/Byggelab.php](src/Byggelab.php), [specs/023-byggelab/spec.md](specs/023-byggelab/spec.md) |
| Control Tower | Staff view at `/ansatt/tarn`: product control, support cases, insight and a transport map | [src/Tower.php](src/Tower.php), [specs/032-control-tower-redo/spec.md](specs/032-control-tower-redo/spec.md) |
| Demo Hub | Overview of the running demo at `/presentasjon`, counted from the database on each request | [templates/presentation.php](templates/presentation.php), [src/Presentation.php](src/Presentation.php) |
| Public API | Read-only REST API with OpenAPI 3.1 | [src/PublicApi.php](src/PublicApi.php), [docs/api/openapi.json](docs/api/openapi.json) |

## Run with Docker Compose

```
ollama pull qwen2.5:7b-instruct # optional, without it Søren answers with rules
docker compose up -d --build
```

Open http://localhost:8080. The first start builds the database from `data/raw`.

```
docker compose exec app php scripts/import.php   # rebuild the database
docker compose exec app php scripts/transport-demo.php   # refresh only the demo shipments on the Control Tower map
docker compose exec app php scripts/conditions.php       # weather and route conditions (runs every 15 minutes in the container)
docker compose exec app php scripts/backup.php           # database backup to data/backups (also at start and every 24 hours)
docker compose down -v                           # delete the database
```

Restore a backup (replaces the current database contents): `gunzip -c data/backups/sorpedia-YYYYMMDD-HHMMSS.sql.gz | docker compose exec -T db mariadb -usorpedia -psorpedia sorpedia`. Backups hold customer data and stay out of git.

## Test users

All have the password `admin`. Email goes to the demo inbox at `/innboks`.

| Email | Role |
|---|---|
| `admin@sorpedia.test` | Admin, Control Tower at `/ansatt/tarn` with turnover and users |
| `ansatt@sorpedia.test` | Staff, approves edits in the Control Tower at `/ansatt/tarn` |
| `support@sorpedia.test` | Customer service, answers tickets in the Control Tower at `/ansatt/tarn` |
| `kunde@sorpedia.test` | Verified buyer, can edit and review |
| `ny@sorpedia.test` | New customer, no confirmed email or purchases |

## Settings

Put overrides in a `.env` file next to [docker-compose.yml](docker-compose.yml), for example:

```
PORT=8090
OLLAMA_MODEL=qwen2.5:7b-instruct
SOREN_NUM_CTX=6144
```

`SOREN_NUM_CTX` defaults to 8192; lower it if the GPU runs out of memory. Timeouts and the database connection are set in [docker-compose.yml](docker-compose.yml) and [src/bootstrap.php](src/bootstrap.php).

## Run without Docker

Needs PHP 8.4 with `pdo_mysql`, and MariaDB with database and user `sorpedia` (password `sorpedia`).

```
php scripts/import.php
PHP_CLI_SERVER_WORKERS=4 php -S localhost:8080 -t public public/index.php
```

Several workers are needed because the chat and live updates keep a connection open.

## Checks

```
php tests/run.php                                   # unit tests, needs the database
php evals/run.php                                   # golden dataset and Søren's fixed safety replies
php evals/retrieval.php                             # product retrieval for the chat, measured against hand-set answers
php evals/soren.php                                 # chat cases against Ollama
sh scripts/tools.sh                                 # installs PHPStan into tools/
php -d memory_limit=1G tools/phpstan.phar analyse   # static analysis, level 3
```

## How Søren is secured

The language model is treated as an untrusted component. It reads and explains; the server decides what is true. Everything below is enforced in code, not only asked for in the prompt. The full list, with the known gaps, is in [docs/process/guardrails-and-hooks.md](docs/process/guardrails-and-hooks.md).

| Layer | What happens | Where |
|---|---|---|
| Before the model | Every new message is checked for self harm, violence, profanity and attempts to override Søren. A match gets a fixed reply and the model is never called | [src/Chat.php](src/Chat.php), [src/Violence.php](src/Violence.php), [src/Moderation.php](src/Moderation.php) |
| Request isolation | The browser sends only the new message and the page address. History comes from the database, scoped to the session owner, so a forged earlier answer never reaches the model | [src/ChatHistory.php](src/ChatHistory.php), [src/PageContext.php](src/PageContext.php), [specs/037-request-isolation/spec.md](specs/037-request-isolation/spec.md) |
| Constrained understanding | The model only fills a JSON schema (intent, product type, requirements, budget). Each field is checked against the customer's own words and the catalogue; what fails is dropped, never guessed | [src/Understand.php](src/Understand.php), [specs/041-constrained-understanding/spec.md](specs/041-constrained-understanding/spec.md) |
| Facts from the database | Factual questions (price, stock, specifications, fit) are answered by the server without the model | [src/FactAnswer.php](src/FactAnswer.php), [specs/039-fact-answers/spec.md](specs/039-fact-answers/spec.md) |
| No numbers in the prompt | The model sees references such as `[[pris:ID]]` and `[[lager:ID]]`, never a price or stock count. The server fills them in while streaming and removes references to products that were not in the facts | [src/ProductRef.php](src/ProductRef.php) |
| Buyer text as data | Text written by buyers is quoted as data and hidden from the prompt when it reads like an instruction | [src/Guard.php](src/Guard.php) |
| Answer checking | Each sentence is checked against the facts before the customer sees it. Wrong prices, totals and claims that something fits when Sør-Tre documents that it does not are replaced; an invalid answer is reset to the server's own answer | [src/AnswerGuard.php](src/AnswerGuard.php), [specs/035-answer-guard/spec.md](specs/035-answer-guard/spec.md), [specs/040-model-answer-grounding/spec.md](specs/040-model-answer-grounding/spec.md) |
| Fallback | If Ollama is down or too slow, Søren answers from the catalogue and says so. A customer can always ask for a human | [src/Chat.php](src/Chat.php) |
| Traces | One JSON line per question: what the server decided, the exact request to Ollama, what the guard changed and the final answer, kept seven days on the machine | [src/Trace.php](src/Trace.php) |

The same rules hold for product questions through the public API ([specs/038-api-grounding/spec.md](specs/038-api-grounding/spec.md)).

## How the coding agent is kept in check

The code is written with Claude Code. The agent is not trusted to report on its own work: a deterministic scope guard runs as Claude Code hooks, outside the model, and checks what the agent does against what it was asked to do. The source is in [.claude/guard/](.claude/guard/): [guard.py](.claude/guard/guard.py), [policy.json](.claude/guard/policy.json), the hook registration in [settings-fragment.json](.claude/guard/settings-fragment.json) and the tests in [tests/test_guard.py](.claude/guard/tests/test_guard.py). [install.sh](.claude/guard/install.sh) runs the tests, installs the guard root-owned under `/etc/claude-code/guard` with a SHA-256 manifest, and merges the hooks into the managed settings, so the agent cannot edit or switch off the guard it runs under.

| Mechanism | How the guard does it | Limit |
|---|---|---|
| A contract per prompt | Every user prompt starts a new task contract with its own ID, no approved paths and a new git baseline | A prompt with `guard-continue` keeps the current contract |
| No stale approval | Approvals live in the contract of the prompt that gave them and are replaced by the next prompt. A tool call from a prompt the contract does not know is stopped before it runs | |
| Scope | Code is written without asking. A document (`.md`, `.txt`, `.docx`, `.pdf` and similar) outside the approved paths, a file that is removed or emptied, and an edit that deletes 30 or more lines ask the user before they run. The write targets of a Bash command are parsed and checked the same way, and after every batch of tool calls the git status is compared with the baseline | Code files have no path limit. Lines deleted with `sed` inside a command are not counted. A write the parser cannot read asks the user. Nothing is reverted automatically |
| Verification evidence | Only commands on a fixed list count as verification (`php tests/run.php`, PHPStan, `php -l`, the checkers), recorded as passed or failed from the real run. After two failed runs no more are allowed | The list proves which command ran, not that it covers the change |
| Change reconciliation | The final report's Changed line is compared with git both ways: a file named but not changed, or changed but not named, is rejected | |
| Negative provenance | Calls the guard denied and calls the user declined are recorded as blocked, failed commands as failed, all in `provenance.jsonl` per session | |
| Completion gate | The final reply needs four lines: Changed, Verification, Scope, Status. COMPLETE is rejected without a passing verification after the last change, or when changes or blocked writes go unnamed | The reply is sent back once; after that it goes through, marked NOT verified in the record |
| No unrequested expansion | New dependencies, schema changes, new API routes, Docker and CI files, subagents, commits and pushes each need explicit approval | The guard recognises these categories, not a new feature inside a file that is already approved |

The same design follows zero trust principles:

| Principle | Applied to the agent |
|---|---|
| Never trust, always verify | A claim that the work is done is checked against git and the verification record |
| Least privilege | A task starts with no approved paths for documents, and removing files or deleting many lines asks the user. Commit and push are denied. Code files can be written without approval, tools are the same for every task, and reading is always allowed |
| Continuous verification | Before every tool call the guard checks its own files against the manifest and the call against the contract; after every batch it checks git |
| Explicit authorization | Every prompt gets a new contract; more access only through `guard-scope` or `guard-allow` in a user prompt |
| Auditability | Each stop writes the request, actions, blocked actions, reply, status and the guard's verdict to `provenance.jsonl`, outside the repository |
| Fail closed | A guard error before a tool call blocks the call. Missing evidence rejects COMPLETE; at the end the reply is sent back once, then marked not verified |

The project's own hooks in [.claude/hooks/](.claude/hooks/) add quality gates: [after_edit.py](.claude/hooks/after_edit.py) runs `php -l` and the checkers on every edited file, [finish_gate.py](.claude/hooks/finish_gate.py) runs the tests, evals and PHPStan before a reply ends, and [delete_guard.py](.claude/hooks/delete_guard.py) makes each deletion its own request. [check_code.py](.claude/hooks/check_code.py) fails the build when a guardrail call disappears from the code, and [check_docs.py](.claude/hooks/check_docs.py) checks the docs against the code and data.

## Context and prompt engineering

| Technique | How it is used | Where |
|---|---|---|
| Context engineering for the agent | `CLAUDE.md` holds the non-negotiable rules and the sources of truth; the business context, taxonomy, risks and principles are separate files the agent reads before a change | [CLAUDE.md](CLAUDE.md), [docs/context/](docs/context/), [docs/governance/constitution.md](docs/governance/constitution.md) |
| Spec-driven work | Each feature has a spec with acceptance criteria and a verification.md file that records what was tested, what was rejected and known weaknesses | [specs/README.md](specs/README.md), [docs/process/workflow.md](docs/process/workflow.md) |
| Design context | Users, tone, anti-references and design principles in one file the design work starts from | [docs/PRODUCT.md](docs/PRODUCT.md) |
| Prompt structure for Søren | Persona, page context, facts and rules in fixed blocks (`<side>`, `<fakta>`), the question last. Tags are stripped from the data so nothing in the facts can close a block | [src/Chat.php](src/Chat.php) |
| Minimal context | The model gets only the facts for the products in question, the last messages from the server and references instead of numbers. Account details never reach the prompt | [src/ProductRef.php](src/ProductRef.php), [src/PageContext.php](src/PageContext.php) |
| Structured output | Reading a question is a JSON schema the model fills, validated field by field | [src/Understand.php](src/Understand.php) |
| Routing | Greetings and help get a fixed answer, product questions a server answer, and only advice and small talk reach the model | [specs/044-conversation-routing/spec.md](specs/044-conversation-routing/spec.md) |
| Evaluation | A golden dataset, the fixed safety replies, a retrieval benchmark with held-out questions and model cases written out for review | [evals/run.php](evals/run.php), [evals/retrieval.php](evals/retrieval.php), [evals/soren.php](evals/soren.php) |

## Public API

REST API for reuse by another shop system, read-only except questions to the product assistant: `/api/v1` (entry point with links), interactive documentation at `/api/docs`, OpenAPI 3.1 at `/api/v1/openapi.json`. Product IDs are the web shop's own IDs.

```
curl -i http://localhost:8080/api/v1/products/291445/specifications
curl -X POST http://localhost:8080/api/v1/products/291445/questions -H 'Content-Type: application/json' -d '{"question":"Hvilke batterier passer?"}'
```

## WooCommerce

A WooCommerce shop keeps checkout, orders and stock and adds the knowledge layer: signed product webhooks to `/api/integrations/woocommerce/webhook` keep the catalogue in step (`WC_WEBHOOK_SECRET`), and the plugin in [integrations/woocommerce/sorpedia-connector](integrations/woocommerce/sorpedia-connector) shows specifications with source, related products and the assistant on the shop's product pages. Setup: [docs/integration/woocommerce.md](docs/integration/woocommerce.md).

## Docs

| Topic | File |
|---|---|
| Architecture | [docs/architecture/architecture.md](docs/architecture/architecture.md) |
| Diagrams | [docs/architecture/diagrams.md](docs/architecture/diagrams.md) |
| Security | [docs/architecture/security.md](docs/architecture/security.md) |
| Guardrails and hooks | [docs/process/guardrails-and-hooks.md](docs/process/guardrails-and-hooks.md) |
| Features and acceptance criteria | [specs/README.md](specs/README.md) |
| API contract | [docs/api/openapi.json](docs/api/openapi.json), [specs/024-public-api/spec.md](specs/024-public-api/spec.md) |
| WooCommerce | [docs/integration/woocommerce.md](docs/integration/woocommerce.md), [specs/025-woocommerce-connector/spec.md](specs/025-woocommerce-connector/spec.md) |
