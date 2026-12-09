#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
npm --prefix frontend install
npm --prefix frontend run typecheck
npm --prefix frontend run build
echo "Фронтенд собран в backend/ollama_lawyer/static/"
