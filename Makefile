.PHONY: help clusters-up clusters-down secrets build import-images \
        deploy-dev deploy-pro deploy-all status lint \
        test-unit test-dev test-pro test-all \
        destroy-dev destroy-pro destroy-all

IMAGE_NAME ?= pokedex-app
IMAGE_TAG  ?= 1.0.0
VENV_BIN   ?= .venv/bin
PYTEST     ?= $(shell [ -x $(VENV_BIN)/pytest ] && echo $(VENV_BIN)/pytest || echo pytest)
FLAKE8     ?= $(shell [ -x $(VENV_BIN)/flake8 ] && echo $(VENV_BIN)/flake8 || echo flake8)

help: ## Muestra todos los comandos disponibles
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

clusters-up: ## Crea los dos clústeres k3d (dev :8080 y pro :8081)
	k3d cluster create dev --agents 1 -p "8080:80@loadbalancer"
	k3d cluster create pro --agents 1 -p "8081:80@loadbalancer"

clusters-down: ## Elimina ambos clústeres k3d
	k3d cluster delete dev || true
	k3d cluster delete pro || true

secrets: ## Crea los namespaces (sin default) y los Secrets de k8s en dev y pro
	kubectl --context k3d-dev create namespace pokedex-dev --dry-run=client -o yaml | kubectl --context k3d-dev apply -f -
	kubectl --context k3d-pro create namespace pokedex-pro --dry-run=client -o yaml | kubectl --context k3d-pro apply -f -
	kubectl --context k3d-dev -n pokedex-dev create secret generic pokedex-secrets \
		--from-literal=DB_PASSWORD="DevPasswordSegura2026!" \
		--from-literal=MINIO_ACCESS_KEY="minioadmin" \
		--from-literal=MINIO_SECRET_KEY="DevMinioPass2026!" \
		--dry-run=client -o yaml | kubectl --context k3d-dev -n pokedex-dev apply -f -
	kubectl --context k3d-pro -n pokedex-pro create secret generic pokedex-secrets \
		--from-literal=DB_PASSWORD="ProPasswordSegura2026!" \
		--from-literal=MINIO_ACCESS_KEY="minioadmin" \
		--from-literal=MINIO_SECRET_KEY="ProMinioPass2026!" \
		--dry-run=client -o yaml | kubectl --context k3d-pro -n pokedex-pro apply -f -

build: ## Construye la imagen Docker de la aplicación
	docker build -t $(IMAGE_NAME):$(IMAGE_TAG) ./app

import-images: build ## Importa la imagen local en los clústeres k3d dev y pro
	k3d image import $(IMAGE_NAME):$(IMAGE_TAG) -c dev
	k3d image import $(IMAGE_NAME):$(IMAGE_TAG) -c pro

deploy-dev: ## Despliega/actualiza la Pokédex en DEV con Helm (2 réplicas)
	helm lint charts/pokedex
	helm upgrade --install pokedex ./charts/pokedex \
		--kube-context k3d-dev \
		-n pokedex-dev \
		-f charts/pokedex/values-dev.yaml

deploy-pro: ## Despliega/actualiza la Pokédex en PRO con Helm (4 réplicas + Redis + PDB)
	helm lint charts/pokedex
	helm upgrade --install pokedex ./charts/pokedex \
		--kube-context k3d-pro \
		-n pokedex-pro \
		-f charts/pokedex/values-pro.yaml

deploy-all: import-images secrets deploy-dev deploy-pro ## Construye, importa y despliega DEV y PRO

status: ## Muestra Pods, Services, Ingress y PDB de ambos clústeres
	@echo "=== DEV (pokedex-dev) ==="
	kubectl --context k3d-dev -n pokedex-dev get pods,svc,ingress
	@echo "\n=== PRO (pokedex-pro) ==="
	kubectl --context k3d-pro -n pokedex-pro get pods,svc,ingress,pdb

lint: ## Ejecuta linting (flake8) sobre app/ y tests/
	$(FLAKE8) app/ tests/ --max-line-length=120

test-unit: ## Ejecuta los tests simulados (modo CI/CD)
	$(PYTEST) -v tests/test_app.py

test-dev: ## Ejecuta tests de integración contra DEV (app.dev.localhost:8080)
	APP_URL=http://app.dev.localhost:8080 EXPECT_REDIS=false $(PYTEST) -v tests/test_app.py

test-pro: ## Ejecuta tests de integración contra PRO (app.pro.localhost:8081)
	APP_URL=http://app.pro.localhost:8081 EXPECT_REDIS=true $(PYTEST) -v tests/test_app.py

test-all: test-dev test-pro ## Ejecuta la batería completa de tests en DEV y PRO

destroy-dev: ## Desinstala la release de Helm en DEV
	helm --kube-context k3d-dev -n pokedex-dev uninstall pokedex || true

destroy-pro: ## Desinstala la release de Helm en PRO
	helm --kube-context k3d-pro -n pokedex-pro uninstall pokedex || true

destroy-all: destroy-dev destroy-pro ## Desinstala DEV y PRO

monitoring-up: ## Despliega kube-prometheus-stack, alertas y dashboard en k3d-pro
	helm repo add prometheus-community https://prometheus-community.github.io/helm-charts 2>/dev/null || true
	helm repo update
	helm upgrade --install monitoring prometheus-community/kube-prometheus-stack \
		--kube-context k3d-pro -n monitoring --create-namespace \
		-f k8s/monitoring/values-prometheus.yaml
	kubectl --context k3d-pro -n monitoring apply -f k8s/monitoring/alert-rules.yaml
	kubectl --context k3d-pro -n monitoring apply -f k8s/monitoring/dashboard-pokedex.yaml

monitoring-down: ## Elimina el stack de monitorización de k3d-pro
	helm --kube-context k3d-pro -n monitoring uninstall monitoring || true

grafana: ## Abre túnel local a Grafana en http://localhost:3000
	kubectl --context k3d-pro -n monitoring port-forward svc/monitoring-grafana 3000:80

prometheus: ## Abre túnel local a Prometheus en http://localhost:9090
	kubectl --context k3d-pro -n monitoring port-forward svc/monitoring-kube-prometheus-prometheus 9090:9090

visualizer: ## Abre el visualizador web en tiempo real de DEV y PRO (http://localhost:8888)
	python3 scripts/visualizer.py
