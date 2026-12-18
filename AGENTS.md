# Pitch Creator API — agent guide

This app stores case-study decks, searches them, and builds a pitch. The web app and Slack are clients.

## What this app is

Main packages under `src/`:

- `auth` — login and JWT
- `decks` — upload and ingest case-study decks
- `pitches` — pitch rows, matches, generated pages, and the LangGraph pitch graph
- `slack` — Slack Bolt webhook and Block Kit shortlists
- `costs` — model usage recording

## Tech stack

Runtime and infra: Python 3.14 (`uv`), Docker Compose, Postgres 17 (`pgvector`), Redis 7.

| Layer | Essentials |
| --- | --- |
| HTTP API | FastAPI, Pydantic Settings, PyJWT, pwdlib (Argon2) |
| Data | SQLModel / SQLAlchemy (async), Alembic, psycopg, pgvector |
| Jobs | Celery + Redis |
| Agents / LLM | LangGraph, LangChain, `langchain-openai`, Aegra (`aegra-cli`), FastEmbed; optional local models via `llama-cpp-python` |
| Decks | Docling (PPTX), python-pptx / pypdf / python-docx / openpyxl |
| Slack | Slack Bolt |
| Quality | Ruff, pytest |

Clients (separate apps, same product):

| Client | Essentials |
| --- | --- |
| Web | Next.js 16, React 19, TypeScript, Tailwind 4, shadcn, TanStack Query, openapi-fetch, `@langchain/react` (`useStream`) for Aegra chat |
| Slack | Bolt webhook + Block Kit (in this API) |

## How to run it

One image from `Dockerfile`. Compose starts Postgres, Redis, the API on port 8000, the Celery worker, and Aegra on port 2026 (`watchfiles` + `aegra serve` locally so `./src` edits reload).

OpenAPI docs: product API at http://localhost:8000/docs ; Aegra at http://localhost:2026/docs .

```bash
docker compose up --build
```

Tests, format, and lint run through Compose, not on the host:

```bash
docker compose --profile test run --rm test
docker compose exec api uv run ruff check src tests
```

See `pyproject.toml`, `docker-compose.yml`, and `.env.example`.

## Two databases

| Env var | Database | Who uses it |
| --- | --- | --- |
| `PITCH_DATABASE_URL` | `pitch` | FastAPI, Celery, Alembic, graph writes to matches/pages |
| `DATABASE_URL` | `aegra` | Aegra only (threads, runs, checkpoints) |

Confirm both URLs before the next product `alembic upgrade head` and before the first `aegra serve`.

- If `migrations/env.py` still reads `DATABASE_URL` after that name points at the Aegra database, the product command writes this app's tables into the Aegra database.
- If `DATABASE_URL` still points at the pitch database when Aegra starts, Aegra creates its thread, run, and checkpoint tables in the pitch database.

`alembic upgrade head` from `apps/api` loads `alembic.ini` (`script_location` is `migrations`) and applies only this app's revisions. It does not load Aegra's migration scripts. Those run when `aegra serve` starts. The `aegra` Compose service must not run product Alembic.

Redis: Celery uses `CELERY_BROKER_URL` on database 0. Aegra uses `REDIS_URL` on database 1.

## Conventions

- Reuse the function that already does the job. Auth uses `get_user_from_token` and `create_access_token`.
- Alembic migrates only the pitch database through `PITCH_DATABASE_URL`.
- Aegra migrates its own database through `DATABASE_URL`.
- Ruff is the formatter and linter.
- Chat streams come from Aegra (Agent Protocol).

## Deck ingestion

The API only enqueues the job. The worker in `src/decks/tasks.py` calls `run_import`. Phases in `src/decks/ingest_log.py`: read, outline, titles, fields, persist, embed, hide, then done or failed.

```mermaid
flowchart LR
  upload[Upload] --> queue[CeleryQueue]
  queue --> readDeck[ReadDeck]
  readDeck --> structure[StructureStudies]
  structure --> saveRows[SaveRows]
  saveRows --> embed[EmbedChunks]
  embed --> hideOld[HideOldVersion]
```

## How Aegra fits

Aegra is a second process in this same app, not a second repo.`aegra-cli` is installed as a dependency just like other dependencies. Config is `aegra.json`. Auth is `src/aegra_auth.py` (same product JWT). The pitch graph export is `src/pitches/graph.py:graph` (no product checkpointer).

- The pitch id is the Aegra thread id.
- Chat tokens, tool calls, and the selection pause come from Aegra.
- Matches, the pitch page, login, and Slack stay on the product API.
- Product API calls Aegra at `AEGRA_URL` (Compose: `http://aegra:2026`).

```mermaid
flowchart LR
  browser[Browser] --> aegra[Aegra]
  browser --> api[ProductAPI]
  slack[SlackBot] --> aegra
  aegra --> pitchGraph[PitchGraph]
  pitchGraph --> productDb[(ProductPostgres)]
  aegra --> aegraDb[(AegraPostgres)]
  aegra --> redis[(Redis)]
```

New chat: `POST /v1/pitches` saves the pitch and creates an empty Aegra thread, then the web app opens `useStream` with that thread id and calls `stream.submit`. Generate: `PUT /selection` marks matches, then `useStream` resumes the interrupt. Slack mints a JWT for the resolved user and runs Aegra with the Python SDK.

Update this file when the Aegra service, env names, or chat path change.
