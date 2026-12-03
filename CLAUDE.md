# CLAUDE.md

Ozon repricer. Python 3.12, uv, async httpx, SQLAlchemy 2 + Alembic, aiogram 3, gspread. See README.md.

## Hard rules
- Prices are changed ONLY by deterministic code: `app/engine/calculator.py` → `app/engine/cycle.py`. AI code (`app/ai`) never calls Ozon and never sets a price; it proposes actions from `app/ai/actions.py`, applied after the owner's confirm button.
- Claude runs only on the subscription (`CLAUDE_CODE_OAUTH_TOKEN`, `claude -p ... --output-format json`). Never add ANTHROPIC_API_KEY / OPENAI_API_KEY or an Anthropic SDK client. Never use `claude --bare` (it requires an API key).
- The margin floor always wins over every strategy and owner-initiated price (rollback, approvals). MRC is a lower bound on the buyer price.
- Secrets live only in env vars (Railway Variables). Never log or commit them; logging masks known secret values.
- Ozon limits: ≤10 price updates/hour/product, ≤1000 items per import, analytics 1 req/min. Verify new endpoints against the swagger (docs/ozon_api.md).

## Commands
- `uv run pytest` (tests use a fake Ozon in tests/mock_ozon.py, in-memory sheet, SQLite)
- `uv run ruff check . && uv run ruff format app`
- `uv run alembic revision --autogenerate -m "..."` after model changes
