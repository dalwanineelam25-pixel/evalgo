# Tiny support agent (EvalGo test fixture)

A minimal agent EvalGo can connect with no code: `POST /chat`, `GET /health`, Claude via `ANTHROPIC_BASE_URL`, SQLite at `DB_PATH`, a Dockerfile.

Business rule: a support ticket is created only after the customer explicitly confirms they want one.
