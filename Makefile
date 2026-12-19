UV ?= uv
PORT ?= 8080
WEB_PORT ?= $(PORT)
RTMP_PORT ?= 1935
HLS_PORT ?= 8888
RTMP_API_PORT ?= 9997
BRIDGE_PORT ?= 8766
IFACE ?=
ADAPTER ?=

export WEB_PORT RTMP_PORT HLS_PORT RTMP_API_PORT

.PHONY: up bridge run down logs build test lint help .env

help:
	@echo "Targets:"
	@echo "  make up      build and start rtmp + web containers (generates .env token if missing)"
	@echo "  make bridge  run the host camera bridge using the token from .env"
	@echo "  make run     make up, then run the camera bridge in the foreground"
	@echo "  make down    stop and remove containers"
	@echo "  make logs    follow container logs"
	@echo "  make build   rebuild the web container image"
	@echo "  make test    run the test suite"
	@echo "  make lint    run ruff and mypy"
	@echo ""
	@echo ".env holds CAMERA_BRIDGE_TOKEN (generated on demand, mode 600, gitignored)."
	@echo "Variables: IFACE=<net-iface> for local IP, ADAPTER=<hciN> for Linux/BlueZ Bluetooth adapter."

# Create .env with a random bridge token if missing or empty; keep any existing token.
.env:
	@python3 -c 'from pathlib import Path; import os, secrets; p = Path(".env"); text = p.read_text() if p.exists() else ""; lines = text.splitlines(); existing = [l.split("=", 1)[1].strip() for l in lines if l.startswith("CAMERA_BRIDGE_TOKEN=") and l.split("=", 1)[1].strip()]; token = existing[0] if existing else secrets.token_hex(32); new_lines = lines if existing else [l for l in lines if not l.startswith("CAMERA_BRIDGE_TOKEN=")] + ["CAMERA_BRIDGE_TOKEN=" + token]; (p.write_text("\n".join(new_lines) + "\n") if not existing else None); (print("Generated CAMERA_BRIDGE_TOKEN in .env") if not existing else None); os.chmod(p, 0o600)'

build: .env
	docker compose build

up: .env
	docker compose up --build -d --wait
	@ip=$$(ipconfig getifaddr $(if $(IFACE),$(IFACE),en0) 2>/dev/null || hostname -I 2>/dev/null | awk '{print $$1}'); \
	 echo "Web UI (local): http://localhost:$(WEB_PORT)"; \
	 echo "Web UI (LAN):   http://$${ip:-<host-lan-ip>}:$(WEB_PORT)"; \
	 echo "RTMP ingest:    rtmp://$${ip:-<host-lan-ip>}:$(RTMP_PORT)/live/gopro"; \
	 echo "HLS preview:    http://$${ip:-<host-lan-ip>}:$(HLS_PORT)/live/gopro/"; \
	 echo "Start the host camera bridge with: make bridge (or make run)"

bridge: .env
	@token=$$(sed -n 's/^CAMERA_BRIDGE_TOKEN=//p' .env | tail -n 1); \
	 $(UV) run gopro-live bridge --host 0.0.0.0 --port $(BRIDGE_PORT) --rtmp-api http://127.0.0.1:$(RTMP_API_PORT) --bridge-token "$$token" $(if $(IFACE),--iface $(IFACE),) $(if $(ADAPTER),--adapter $(ADAPTER),)

run: up
	$(MAKE) bridge

down:
	docker compose down

logs:
	docker compose logs -f --tail 100

test:
	$(UV) run pytest

lint:
	$(UV) run ruff check . && $(UV) run mypy
