# Mojing AI Mirror (`mojing-ai-mirror`)

Three-tier monorepo for the Mojing AI Smart Mirror system:

- **`agent/`** — Python FastAPI + AI Agent service (`uvicorn Mojing.api.server:app`, default `:8003`): multi-intent routing (`L0` + non-blocking ONNX `L1` + `L2`), SSOT JSON/timing utilities (`Mojing.infra.json_utils`, `Mojing.runtime.timing`), tenant-coalesced & concurrency-bounded background memory tasks (`Mojing.runtime.memory_coalescer`), skincare cabinet & skin diary tools, deep research harness, hybrid BGE/MiniLM + BM25 + Ebbinghaus memory retrieval, Kafka task events, and backend service projection.
- **`backend/`** — Go 1.24 + Gin + PostgreSQL/pgx + Redis + Kafka gateway & API services (`:8000` Nginx gateway, `:8011` `mojing-server`, `:8012` `mojing-worker`, `mojing-migrate`), shared `internal/dbutil` helpers, fail-loud storage/TOS compensation logging, MiniProgram REST/SSE APIs, IoT device binding/MQTT lifecycle, and async task state machine.
- **`miniprogram/`** — WeChat MiniProgram TypeScript + Tailwind CSS + Centrifugo real-time client (`miniprogram/`, tests in `tests/`).

## Quick Start

> Copy each component's `.env.example` to `.env` (`.env` is gitignored — never commit real credentials).

### 1. Agent (`agent/`)

```bash
cd agent
cp .env.example .env
# Fill in database DSN and model provider keys in .env
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest tests/ -q
```

### 2. Backend (`backend/`)

```bash
cd backend
cp .env.example .env
# Fill in MOJING_PG_PASSWORD, MOJING_AGENT_PROJECTION_TOKEN, etc. in .env
go vet ./...
go test -race -count=1 ./...
```

### 3. MiniProgram (`miniprogram/`)

```bash
cd miniprogram
# Set your local WeChat MiniProgram appid in project.config.json (or project.private.config.json)
npm install
npm run typecheck
npm run test:realtime
npm run build
```

See sub-directory `README.md` and `docs/` files for detailed module indices and architectural notes.
