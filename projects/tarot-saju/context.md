# 프로젝트 맥락: 점하나 (타로 & 사주)

이 맥락은 지금 작업의 대상 프로젝트다. 다른 프로젝트(AI Interview, Rubric 채점, FastAPI, Phase 5 등)의 기록이 참고 자료에 섞여 있으면 이 프로젝트와 무관하므로 쓰지 않는다.

## 서비스
- 타로 카드 3장을 고르면 AI 해석이 스트리밍으로 오고, 결과를 링크로 공유하는 모바일 우선 웹 서비스(서비스명 점하나)
- 타로는 무료 진입 훅(유저 획득), 사주는 유료 수익화 레이어(Phase 2, 아직 코드 없음)
- 비즈니스 모델 v1(2026-12-13 대표 결정, 원본 tarot-saju `docs/specs/08-business-model.md`): 무료 무제한, 결과 하단 배너 매회 + 전면 광고는 세션 2번째 해석부터 3회당 1회. 해석은 D-v1 하이브리드(카드별 해석은 정적 데이터로 즉시, 종합 조언만 LLM, 15초 넘으면 정적 문구로 대체). 서빙은 저가 외부 API가 기본 후보
- 내맘 첫 MVP로 확정(2026-12-13 사용자 결정). 출시 전 점검(서빙, 호스팅, 단위 경제) 중 하나라도 기준 미달이면 동결한다

## 레포 (대상 레포 키 `tarot`, 경로 `../tarot-saju`)
- pnpm 모노레포. `apps/web`(React 19 + Vite + TypeScript + Tailwind v4 + React Router + Zustand), `packages/shared`(공유 타입, 카드 22장 정적 데이터, 프롬프트 빌더), `packages/msw-handler`(테스트 API 모킹), `supabase/functions`(interpret, og-image Edge Function), `scripts/local-proxy.mjs`(Supabase 대신 Ollama로 SSE 중계하는 로컬 프록시)
- 테스트: Vitest + React Testing Library. API는 MSW로 가로채고 `vi.mock`으로 Supabase를 모킹하지 않는다. lint/test/build는 `apps/web`에서 `pnpm` 으로 실행
- 레포 규칙: `RULES.md`(문서 먼저, TDD, 스펙 준수, 코드 주석 영어, 사용자 문자열 한국어), 스펙 `docs/specs/`, 진행 `docs/PROGRESS.md`, 남은 작업 상세 `docs/handoff/sprint-3.md`
- AI 역할은 해석 문장 생성뿐. 카드 뽑기는 랜덤, 카드 의미와 스프레드는 정적 데이터. AI 서빙은 로컬 Ollama(gemma4:e4b, 이 장비에는 gemma4:12b) + Cloudflare Tunnel

## 진행 상태 (기준 2026-12-13)
- 29개 작업 중 20개 완료(Sprint 0~2). Sprint 3(광고, GA4, SEO, 배포, Sentry 등) 0/9
- Supabase 리모트 프로젝트는 DNS가 해석되지 않는다(일시정지 또는 삭제 추정). 로컬 검증은 `scripts/local-proxy.mjs` 경로로 한다
- 해석 1건 149초는 로컬 gemma4:12b 시절 값으로 폐기. 출시 서빙은 외부 저가 API, 카드별 해석은 정적 문장으로 즉시 표시(D-v1). 광고는 `HAS_AD_CONTENT=false`로 꺼져 있다. 지연과 광고는 다시 논의하지 않는다
- 결과 화면 훅 버그는 수정됨(tarot-saju `c8142c8`)

## 출시 전 점검 (통과 기준은 가정)
1. 휴면 복구: 해석 1건이 끝까지 돈다
2. AI 서빙 방식 비교(로컬 고정 터널, 서버리스 GPU, 외부 LLM API): 14일 가동률 95%, p95 30초 이하
3. 호스팅: Vercel Hobby는 비상업 한정이라 광고를 붙이면 못 쓴다. Cloudflare Pages 검토
4. 도메인, 개인정보처리방침, ads.txt
5. 단위 경제: 방문당 LLM 비용, 광고 수익 추정, 손익분기 방문 수
6. 차별점: 경쟁작(점신, 헬로우봇, 포스텔러, 보라) 대비 한 줄. 자료 `docs/reference/user-reviews.md`, `docs/reference/app-hands-on.md`

## 출시 후 지표 (가정, 사용자 확정 필요)
1일 재방문 15%, 7일 재방문 5%, 결과 도달률(광고 뒤 결과까지) 60%, 방문당 순수익 0 이상, 사주 수요 신호

## 작업 원칙
- 사람(대표)은 결정, 승인, 계정과 결제를 맡는다. 에이전트는 설계, 구현, 로컬 검증을 한다
- 확인된 사실은 파일 경로로 근거를 붙이고, 확인 안 된 수치는 '가정'으로 적는다
- 노션 문서: `점하나 (타로&사주)` 페이지와 하위 페이지(실사용자 후기, 경쟁 앱 직접 사용)
