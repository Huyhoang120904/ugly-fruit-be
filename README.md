# UglyFruit Supply — Backend API (`ugly-fruit-be`)

MVP-scope, async-first FastAPI + PostgreSQL backend base source for **UglyFruit Supply** organized in a strict **Layered Architecture** (`models` -> `repositories` -> `services` -> `routers/api/v1`), using SQLAlchemy 2.0 async (`asyncpg`), Alembic async migrations, RFC 7807 Problem Details errors, and `structlog`.

## Tech Stack

- **Runtime:** Python 3.12, `uv`, FastAPI, Uvicorn, `orjson`
- **Data:** SQLAlchemy 2.0 Async, `asyncpg`, PostgreSQL 17, Alembic (async)
- **Validation & Settings:** Pydantic v2, `pydantic-settings`
- **Auth & Security:** Argon2 (`pwdlib`), JWT access/refresh (`pyjwt`), 7 RBAC roles
- **Observability:** `structlog` (JSON in prod, console in dev), `X-Request-ID` middleware, RFC 7807 Problem Details
- **Quality:** `ruff`, `mypy --strict`, `pytest`, `pytest-asyncio`, `httpx`, `aiosqlite`

## Directory Structure

```text
src/
  core/          # config, async database & Base naming convention, enums, exceptions, logging, middleware, security
  utils/         # canonical SHA-256 hashing (orjson), ULID/lot_code helpers, PaginatedResponse[T]
  dependencies/  # DbSession, get_current_user, require_roles(*roles)
  models/        # SQLAlchemy 2.0 ORM models (User, RevokedToken, Lot, GradingCardRevision)
  schemas/       # Pydantic v2 DTOs (health, auth, lot)
  repositories/  # Pure async SQLAlchemy repositories (ZERO FastAPI imports)
  services/      # Business logic services delegating persistence strictly to repositories
  routers/       # Thin HTTP glue (health.py + api/v1/{auth.py, lots.py})
  main.py        # create_app() factory, lifespan, middleware, exception handlers, routers
alembic/         # async env.py + 0001_initial_mvp_base.py + 0002_auth_revoked_tokens.py
scripts/         # idempotent seed_pilot.py (4 demo users + 3 Vietnamese mango pilot lots)
tests/           # async pytest suite (SQLite local + PostgreSQL 17 CI)
```

Layer dependency boundaries:
- `models/` imports only `core/`
- `repositories/` imports only `models/` & `core/` (no FastAPI, no services)
- `services/` imports `repositories/`, `schemas/`, `models/`, `core/`, `utils/` (no FastAPI)
- `routers/` imports `services/`, `schemas/`, `dependencies/`, `core/`, `utils/` (thin HTTP glue only)

## Quick Start (Windows PowerShell)

```powershell
# 1. Copy env file
Copy-Item .env.example .env

# 2. Install dependencies
uv sync

# 3. Start PostgreSQL + apply migrations (optional if using Docker)
docker compose up -d postgres
uv run alembic upgrade head

# 4. Run dev server
uv run uvicorn src.main:app --reload --host 0.0.0.0 --port 8000
```

OpenAPI docs are available at `http://localhost:8000/docs`.

## Verification Commands

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest -v
```

Using Docker Compose for the full stack (`postgres` + `api`):

```powershell
docker compose up --build -d
```

## Key API Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health/live` | Liveness probe |
| `GET` | `/health/ready` | Readiness probe (`SELECT 1` + DB latency) |
| `POST` | `/api/v1/auth/register` | Register a user account (Argon2 password hash) |
| `POST` | `/api/v1/auth/login` | Authenticate and receive JWT token pair + `user` |
| `POST` | `/api/v1/auth/refresh` | Rotate refresh JWT into a new token pair + `user` |
| `POST` | `/api/v1/auth/logout` | Revoke active access & refresh JWTs |
| `GET` | `/api/v1/auth/me` | Return current authenticated user |
| `GET` | `/api/v1/lots` | Public paginated lots list (`status`, `cultivar`, `search`, `page`, `page_size`) |
| `POST` | `/api/v1/lots` | Idempotent lot creation via `draft_id` (RBAC: `grower`, `qa_reviewer`, `dispatcher`, `admin`) |
| `GET` | `/api/v1/lots/{lot_id}` | Public lot detail with full append-only grading card revision history |
| `POST` | `/api/v1/lots/{lot_id}/grading-cards` | Create next revision draft & compute `low_sample_power` (RBAC: `qa_reviewer`, `admin`) |
| `POST` | `/api/v1/lots/{lot_id}/grading-cards/{revision}/sign` | Sign revision with canonical SHA-256 hash (RBAC: `qa_reviewer`, `admin`) |
| `GET` | `/api/v1/demands/{demand_id}/matches` | Whole lots that can be offered for a demand, max 100 (growers see their own) |
| `GET` | `/api/v1/offers` | Paginated offers in the caller's scope (`group=open\|confirmed\|closed`, `demand_id`) |
| `POST` | `/api/v1/offers` | Offer a lot (`grower`) or invite it (`factory_buyer`), whole lot only |
| `POST` | `/api/v1/offers/{offer_id}/accept` | Grower accepts an invite |
| `POST` | `/api/v1/offers/{offer_id}/confirm` | `factory_buyer` locks the lot; needs a passing card signed for that factory |
| `POST` | `/api/v1/offers/{offer_id}/decline` | Turn down an invite (`grower`) or an offer (`factory_buyer`) |
| `POST` | `/api/v1/offers/{offer_id}/withdraw` | Take back an invite (`factory_buyer`) or an offer (`grower`) |

## CI/CD & Automation

- **CI (`.github/workflows/ci.yml`)**: runs `ruff check`, `ruff format --check`, `mypy src scripts`, Alembic upgrade/downgrade/upgrade + `scripts.seed_pilot` idempotency + `pytest -v` against a real `postgres:17-alpine` service container, `uvx pip-audit` dependency security scan, and Docker Buildx smoke build.
- **CD (`.github/workflows/cd.yml`)**: builds & pushes Docker images to `ghcr.io/<owner>/<repo>` on pushes to `main`, `v*` tags, or manual `workflow_dispatch` (`staging`/`production`), with a gated SSH/Docker Compose VPS deploy job (`vars.DEPLOY_ENABLED == 'true'`).
- **Dependabot (`.github/dependabot.yml`)**: weekly update PRs for `uv`, `docker`, and `github-actions`.

## Pilot Seed Data & Demo Accounts

```powershell
# Idempotent seed of 4 demo portal accounts + 3 Vietnamese mango pilot lots
uv run python -m scripts.seed_pilot
```

Demo accounts (password `UglyFruit@2027`):
- `grower@uglyfruit.vn` (`grower`) — HTX Xoài Sạch Xuân Lộc
- `factory@uglyfruit.vn` (`buyer`) — Nhà Máy Chế Biến Puree Sài Gòn
- `qa@uglyfruit.vn` (`qa_reviewer`) — Nguyễn Minh QA
- `admin@uglyfruit.vn` (`admin`) — Điều Hành UglyFruit

## Security & Production Note

- Mutating `/api/v1/lots` routes enforce `require_roles(...)` backed by persistent `revoked_tokens` JWT rotation/logout invalidation. `GET /api/v1/lots` and `GET /api/v1/lots/{lot_id}` remain publicly readable for landing-page preview and SSR reads.
- Always override `JWT_SECRET_KEY`, demo accounts, and database credentials via environment variables in staging/production.
