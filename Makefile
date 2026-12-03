# Vector — Autonomous Data Incident Response
UV := uv run

.PHONY: verify-check setup demo-reset demo-healthy build test baselines datahub-up datahub-setup ingest api frontend demo-run evals e2e

setup:
	uv sync
	cd san_frontend && npm install

## -- demo data stack ---------------------------------------------------------

demo-reset:
	git checkout -- san_pipeline/san_transforms/ 2>/dev/null || true
	rm -f san_pipeline/san_transforms/*.sql.orig
	$(UV) python san_pipeline/san_generate_sources.py --mode incident
	$(UV) python san_pipeline/san_run.py
	rm -f san_data/san_incidents/inc_*.json san_data/san_incidents/*.transcript.jsonl

demo-healthy:
	git checkout -- san_pipeline/san_transforms/ 2>/dev/null || true
	rm -f san_pipeline/san_transforms/*.sql.orig
	$(UV) python san_pipeline/san_generate_sources.py --mode healthy
	$(UV) python san_pipeline/san_run.py

build:
	$(UV) python san_pipeline/san_run.py

test:
	$(UV) pytest san_pipeline/san_invariants -v

baselines:
	$(UV) python san_pipeline/san_make_baselines.py

## -- DataHub -----------------------------------------------------------------

datahub-up:
	DOCKER_HOST=$${DOCKER_HOST:-unix://$$HOME/.colima/default/docker.sock} \
		datahub docker quickstart --version v1.7.0

# Mints a PAT, writes it to .env, ingests the pipeline metadata, verifies round-trip.
datahub-setup:
	bash san_scripts/san_setup_datahub.sh

ingest:
	$(UV) python -m san_core.san_datahub.san_ingest

## -- services ----------------------------------------------------------------

api:
	$(UV) uvicorn san_core.san_api:app --port 8400 --app-dir san_backend

frontend:
	cd san_frontend && npm run dev

# Start both services (Ctrl-C stops both). For the demo, run `make demo-reset` first.
demo-run:
	@trap 'kill 0' INT TERM; \
	$(UV) uvicorn san_core.san_api:app --port 8400 --app-dir san_backend & \
	(cd san_frontend && npm run dev) & \
	wait

## -- verification -------------------------------------------------------------

# Deterministic, keyless verification suite — same checks CI runs.
# No Anthropic key, no live DataHub, no remote. Restores the incident fixture.
verify-check:
	bash san_scripts/san_verify_check.sh

evals:
	$(UV) python -m san_evals.san_run_evals

e2e:
	cd san_frontend && npx playwright test
