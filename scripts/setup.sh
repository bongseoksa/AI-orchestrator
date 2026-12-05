#!/usr/bin/env bash
# 로컬 실행 환경 준비 (여러 번 실행해도 안전하다). 전제: python3.13, ollama가 설치돼 있다.
#   ./scripts/setup.sh              # 기본 준비. 모델은 gemma4:12b만 받는다 (모든 Crew와 GUI의 기본 모델)
#   ./scripts/setup.sh --with-26b   # gemma4:26b(~15GB)도 받는다. 쓰려면 ORCH_HIGH_PERF_MODEL=gemma4:26b로 실행
# 하는 일: git 훅 연결 → .venv 생성 → 의존성 설치 → .env 생성 → Ollama 서버 기동 → 모델 받기
set -euo pipefail

cd "$(dirname "$0")/.."
WITH_26B=0
[[ "${1:-}" == "--with-26b" ]] && WITH_26B=1

step() { printf '\n[setup] %s\n' "$1"; }

for bin in python3.13 ollama; do
  command -v "$bin" >/dev/null || { echo "[setup] $bin 이 없습니다. 먼저 설치하세요 (ONBOARDING.md)"; exit 1; }
done

step "git pre-commit 훅 연결"
git config core.hooksPath .githooks

step "Python 가상환경 (.venv)"
[[ -d .venv ]] || python3.13 -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirements.txt

step ".env"
if [[ -f .env ]]; then
  echo "  있음 (그대로 둔다)"
else
  cp .env.example .env
  echo "  .env.example에서 만들었다. 노션 도구를 쓰려면 NOTION_TOKEN을 채운다"
fi

step "Ollama 서버 (http://localhost:11434)"
if curl -sf http://localhost:11434/api/tags >/dev/null; then
  echo "  실행 중"
else
  mkdir -p logs
  OLLAMA_CONTEXT_LENGTH="${OLLAMA_CONTEXT_LENGTH:-16384}" nohup ollama serve >>logs/ollama-serve.log 2>&1 &
  for _ in $(seq 1 20); do
    curl -sf http://localhost:11434/api/tags >/dev/null && break
    sleep 1
  done
  curl -sf http://localhost:11434/api/tags >/dev/null || { echo "  기동 실패: logs/ollama-serve.log 확인"; exit 1; }
  echo "  백그라운드로 띄웠다 (로그: logs/ollama-serve.log)"
fi

step "Ollama 모델"
MODELS=(gemma4:12b)
[[ $WITH_26B -eq 1 ]] && MODELS+=(gemma4:26b)
for m in "${MODELS[@]}"; do
  if ollama list | awk 'NR>1{print $1}' | grep -qx "$m"; then
    echo "  $m 있음"
  else
    ollama pull "$m"
  fi
done

step "완료. 다음: source .venv/bin/activate && python main.py gui"
