.PHONY: up down logs ps e2e nodetool kill-node start-node cl-demo

up:
	docker compose up --build -d
	@echo "Starting. Cassandra forms the cluster node-by-node (~2-3 min). Watch: make ps"

down:
	docker compose down -v

logs:
	docker compose logs -f --tail=100 consumer-service

ps:
	docker compose ps

e2e:
	python3 e2e/e2e_test.py

# scenario 6 helpers -------------------------------------------------
nodetool:
	docker compose exec -T cassandra-1 nodetool status

kill-node:
	docker compose stop cassandra-2
	@echo "cassandra-2 stopped. QUORUM writes still succeed (2/3). Send events, then: make start-node"

start-node:
	docker compose start cassandra-2

# show CL trade-off with a node down (run after `make kill-node`)
cl-demo:
	@echo "CL=ONE / QUORUM succeed with one node down; CL=ALL fails. Set WRITE_CONSISTENCY/READ_CONSISTENCY and restart consumer to demo."
