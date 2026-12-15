![sorpedia](images/sorpedia-full.png)

![UiA IS-219 Finalist](https://img.shields.io/badge/%E2%AD%90_UiA_IS--219-Finalist-gold?style=for-the-badge)

> **Finalist, IS-219 Digitalization and Service Design (UiA, November 2026). Jury: E-Waves Network.**
>
> *"A well-crafted demo based on customer research. The solution helps different users find the right product information and stood out as an upgrade over the current website. The jury noted that security was considered."*
# Sørpedia

The helpful person in the hardware store aisle, now online. Sørpedia is a demo web store for Sør-Tre, a Norwegian hardware store, where every product page explains itself and the mascot Søren answers questions about products and projects.

Søren explains, and the database supplies the facts: price, stock, product name and ID always come from the database.

## Try it

```
ollama pull qwen2.5:7b-instruct   # optional, without it Søren answers with rules
docker compose up -d --build
```

Open http://localhost:8080. The first start builds the database from [data/raw](data/raw), so give it a minute.

Every test user has the password `admin`, and their email lands in the demo inbox at `/innboks`. Log in as `admin@sorpedia.test` (admin), `ansatt@sorpedia.test` (staff), `support@sorpedia.test` (customer service), `kunde@sorpedia.test` (verified buyer who can edit and review) or `ny@sorpedia.test` (new customer, nothing confirmed yet).

The store is in Norwegian with an English toggle, and it runs locally only.

## What is inside

**The store.** Catalogue, search, compare, cart and a simulated checkout. Every specification shows where it came from: Sør-Tre, a rule, a verified buyer or staff. Unknown is a valid answer.

**The open version.** Verified buyers fill in missing specifications, and staff merge, reject or roll back each change.

**Søren.** A product chat on a local model in Ollama. The server checks every fact before it is shown.

**Byggelab.** Builders that check whether a set of products works together.

**Control Tower.** The staff view at `/ansatt/tarn`, with product control, support cases, insight and a transport map.

**Demo Hub.** A live overview of the demo at `/presentasjon`.

## How Søren stays accurate

The language model reads the question and explains the answer, and the server decides what is true. The model never sees a price or stock number, only references like `[[pris:ID]]` that the server fills in. Each sentence is checked against the facts before it reaches the customer, and if Ollama is down, Søren answers from the catalogue and says so.

The layer by layer breakdown, and the known gaps, are in [docs/process/guardrails-and-hooks.md](docs/process/guardrails-and-hooks.md).

## AI-assisted development

Sørpedia is built with Claude Code. A scope guard runs alongside it as Claude Code hooks and checks each action against what the task asked for. Documents, deletions and new dependencies get explicit approval, a task is marked complete only after a passing check, and commits and pushes are made by a person. The source is in [.claude/guard/](.claude/guard/), and how it works is in [docs/process/guardrails-and-hooks.md](docs/process/guardrails-and-hooks.md).

## For developers

<details>
<summary>Maintenance commands</summary>

```
docker compose exec app php scripts/import.php           # rebuild the database
docker compose exec app php scripts/transport-demo.php   # refresh only the demo shipments on the Control Tower map
docker compose exec app php scripts/conditions.php       # weather and route conditions (runs every 15 minutes in the container)
docker compose exec app php scripts/backup.php           # database backup to data/backups (also at start and every 24 hours)
docker compose down -v                                   # delete the database
```

Restore a backup (replaces the current database contents): `gunzip -c data/backups/sorpedia-YYYYMMDD-HHMMSS.sql.gz | docker compose exec -T db mariadb -usorpedia -psorpedia sorpedia`. Backups hold customer data and stay out of git.

</details>

<details>
<summary>Settings</summary>

Put overrides in a `.env` file next to [docker-compose.yml](docker-compose.yml):

```
PORT=8090
OLLAMA_MODEL=qwen2.5:7b-instruct
SOREN_NUM_CTX=6144
```

`SOREN_NUM_CTX` defaults to 8192; lower it if the GPU runs out of memory. Timeouts and the database connection are set in [docker-compose.yml](docker-compose.yml) and [src/bootstrap.php](src/bootstrap.php).

</details>

<details>
<summary>Run without Docker</summary>

Needs PHP 8.4 with `pdo_mysql`, and MariaDB with database and user `sorpedia` (password `sorpedia`).

```
php scripts/import.php
PHP_CLI_SERVER_WORKERS=4 php -S localhost:8080 -t public public/index.php
```

Several workers are needed because the chat and live updates keep a connection open.

</details>

<details>
<summary>Tests and checks</summary>

```
php tests/run.php                                   # unit tests, needs the database
php evals/run.php                                   # golden dataset and Søren's fixed safety replies
php evals/retrieval.php                             # product retrieval for the chat, measured against hand-set answers
php evals/soren.php                                 # chat cases against Ollama
sh scripts/tools.sh                                 # installs PHPStan into tools/
php -d memory_limit=1G tools/phpstan.phar analyse   # static analysis, level 3
```

</details>

<details>
<summary>Public API and WooCommerce</summary>

A read-only REST API at `/api/v1`, with interactive docs at `/api/docs` and OpenAPI 3.1 at `/api/v1/openapi.json`. The only write is a question to the product assistant. Product IDs are the web shop's own IDs.

```
curl -i http://localhost:8080/api/v1/products/291445/specifications
curl -X POST http://localhost:8080/api/v1/products/291445/questions -H 'Content-Type: application/json' -d '{"question":"Hvilke batterier passer?"}'
```

A WooCommerce shop can keep its own checkout, orders and stock and add the knowledge layer: signed product webhooks to `/api/integrations/woocommerce/webhook` keep the catalogue in step (`WC_WEBHOOK_SECRET`), and the plugin in [integrations/woocommerce/sorpedia-connector](integrations/woocommerce/sorpedia-connector) shows specifications with source, related products and the assistant on the shop's product pages. Setup is in [docs/integration/woocommerce.md](docs/integration/woocommerce.md).

</details>

## Read more

[Architecture](docs/architecture/architecture.md), [diagrams](docs/architecture/diagrams.md), [security](docs/architecture/security.md), [guardrails and hooks](docs/process/guardrails-and-hooks.md), [features and acceptance criteria](specs/README.md), the [API contract](docs/api/openapi.json) and the [WooCommerce spec](specs/025-woocommerce-connector/spec.md).
