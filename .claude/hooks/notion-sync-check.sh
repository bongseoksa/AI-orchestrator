#!/bin/bash
# Stop 훅: 레포 변경 시 노션 반영 점검 (규칙 원본: CLAUDE.md "노션 작성 원칙 > 레포 변경 시 노션 반영")
# 마지막 점검 뒤 레포 상태(HEAD, 변경 내용, 추적하지 않는 파일)가 바뀌었으면 한 번 멈추고 노션 반영 판단을 요구한다.

input=$(cat)
cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null || exit 0
gitdir=$(git rev-parse --absolute-git-dir 2>/dev/null) || exit 0
state_file="$gitdir/claude-notion-sync-state"

current=$(
  {
    git rev-parse HEAD 2>/dev/null
    git diff HEAD 2>/dev/null
    git -c core.quotePath=false ls-files --others --exclude-standard
    git -c core.quotePath=false ls-files --others --exclude-standard | git hash-object --stdin-paths 2>/dev/null
  } | shasum | cut -d' ' -f1
)

# 첫 실행: 기준 상태만 저장한다
if [ ! -f "$state_file" ]; then
  echo "$current" > "$state_file"
  exit 0
fi

previous=$(cat "$state_file")
echo "$current" > "$state_file"

# 이미 이 훅으로 멈춘 뒤 이어서 끝내는 경우는 통과 (무한 반복 방지)
if [ "$(printf '%s' "$input" | jq -r '.stop_hook_active // false')" = "true" ]; then
  exit 0
fi

[ "$previous" = "$current" ] && exit 0

reason='[노션 반영 점검] 마지막 점검 뒤 이 레포에 변경(커밋 또는 작업 트리 변경)이 생겼다. CLAUDE.md "노션 작성 원칙 > 레포 변경 시 노션 반영"에 따라 (1) 이 변경이 노션 `AI-orchestrator` 페이지와 하위 페이지(ID는 config/notion_pages.json) 내용에 영향을 주는지 판단하고 (2) 영향이 있으면 작업 절차대로 편집안을 만들어 노션 API(노션 편집 에이전트)로 반영하거나, 반영 전 사용자 확인이 필요하면 편집안과 함께 묻고 (3) 답변에 "노션 반영: 완료 / 대기(이유) / 불필요(이유)" 중 한 줄을 남긴다.'

jq -n --arg r "$reason" '{decision: "block", reason: $r}'
