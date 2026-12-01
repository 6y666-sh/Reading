# 밑줄로그

친한 사람들끼리 같은 책을 읽고, **페이지마다 감상을 남기고 나누는** 독서 기록 앱입니다.

교환독서를 하면 책의 여백이 낙서장이 되고, 나중에 다시 꺼내 보기도 번거롭습니다. 밑줄로그는 그 메모를 앱으로 옮겨 모임 안에서 쉽게 모아 보고 의견을 나눌 수 있게 합니다.

앱 안의 "문의하기"로 들어온 버그 제보·문의·기능 제안·신고는 Claude가 **분류·추출·점수화**해서 관리자 대시보드에 정리합니다. 이 분류기는 LLM 과제(개발팀 업무: 버그 제보를 분류·추출·스코어링하고 알려진 이슈와 연결)로 만들었습니다.

## 주요 기능

- **모임:** 초대 코드로 친구를 부르고, 모임별로 책장(서재)을 함께 씁니다. 모임 표지 사진, 멤버별 색.
- **책:** 제목·ISBN으로 검색해 등록(카카오 책 검색, 쪽수는 Google Books), 직접 입력도 가능.
- **감상평:** 페이지 번호(필수)와 인용을 함께 남기고, 답글로 이야기를 나눕니다.
- **달력:** 감상평을 쓴 날을 작성자 색 점으로 보여 줍니다.
- **마이:** 프로필 사진·닉네임, 내가 쓴 감상평과 답글.
- **문의하기:** 앱에서 보낸 문의가 분류되면 상태와 답변이 보입니다.
- **관리자 대시보드(내 컴퓨터 전용):** 종류별로 묶인 문의, 긴급 배지, 연결된 알려진 이슈와 수정 버전, 부족한 정보.

## 폴더 구조

```
reading_app/
├── main.py, api_client.py, theme.py ...   앱 (Python + Flet)
├── public_config.py                        앱에 들어가는 공개 설정 (Supabase 주소, 공개용 키)
├── supabase/                               DB 스키마·권한(RLS)·마이그레이션 SQL, 책 검색 Edge Function
├── classifier/                             문의 분류기 (프롬프트, 변형 v0~v19, 평가, worker)
│   ├── data/                               평가셋 3종, few-shot 예시, 알려진 이슈(지식 기반)
│   └── README.md                           과제 조건 대응표와 전체 실험 기록
├── admin/                                  관리자 대시보드 (로컬 웹, FastAPI)
├── labeling/                               라벨링·검토용 HTML 페이지
├── research/                               실제 서비스(BookWyrm) 이슈 패턴 조사
├── eval_results/                           실험 결과 CSV·엑셀, run_log(개선 히스토리)
└── tests/                                  pytest
```

## 기술 스택

