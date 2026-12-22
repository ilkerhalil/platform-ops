# One place for every command. Needs Docker and make; test and lint also need uv.
LANGFUSE ?=
MONITORING ?=
MODEL ?=
PROFILES := $(if $(LANGFUSE),--profile langfuse) $(if $(MONITORING),--profile monitoring) \
	$(if $(filter local,$(MODEL)),--profile local-model)
COMPOSE := docker compose -f local/compose.yaml
export LANGFUSE_OTLP_ENDPOINT := $(if $(LANGFUSE),http://langfuse-web:3000/api/public/otel,http://stubs:8000)
export VLLM_API_BASE := $(if $(filter local,$(MODEL)),http://ollama:11434/v1,http://stubs:8000/v1)
SCRIPT := $(COMPOSE) run --rm --no-deps --env-from-file local/.state/smoke.env \
	--entrypoint /opt/venv/bin/python -v ./local:/local:ro \
	-v ./local/.state/oidc:/state/oidc:ro -v ../agent-catalog:/catalog:ro catalog-mock

.PHONY: build up seed smoke smoke-monitoring smoke-langfuse down test test-cluster lint

build:
	$(COMPOSE) build

# Keys and passwords are generated once and reused. `make down` keeps them.
local/.state/done:
	mkdir -p local/.state
	docker run --rm --user $$(id -u):$$(id -g) -v $(CURDIR)/local:/local platform-local/docket \
		python /local/init.py /local/.state

up: build local/.state/done
	$(COMPOSE) $(PROFILES) up -d --wait --wait-timeout 600

seed:
	$(SCRIPT) /local/seed.py

smoke:
	$(SCRIPT) /local/smoke.py
	@echo "--- again with the Collector stopped: the run must still finish"
	$(COMPOSE) stop otel-collector
	$(SCRIPT) /local/smoke.py --no-trace; status=$$?; $(COMPOSE) start otel-collector; exit $$status

# After `make up MONITORING=1 seed smoke`.
smoke-monitoring:
	$(SCRIPT) /local/check_monitoring.py
	$(COMPOSE) stop docket
	$(SCRIPT) /local/check_monitoring.py --alarm; status=$$?; $(COMPOSE) start docket; exit $$status

# After `make up LANGFUSE=1`.
smoke-langfuse:
	$(SCRIPT) /local/check_langfuse.py

# Containers and data volumes of this compose project only.
down:
	$(COMPOSE) --profile "*" down --volumes --remove-orphans

test:
	cd contracts && uv run pytest
	uv run pytest

# Heavy (a k3s container, 1.5 GB): network rules and manifests in a real cluster.
test-cluster:
	CLUSTER_TEST=1 uv run pytest tests/test_cluster.py

lint:
	uv run ruff check . && uv run ruff format --check . && uv run mypy
