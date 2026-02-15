# Word Frequency API

Minimal Django + Django REST Framework project bootstrapped with `uv`.

## Prerequisites

- Python 3.12+ (this repo was created with Python 3.12)
- `uv` installed: https://docs.astral.sh/uv/

Quick check:

```bash
python --version
uv --version
```

## First-time setup (fresh clone)

```bash
# 1) Clone and enter the repo
git clone <YOUR_REPO_URL>
cd <REPO_DIR>

# 2) Create/sync the in-repo virtualenv and install dependencies
uv sync

# 3) Apply initial Django migrations (local SQLite)
uv run python manage.py migrate
```

Notes:

- `uv sync` uses `pyproject.toml` and creates/updates the in-repo `.venv/`.
- You do not need to run `source .venv/bin/activate` if you always use `uv run ...`.
- Migrations are still required (even though `/admin/` is disabled) because Django’s built-in apps like `auth`, `sessions`, and `contenttypes` are enabled and need their tables created in the local SQLite DB.

If you want a clean slate locally:

```bash
rm -f db.sqlite3
uv run python manage.py migrate
```

## Run locally

Start the dev server:

```bash
uv run python manage.py runserver
```

By default it listens on `http://127.0.0.1:8000/`.

If you want to listen on all interfaces (useful for Docker/VMs):

```bash
uv run python manage.py runserver 0.0.0.0:8000
```

## Verify it works

Health endpoint:

- `GET http://127.0.0.1:8000/api/v1/health/`

Example:

```bash
curl -s http://127.0.0.1:8000/api/v1/health/
```

Expected:

```json
{"status":"ok"}
```

## Endpoints

This project exposes an OpenAPI schema:

- `GET /openapi/`

    - Returns the OpenAPI 3 schema (JSON) for all available endpoints.

### Versioned API (canonical)

- `GET /api/v1/health/`

    - Returns `{"status":"ok"}`.

- `GET /api/v1/word-frequency/`

    - Query params:
        - `article` (string, required)
        - `depth` (int, required, `0..5`)
        - `max_articles` (int, optional, `1..500`, default `200`)
    - Returns a JSON object keyed by word, where each value is `{count, percentage}`.

- `POST /api/v1/keywords/`

    - JSON body:
        - `article` (string, required)
        - `depth` (int, required, `0..5`)
        - `ignore_list` (list[string], required)
        - `percentile` (int, required, `0..100`)
        - `max_articles` (int, optional, `1..500`, default `200`)
    - Returns a JSON object keyed by keyword, where each value is `{count, percentage}`.

## Manual testing (curl)

Start the server:

```bash
uv run python manage.py runserver
```

All examples assume the default dev URL: `http://127.0.0.1:8000`.

### `GET /api/v1/health/`

```bash
curl -s http://127.0.0.1:8000/api/v1/health/
```

```bash
curl -i http://127.0.0.1:8000/api/v1/health/
```

### `GET /api/v1/word-frequency/`

Example (required params):

```bash
curl -s "http://127.0.0.1:8000/api/v1/word-frequency/?article=Python%20(programming%20language)&depth=0" | head
```

Example (with `max_articles`):

```bash
curl -s "http://127.0.0.1:8000/api/v1/word-frequency/?article=Python%20(programming%20language)&depth=2&max_articles=25" | head
```

Useful error examples:

```bash
curl -i "http://127.0.0.1:8000/api/v1/word-frequency/?article=&depth=0"
```

```bash
curl -i "http://127.0.0.1:8000/api/v1/word-frequency/?article=Python&depth=999"
```

### `POST /api/v1/keywords/`

Example (basic):

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/keywords/ \
    -H 'Content-Type: application/json' \
    -d '{"article":"Simple English Wikipedia","depth":1,"ignore_list":["the","and"],"percentile":95,"max_articles":10}' | head
```

Useful error examples:

```bash
curl -i -X POST http://127.0.0.1:8000/api/v1/keywords/ \
    -H 'Content-Type: application/json' \
    -d '{"article":"Python"}'
```

```bash
curl -i -X POST http://127.0.0.1:8000/api/v1/keywords/ \
    -H 'Content-Type: application/json' \
    -d '{"article":"Python","depth":0,"ignore_list":[],"percentile":50,"max_articles":501}'
```

### `GET /openapi/`

Download the schema:

```bash
curl -s http://127.0.0.1:8000/openapi/ > openapi.json
```

Or quickly inspect the paths:

```bash
curl -s http://127.0.0.1:8000/openapi/ | python -m json.tool | head -n 40
```