- **앱:** Python 3.12, [Flet](https://flet.dev) 1.1.3
- **백엔드:** Supabase (Auth, Postgres + RLS, Storage, RPC, Edge Function)
- **분류기:** Anthropic Claude API (Claude Haiku 5.5), Structured Outputs(JSON Schema), 함수 호출, 프롬프트 캐시
- **평가:** pytest, Python 자동 채점, CSV·엑셀 결과 관리
- **관리자 대시보드:** FastAPI + 순수 HTML/JS

## 문의 분류기 요약

한 번의 호출로 다음을 함께 냅니다.

| 태스크 | 내용 |
|---|---|
| 분류 | 유형(버그 제보·문의·기능 제안·신고·기타), 영역 9개, 정보 부족이면 답변 불가 |
| 추출 | 재현 순서, 기대/실제 동작, 오류 문구, 기기, 앱 버전, 신고 대상 등 |
| 스코어링 | 심각도 1~5(처리 우선순위), 버그 제보의 정보 완성도 0~2 |
| 연결 | 알려진 이슈 검색 도구로 같은 문제면 이슈 ID와 해결 방법, 수정 버전 |

- **쓴 기법:** System/User 분리, Markdown 프롬프트, few-shot, 분류 기준표(루브릭), CoT, JSON Schema, 함수 호출, 맥락 선별과 캐시를 고려한 배치, 프롬프트 주입 방어.
- **개선 방식:** 기준선(v0)부터 한 번에 한 가지씩 바꾼 변형을 같은 평가셋으로 비교했습니다. dev로 고치고 test는 마지막에 확인했으며, 실행마다 Run ID·정확도·응답시간·비용이 `eval_results/run_log.xlsx`에 쌓입니다.
- **평가셋:**
  - 기본 세트 107건
  - 모호하고 까다로운 세트 52건
  - 직접 라벨링한 hard2 59건: 실제 서비스 이슈 패턴을 참고해 새로 쓴 20건 포함
- **현재 기본값:** 관리자 대시보드는 Haiku + v17("사용자 입장에서 막혔으면 버그"라는 운영 기준)을 씁니다.

test 결과 (v17, 운영 기준 라벨):

| 세트 | 유형 정확도 |
|---|---|
| 기본 세트 test (46건) | 0.935 |
| 어려운 세트 test (26건) | 0.885 |
| hard2 test (30건, 3회 평균) | 0.833 |

- 앱 버전 추출은 hard2 test에서 9/9였고, 프롬프트 주입은 한 번도 따르지 않았습니다.
- 평가 라벨은 Claude 초안을 사람이 검토한 것과 직접 라벨링한 것이 섞여 있습니다.
- 자세한 실험 과정과 한계는 [classifier/README.md](reading_app/classifier/README.md)에 있습니다.

## 시작하기

### 1. 설치

```bash
cd reading_app
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/pip install -r classifier/requirements.txt -r admin/requirements.txt   # 분류기·대시보드를 쓸 때
```

### 2. 설정

`reading_app/.env.example`을 `.env`로 복사하고 값을 채웁니다. `.env`는 절대 커밋하지 마세요(`.gitignore`에 들어 있습니다).

| 이름 | 쓰는 곳 |
|---|---|
| `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` | 앱 |
| `SUPABASE_SERVICE_ROLE_KEY` | 분류 worker·관리자 대시보드 (내 컴퓨터에서만) |
| `ANTHROPIC_API_KEY` | 분류 worker·관리자 대시보드·평가 (`--backend api`) |
| `KAKAO_REST_API_KEY`, `GOOGLE_BOOKS_API_KEY` | 책 검색 Edge Function의 서버 비밀값 |

### 3. Supabase

1. SQL Editor에서 `reading_app/supabase/schema.sql`을 실행하고, 이어서 같은 폴더의 `add_*.sql`, `fix_*.sql`, `share_group_books.sql` 마이그레이션을 실행합니다.
2. 책 검색 Edge Function을 배포하고, 키는 함수 비밀값으로 넣습니다. 이렇게 하면 외부 API 키가 앱에 들어가지 않습니다.

```bash
supabase functions deploy book-search
supabase secrets set KAKAO_REST_API_KEY=... GOOGLE_BOOKS_API_KEY=...
```

### 4. 실행

```bash
cd reading_app
.venv/bin/python main.py                     # 앱
.venv/bin/python -m pytest -q                # 테스트
.venv/bin/python -m admin.app                # 관리자 대시보드 → http://127.0.0.1:8765
```

분류기 평가:

```bash
# 무료 시험(가짜 모델)
.venv/bin/python -m classifier.evaluate --dry-run --variants v17
# 실제 평가: --yes를 붙여야 실행되고, 먼저 예상 비용을 보여 줍니다
.venv/bin/python -m classifier.evaluate --dataset hard --split dev --variants v16,v17 --models claude-haiku-5-5 --repeats 3 --yes
# API 키 대신 Claude Code 헤드리스로(로그인한 Claude 구독 사용, 평가 전용)
.venv/bin/python -m classifier.evaluate --backend headless --dataset hard2 --split dev --variants v17 --models claude-haiku-5-5 --yes
```

## 보안

- **앱에는 공개 설정만 들어갑니다.** 앱에 들어가는 키는 Supabase 공개용 키뿐이고, 데이터는 RLS 권한 규칙으로 보호합니다(모임 멤버만 책·감상평을 보고, 문의는 본인 것만 봄).
- **서비스 키와 Anthropic 키는 내 컴퓨터의 `.env`에만 둡니다.** 관리자 대시보드는 `127.0.0.1`에서만 열리고, 키를 브라우저로 보내지 않습니다.
- **저장소에 올리지 않는 것:** 로그인 세션, 로컬 DB, 실제 문의 내보내기, 크롤링 원문(`.gitignore` 참고)
