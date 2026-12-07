#!/usr/bin/env bash
# Lokales Setup-Skript für TickForge
set -euo pipefail

echo "🚀 TickForge Setup"
echo "=================="

# uv prüfen
if ! command -v uv &> /dev/null; then
  echo "❌ uv ist nicht installiert. Install: https://docs.astral.sh/uv/getting-started/installation/"
  exit 1
fi

# Docker prüfen
if ! command -v docker &> /dev/null; then
  echo "❌ Docker ist nicht installiert."
  exit 1
fi

# .env anlegen falls noch nicht vorhanden
if [ ! -f .env ]; then
  echo "📝 Lege .env aus .env.example an…"
  cp .env.example .env
  echo "   Bitte API-Keys in .env eintragen."
fi

# Dependencies
echo "📦 Installiere Dependencies mit uv sync…"
uv sync --all-extras

# Pre-commit
echo "🪝 Installiere pre-commit Hooks…"
uv run pre-commit install
uv run pre-commit install --hook-type commit-msg

# Docker / DB
echo "🐘 Starte TimescaleDB…"
docker compose up -d timescaledb

# Warten bis DB ready
echo "⏳ Warte auf TimescaleDB…"
sleep 5

echo ""
echo "✅ Setup fertig!"
echo ""
echo "Nächste Schritte:"
echo "  1. .env mit API-Keys befüllen"
echo "  2. uv run alembic upgrade head    (sobald Phase 1a fertig ist)"
echo "  3. uv run pytest                  (Tests)"
echo "  4. uv run tickforge               (App starten, sobald Phase 4 fertig)"
