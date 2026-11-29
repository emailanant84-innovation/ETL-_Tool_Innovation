# ETL Tool Innovation

A self-hosted workbench for designing, validating, and operating ETL pipelines. The first working increment covers requirements and validation tracking.

## Current workflow

1. Create a Feature. The application creates a linked Validation Epic with Engagement, Script Plan, Script Review, Script Execution, Script Findings, and Final Review.
2. Add one or more User Stories. Each story can contain technical requirement, design, and other subtasks. Track each work item through statuses from To Do to Done.
3. Record the plan status and brief completion notes in Script Plan.
4. Add Python or PySpark test scripts in Script Execution. Each script must link to one or more technical requirements from the same feature. The requirement view shows its associated scripts.
5. Record outcomes for scripts executed separately and review them in Run History. Create and track discrepancies under Script Findings.

The development UI is intended for a single local operator using test data. Status updates are manual. Shared environments will require authentication, role-based approval, and an audited, isolated execution service.

## Run locally

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/), and Node.js 22.12+.

```sh
uv sync --locked
uv run --locked alembic upgrade head
npm --prefix web ci
npm --prefix web run build
uv run --locked uvicorn etl_workbench.main:app --port 8765
```

Open [the workbench](http://127.0.0.1:8765/) or [the OpenAPI documentation](http://127.0.0.1:8765/docs). For frontend development with hot reload, keep the API running and use `npm --prefix web run dev`.

SQLite is the local default. To use PostgreSQL, set `DATABASE_URL` to a `postgresql+psycopg://` connection string before running migrations and starting the API. Supply the connection string through the environment.

## Verify

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
npm --prefix web run build
```

## Architecture

- `etl_workbench/` contains the FastAPI API, SQLAlchemy models, and request validation.
- `migrations/` contains the Alembic schema history.
- `web/` contains the React/TypeScript workspace.
- `tests/` exercises the API against a freshly migrated database.

The next end-to-end milestone is to link requirements to immutable Git commit and line references, introduce versioned release records, and validate an approved PySpark job against a file-based data source. Later milestones add governed previews, mappings, reference data, orchestration, and lakehouse integration.
