.PHONY: up down logs seed recompute export e2e e2e-quick ps

up:
	docker compose up --build -d
	@echo "Stack starting. Watch health with: make ps"

down:
	docker compose down -v

logs:
	docker compose logs -f --tail=100

ps:
	docker compose ps

# seed ~600 historical sessions over the last 10 days (retention/cohort data)
seed:
	curl -fsS -X POST "http://localhost:8090/generate/backfill?days=10&sessions=600" | python3 -m json.tool

# manual recompute for a date: make recompute DATE=2026-11-14
recompute:
	curl -fsS -X POST "http://localhost:8091/recompute/$(DATE)" | python3 -m json.tool

# manual S3 export for a date: make export DATE=2026-11-14
export:
	curl -fsS -X POST "http://localhost:8091/export/$(DATE)" | python3 -m json.tool

e2e:
	python3 e2e/e2e_test.py

e2e-quick:
	python3 e2e/e2e_test.py --quick
