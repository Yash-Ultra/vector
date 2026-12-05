# Vector — repo guide for AI agents

Owner: **San March**.

Autonomous data incident response on DataHub. An evidence-gated Claude agent investigates a silent semantic data failure using real DataHub lineage/contracts, repairs the pipeline, verifies with the invariant suite, and writes the incident back to DataHub. Architecture: `san_docs/san_architecture.md`. Fixture details: `san_pipeline/san_pipeline_guide.md`.

## Layout

- `san_backend/san_core/` — FastAPI app (`san_api.py`, port 8400), domain models (`san_models.py`), incident store (`san_store.py`), deterministic warehouse ops (`san_warehouse.py`), repair engine (`san_repair.py`), config (`san_config.py`).
  - `san_agent/` — Claude tool loop (`san_investigator.py`), tool implementations + evidence gates (`san_tools.py`), system prompt (`san_prompts.py`).
  - `san_datahub/` — SDK ingestion (`san_ingest.py`), GraphQL read client (`san_client.py`), incident/docs/tag writeback (`san_writeback.py`).
- `san_pipeline/` — deterministic DuckDB demo fixture: `san_generate_sources.py` (seeded incident), `san_run.py` (build), `san_transforms/*.sql`, `san_baselines/` (committed healthy record), `san_invariants/` (32 pytest tests).
- `san_frontend/` — Next.js 16 command center. Has its own `SAN_CLAUDE.md`/`SAN_AGENTS.md` — read them before frontend work.
- `san_data/` — generated warehouse + incident records (mostly gitignored; do not hand-edit).
- `san_docs/` — system architecture.

## Commands

```bash
make setup          # uv sync
make demo-reset     # seed INCIDENT fixture + rebuild warehouse (the demo's ground state)
make demo-healthy   # seed healthy fixture + rebuild
make build          # rebuild warehouse from existing CSVs
make test           # run the 32 pipeline invariants (incident mode fails exactly 7)
make baselines      # regenerate committed baselines (temp dir; never clobbers data/)

uv run uvicorn san_core.san_api:app --port 8400 --app-dir san_backend   # backend
uv run python -m san_core.san_datahub.san_ingest                      # push metadata to DataHub
cd san_frontend && npm run dev                                        # frontend on :3000
datahub docker quickstart                                       # DataHub OSS (UI :9002, GMS :8080)
```

## Conventions (load-bearing — do not break)

- **Types contract:** `san_backend/san_core/san_models.py` and `san_frontend/src/san_lib/san_types.ts` mirror each other EXACTLY. Change both together or neither.
- **Facts vs hypotheses:** `EvidenceItem`s are produced only by deterministic tool code — never free-typed by the LLM. Hypotheses/root causes must cite evidence ids; `confirm_root_cause` is machine-validated (`san_agent/san_tools.py`). Do not weaken these gates.
- **No fabricated data:** every number/edge/diff shown in the UI must be real output of real execution (DuckDB, DataHub GraphQL, pytest, difflib, git). The scenario is synthetic and disclosed; the execution is not. Frontend placeholder fixtures may only render behind `?preview=` with the PREVIEW watermark.
- **No incident leakage:** nothing in prompts, metadata docs, or invariants may name the seeded incident's nature (cents-vs-dollars / cloudpay_v2 as the culprit). The agent must discover it from data. `san_pipeline/san_generate_sources.py` is the only place that knows.
- **Repairs** may only touch `san_pipeline/san_transforms/*.sql` (enforced in `san_repair.py`); verification = full warehouse rebuild + all 32 invariants green + KPI anomaly ratio in [0.8, 1.3].
- **Determinism:** the fixture is byte-identical per run (pinned ANCHOR_DAY 2026-08-09, seed 42, no wall clock). Don't introduce wall-clock or nondeterminism into `san_pipeline/`.
- `san_pipeline/san_baselines/*.json` are committed healthy references — regenerate only via `make baselines`, never edit by hand.

## Environment (.env at repo root; see .env.example)

- `ANTHROPIC_API_KEY` (required for investigations), `ANTHROPIC_MODEL` (default `claude-opus-5`)
- `DATAHUB_GMS_URL` (default `http://localhost:8080`), `DATAHUB_GMS_TOKEN` (optional)
- `VECTOR_DISABLE_DATAHUB=true` — ablation: DataHub tools return errors (for evals)
- `VECTOR_CREATE_PR=true` — after a VERIFIED repair, push the `vector/fix-*` branch and open a real PR via `gh`. **Default false**; the demo and evals must never push to a remote. Requires `gh auth`. Caveat: `demo/reset` only deletes *local* fix branches, so an opened PR/remote branch needs manual cleanup.
- `VECTOR_TRACING=true` + `PHOENIX_COLLECTOR_ENDPOINT` — optional OTel/Phoenix tracing (`uv sync --extra tracing`, `uv run phoenix serve`). **Default false**: with it unset no tracing package is imported and every hook is a no-op. Never part of correctness.
- `VECTOR_API_PORT` (default 8400); frontend: `NEXT_PUBLIC_VECTOR_API_URL`
- Never commit `.env`.

## Demo-reset contract

`POST /api/demo/reset` (or `make demo-reset` + re-ingest) must return the system to the exact broken initial state, idempotently: transforms restored from git (+ `.sql.orig` backups removed), incident-mode sources regenerated, warehouse rebuilt, incident records cleared, `vector/fix-*` branches deleted, DataHub metadata re-synced. Anything you add that mutates state during a run must be covered by this reset.
