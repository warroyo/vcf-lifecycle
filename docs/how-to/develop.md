# Develop and test

```bash
cp .env.example .env && source scripts/load-env.sh
uv run pytest
uv run ruff check
uv run python scripts/smoke-readonly.py        # live Fleet Lifecycle: GET requests only
uv run python scripts/smoke-sddc-readonly.py   # live SDDC Manager: login and GETs only
```

Tests mock all HTTP. `.env` is ignored by git.
