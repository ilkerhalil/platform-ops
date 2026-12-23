# One place for every command. Needs Docker, make and uv.
LANGFUSE ?=
MONITORING ?=
MODEL ?=
# Run only some e2e steps: make e2e STEPS="4a 5"
STEPS ?=
PROFILES := $(if $(LANGFUSE),--profile langfuse) $(if $(MONITORING),--profile monitoring) \
	$(if $(filter local,$(MODEL)),--profile local-model)
COMPOSE := docker compose -f local/compose.yaml
export LANGFUSE_OTLP_ENDPOINT := $(if $(LANGFUSE),http://langfuse-web:3000/api/public/otel,http://stubs:8000)
export VLLM_API_BASE := $(if $(filter local,$(MODEL)),http://ollama:11434/v1,http://stubs:8000/v1)
# A one-off Python script in the catalog image, inside the compose network.
SCRIPT := $(COMPOSE) run --rm --no-deps --env-from-file local/.state/publish.env \
	--entrypoint /opt/venv/bin/python -v ./local:/local:ro \
	-v ./local/.state/oidc:/state/oidc:ro -v ../agent-catalog:/catalog:ro

.PHONY: build up publish e2e smoke-monitoring smoke-langfuse down test test-cluster lint

build:
	$(COMPOSE) --profile images $(PROFILES) build

# Keys and passwords are generated once and reused. `make down` keeps them.
local/.state/done-2:
	mkdir -p local/.state
	docker run --rm --user $$(id -u):$$(id -g) -v $(CURDIR)/local:/local platform-local/docket \
		python /local/init.py /local/.state

# One k3s on this machine at a time (8 GB): wait for anybody else's to finish.
up: build local/.state/done-2
	@while docker ps --format '{{.Names}} {{.Image}}' | grep -v '^platform-local-k3s ' | grep -q k3s; \
		do echo "waiting for another k3s container to stop"; sleep 20; done
	$(COMPOSE) $(PROFILES) up -d --wait --wait-timeout 600
	uv run python local/cluster.py

# The sample agents, through `catalog eval` (rule based, not a real eval), build and release.
publish:
	$(SCRIPT) --user 0 -w /tmp -v platform-local_store:/store -e PYTHONPATH=/local \
		-e EVAL_EXECUTOR=rule_executor:make -e MOCK_URL=http://catalog-mock:8420 \
		-e REGISTRY_URL=http://docket:8100 catalog-mock /local/publish.py

# The stack, the sample agents and every end-to-end claim. Safe to repeat on a running stack.
e2e: up publish
	uv run python local/e2e.py $(STEPS)

# After `make e2e MONITORING=1`.
smoke-monitoring:
	$(SCRIPT) catalog-mock /local/check_monitoring.py
	$(COMPOSE) stop docket
	$(SCRIPT) catalog-mock /local/check_monitoring.py --alarm; status=$$?; \
		$(COMPOSE) start docket; exit $$status

# After `make up LANGFUSE=1`.
smoke-langfuse:
	$(SCRIPT) catalog-mock /local/check_langfuse.py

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
