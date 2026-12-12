#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -x ".venv/bin/python" ]; then
  echo "Виртуальное окружение .venv не найдено. Создайте его: uv venv .venv && uv pip install --python .venv/bin/python -e ."
  exit 1
fi

export OLLAMA_LAWYER_SUPERVISED=1

while true; do
  set +e
  .venv/bin/python -m ollama_lawyer.main "$@"
  rc=$?
  set -e
  if [ "$rc" -eq 42 ]; then
    echo "[OllamaLawyer] Переключение сетевого режима (LAN/Local) — перезапуск..."
    sleep 0.5
    continue
  fi
  exit "$rc"
done
