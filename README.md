# InboxPilot

하루 수십 통의 업무 메일을 받는 직장인이 중요한 메일을 놓치지 않고, 비슷한 답장을 매번 새로 쓰지 않도록 돕는 앱입니다.
네이버·Gmail 받은편지함에 새 메일이 오면 감시 프로그램이 Solar 로 분류·요약해 두고, 메일을 골라 답장 방향 한 줄을 적으면 참고 자료와 예전 답장을 찾아 존댓말 초안을 써서 그 계정의 임시보관함에 넣어 둡니다. 보내기는 사람이 메일함에서 직접 합니다.

미니 앱 스타터 템플릿으로 만든 저장소입니다. 비밀 값(메일 앱 비밀번호, API 키, DB 주소, 로그인 비밀번호)은 `.env`(내 컴퓨터)와 Railway 서비스 변수(배포한 앱)에만 둡니다.

## 공개 URL

https://inboxpilot-web-production.up.railway.app (숫자 4자리 로그인 비밀번호가 있어야 열립니다)

## 파일 안내

| 파일 또는 폴더 | 하는 일 |
|---|---|
| `app.py` | Streamlit 화면. 로그인, 메일 목록(30초마다 새 메일 확인), 답장 초안 만들기, 임시보관함 저장 |
| `watcher.py` | 감시 프로그램. 계정마다 새 메일만 내려받아 DB 에 저장하고 Solar 로 분류합니다(Gmail 은 IMAP IDLE, 네이버는 60초마다 확인) |
| `assistant.py` | Solar 프롬프트와 생성 파라미터. 메일 분류(`classify`), 참고 자료 검색 후 답장 초안(`draft_reply`) |
| `mailer.py` | 네이버·Gmail IMAP 읽기, 메일 해석, 받은 계정의 임시보관함에 답장 저장 |
| `db.py` | Railway PostgreSQL(pgvector) 표 만들기와 읽고 쓰기. 모든 표는 `inboxpilot` 스키마 안에 있습니다 |
| `solar.py` | Solar `chat` 함수와 Upstage 임베딩 `embed` 함수 |
| `ingest.py`, `knowledge/` | `knowledge/` 의 `.md` 참고 자료를 문단 단위로 임베딩해 DB 에 넣습니다(바뀐 파일만) |
| `start.py`, `railpack.json` | Railway 시작 명령. 서비스 변수 `APP_ROLE` 이 web 이면 화면, worker 면 감시 프로그램을 띄웁니다 |
| `.env.example` | 변수 이름만 적힌 본보기. 값은 `.env` 에만 적습니다 |
| `requirements.md` | 기획 정리, 구조, 요구사항 체크리스트, 테스트 입력 4개 |
| `AGENTS.md`, `CLAUDE.md` | AI 코딩 도구가 따르는 규칙(CLAUDE.md 는 AGENTS.md 를 그대로 불러옵니다) |
| `.github/` | push 할 때 AI 코드 리뷰 댓글을 다는 워크플로. 고치지 않습니다 |

## 제출할 내용

### 주요 기능

- **새 메일 자동 분류(핵심 기능 1)**: 감시 프로그램이 네이버·Gmail 받은편지함을 지켜보다 새 메일만 내려받아 분류(회신 필요 / 참고 / 일정·요청 / 광고·알림), 우선순위(높음 / 보통 / 낮음), 판단 근거 한 문장, 3줄 요약을 붙여 저장합니다. 버튼을 누르지 않아도 2분 안에 목록에 나타나고, 메일함에서는 읽음 처리되지 않습니다.
- **참고 자료 기반 답장 초안(핵심 기능 2)**: 메일을 고르고 답장 방향 한 줄을 넣으면, `knowledge/` 참고 자료와 예전에 쓴 답장 중 비슷한 것을 벡터 검색으로 찾아 존댓말 초안(5문장 이내)을 쓰고, 참고한 자료 이름을 함께 보여 줍니다.
- **임시보관함 저장**: 초안을 고친 뒤 "임시보관함에 저장"을 누르면 그 메일을 받은 계정(네이버 → 네이버, Gmail → Gmail)의 임시보관함에 "Re:" 답장으로 저장됩니다. 앱은 메일을 보내지 않습니다.
- **안전장치**: 4자리 비밀번호 로그인, 빈 입력이면 Solar 를 부르지 않음, 답장과 관계없는 방향이면 저장 버튼 비활성화.

### 시스템 구조

```
[네이버·Gmail 받은편지함]
        │ IMAP (Gmail: IDLE 즉시 / 네이버: 60초마다, 읽기 전용·BODY.PEEK)
        ▼
 watcher.py ── 새 메일(UID 기준) ──▶ db.py ──▶ [Railway PostgreSQL + pgvector]
        │                                        ├ mail_sync   계정별 마지막 UID
        └─ assistant.classify ─▶ Solar          ├ mails       메일 + 분류 결과
                                                 ├ knowledge   참고 자료 조각 + 임베딩
 ingest.py ── knowledge/*.md ─▶ Upstage 임베딩 ─▶ └ sent_replies 저장한 답장 + 임베딩
                                                          ▲
 app.py (Streamlit, 로그인) ── 30초마다 DB 확인 ─────────────┘
   └ 답장 방향 입력 ─▶ assistant.draft_reply
        ├ Upstage 임베딩(질문) ─▶ pgvector 검색: 참고 자료 4개 + 예전 답장 2개
        ├ Solar(chat) ─▶ JSON {관련, 초안, 쓴 자료}
        └ 저장 ─▶ mailer.save_draft_for ─▶ 받은 계정의 임시보관함(IMAP APPEND, \Draft)
```

- 화면에 넣은 답장 방향은 메일 본문과 함께 임베딩되어 참고 자료를 찾는 데 쓰이고, 찾은 자료·예전 답장·원 메일·답장 방향이 한 번에 Solar 로 갑니다. Solar 는 JSON 으로 답하고, 화면은 초안과 실제로 쓴 자료 이름만 보여 줍니다.
- 배포는 Railway 한 프로젝트 안에 `inboxpilot-web`(화면), `inboxpilot-worker`(감시 프로그램), `PG_Vector`(DB) 세 서비스로 나뉩니다. 두 앱 서비스는 같은 코드를 쓰고 `APP_ROLE` 로 역할을 나눕니다. DB 는 Railway 내부 주소로만 접속합니다.

### 핵심 AI 코드

`assistant.py` 의 답장 초안 함수입니다. 참고 자료를 벡터로 찾아 프롬프트에 넣고, Solar 의 JSON 답을 확인해 돌려줍니다.

```python
def draft_reply(mail, direction):
    query = embed([search_text(mail, direction)], kind="query")[0]   # 메일 + 답장 방향을 질문 벡터로
    chunks = db.search_knowledge(query)                               # pgvector 코사인 거리로 참고 자료 찾기
    examples = db.search_sent_replies(query)                          # 비슷한 예전 답장(말투 예시)
    parts = [f"[원 메일]\n{mail_text(mail)}", f"[답장 방향]\n{direction}"]
    parts.append("[참고 자료]\n" + ("\n\n".join(f"(파일: {c['source']})\n{c['content']}" for c in chunks) or "없음"))
    if examples:
        parts.append("[예전 답장 예시]\n" + "\n\n".join(f"(답장 방향: {e['direction']})\n{e['body']}" for e in examples))
    data = ask_json(REPLY_PROMPT, "\n\n".join(parts), ...)            # Solar 호출, 답에서 JSON 만 꺼냄
    if data.get("관련") is not True:
        return {"초안": "", "자료": [], "예시 수": 0}                  # 관계없는 방향 → 화면이 "다시 입력" 안내
    used = [name for name in (data.get("쓴 자료") or []) if name in {c["source"] for c in chunks}]
    return {"초안": str(data.get("초안", "")).strip(), "자료": used, "예시 수": len(examples)}
```

시스템 프롬프트(`REPLY_PROMPT`)의 역할과 규칙:
- 역할: 원 메일, 답장 방향, 참고 자료, 예전 답장 예시를 받아 JSON(`관련`, `초안`, `쓴 자료`) 하나만 답하는 업무 메일 답장 도우미
- 답장 방향이 메일 답장과 관계없으면 `관련: false`, 초안은 빈 글
- 존댓말 5문장 이내, 금액·날짜·이름은 원 메일·답장 방향·참고 자료에 있는 것만 사용
- 예전 답장 예시는 말투와 구성만 참고하고 그 안의 사실은 가져오지 않음
- 실제로 쓴 자료 이름만 `쓴 자료`에 적음(화면은 검색된 자료 중 Solar 가 쓴 것만 표시)

분류(`classify`)도 같은 방식으로 JSON(`분류`, `우선순위`, `근거`, `요약`)을 받아, 정해 둔 값이 아니면 받지 않고 다음 확인 때 다시 분류합니다.

### 테스트 결과

`requirements.md` 의 테스트 입력 4개를 앱에 하나씩 넣고 확인할 점마다 예, 아니요를 적습니다.

| 번호 | 입력 | 확인할 점 | 결과(예, 아니요) |
|---|---|---|---|
| 1 | Gmail 에서 네이버로 A4 복사용지 200박스 견적 요청 메일(12월 10일까지 회신)을 보내고 버튼은 누르지 않음 | 2분 안에 목록에 보임 / 회신 필요 / 높음 / 요약에 12월 10일 / 읽지 않음 유지 | 예(55초) / 예 / 예 / 예 / 예 |
| 2 | 1번 메일 + 답장 방향 "12월 9일까지 견적서를 보내겠다고 회신", 참고 자료 2개(견적 회신 규칙, 답장 말투)를 넣은 상태에서 초안을 만들고 "임시보관함에 저장" | 존댓말 / 12월 9일 포함 / 금액 지어내지 않음 / 참고 자료 이름 표시 / 네이버 임시보관함에 Re: 제목·받는 사람이 원 보낸 사람인 초안 / 앱이 보내지 않음 / 메일함에서 직접 보낸 뒤 같은 스레드 | 예 / 예 / 예(금액은 견적서로 안내) / 예 / 예 / 예 / 확인 전(사람이 직접 보내야 함) |
| 3 | 메일을 고르지 않고, 또 메일만 고르고 답장 방향을 비운 채 "답장 초안 만들기" | 안내 문장 / Solar 호출 없음(터미널 로그) / 임시보관함 저장 없음 | 예 / 예 / 예 |
| 4 | 1번 메일 + 답장 방향 "김치찌개 레시피 알려줘" | "답장 방향을 다시 입력해 주세요" 안내 / 저장 버튼 비활성화 | 예 / 예 |

### 자가 채점

`requirements.md` 의 요구사항 체크리스트를 앱에서 직접 눌러 보고 항목마다 예, 아니요로 확인합니다.

- 요구사항 체크리스트 10개 중 10개가 예입니다(내 컴퓨터에서 확인, 12-07)
- 안 된 항목: 없음
- 남은 확인: 테스트 2의 "메일함에서 직접 보낸 답장이 원 메일과 같은 스레드로 묶이는가"는 사람이 임시보관함에서 직접 보내야 확인할 수 있어 아직 확인 전입니다. Railway 배포본은 서비스 변수(메일 계정, API 키, 로그인 비밀번호)를 넣은 뒤 다시 확인합니다

### AI 코드 리뷰로 고친 점

- 지적: 임시보관함 저장에 실패하면 IMAP 서버가 돌려준 원문(`{error}`)을 화면 안내에 그대로 붙여 보여 준다(app.py, "[JH] Railway 배포완료" 커밋 리뷰의 지적 3)
- 고친 점: 화면에는 "IMAP 설정과 앱 비밀번호를 확인합니다" 안내만 보이고, 서버 원문은 서버 로그(`[임시보관함 저장 실패]`)에만 남기도록 바꿨습니다. 화면에 예외 원문을 내보내는 다른 곳이 없는지도 확인했습니다
- 반영한 commit 메시지: [JH] 리뷰 반영: 임시보관함 저장 실패 안내에서 서버 원문 숨김
- 반영하지 않은 지적과 까닭
  - 지적 1(위젯을 만든 뒤 `draft_box` 값을 다시 읽으면 오류): Streamlit 은 위젯 값을 session_state 로 읽는 것은 허용하고 값을 바꾸는 것만 막습니다. 같은 코드로 초안 저장이 실제로 성공한 것을 확인해 고치지 않았습니다
  - 지적 2("답장 방향을 다시 입력해 주세요" 상태에서 저장 버튼이 막히지 않음): "답장 초안 만들기"를 누르면 먼저 이전 초안을 지우고, 저장 버튼은 초안이 있을 때만 켜집니다. 테스트 4에서 버튼이 비활성화된 것을 확인해 고치지 않았습니다

## 제출 전 확인

마친 항목은 `[ ]` 안에 알파벳 `v` 를 적어 `[v]` 로 바꿉니다.

- [v] `requirements.md` 에 기획 정리, 요구사항 체크리스트, 테스트 입력 4개를 적었습니다
- [v] 핵심 기능 2개가 앱에서 동작합니다
- [v] 테스트 입력 4개의 결과를 "테스트 결과"에 적었습니다
- [v] 요구사항 체크리스트로 자가 채점해 몇 개 중 몇 개가 예인지와 안 된 항목을 적었습니다
- [v] AI 코드 리뷰의 지적 하나 이상을 반영하고 "AI 코드 리뷰로 고친 점"에 적었습니다
- [v] 주요 기능, 시스템 구조, 핵심 AI 코드를 적었습니다
- [v] 아래 "프롬프트와 수정 이력" 표에 기록이 쌓였습니다
- [v] 저장소에 API 키가 없습니다

## 프롬프트와 수정 이력

Codex 가 파일을 바꿀 때마다 아래 표에 한 줄씩 더합니다(AGENTS.md 의 README 자동 기록 규칙).

| 날짜 | 받은 요청 | 바꾼 파일 | 바꾼 내용 |
|---|---|---|---|
| 2026-12-07 | Codex 대신 Claude 로 수업을 따라가도록 AGENTS.md 를 Claude 도 참조하게 해 달라 | CLAUDE.md(새 파일), README.md | CLAUDE.md 에서 @AGENTS.md 로 규칙을 불러오고, "Codex" 안내가 Claude 에도 적용된다고 적음 |
| 2026-12-07 | 네이버·Gmail 메일 연동 설정을 .env 변수로 두고 메일 작업을 클래스로 만들어 달라 | .env.example, mailer.py(새 파일), README.md | .env.example 에 MAIL_PROVIDER 와 NAVER_·GMAIL_ 계정, 앱 비밀번호, IMAP·SMTP 서버·포트 변수를 더하고, IMAP 읽기(읽음 처리 안 함)와 SMTP 답장(Re:, 스레드 묶기)을 하는 MailClient 클래스를 만듦 |
| 2026-12-07 | 네이버·Gmail 메일을 함께 읽고, 받은 계정(도메인)으로 답장하게 해 달라. MAIL_PROVIDER 로 한 계정만 고정되는 문제 | mailer.py, .env.example, README.md | MAIL_PROVIDER 를 없애고 채워 둔 계정을 모두 읽어 시간순으로 합치는 fetch_all, 받은 계정으로 답장하는 reply_from 을 더함. 메일마다 받은 계정을 기록하고 다른 계정으로는 답장하지 않게 막음 |
| 2026-12-07 | .env 값으로 Gmail↔네이버 답장 테스트 후 다음 작업(앱 화면)으로 넘어가기 | app.py, .claude/launch.json(새 파일), README.md | 실제 계정으로 양방향 발송·답장을 확인한 뒤 app.py 를 InboxPilot 화면으로 바꿈: 두 계정 메일 불러오기, Solar 분류·우선순위·근거·3줄 요약, 답장 방향으로 존댓말 초안, 관계없는 방향이면 안내와 보내기 비활성화, 확인 단계를 거쳐 받은 계정으로 답장 발송. 미리보기 실행 설정 추가 |
| 2026-12-07 | 감시 프로그램(B안), Railway Postgres+pgvector, 4자리 로그인으로 방향을 정하고 requirements.md 를 고친 뒤 진행 | requirements.md, .env.example, README.md | 기획·구조·체크리스트·테스트를 감시 프로그램(watcher.py), DB 저장, 참고 자료 RAG(knowledge/, ingest.py), 로그인 기준으로 고침. .env.example 에 LOGIN_PASSWORD, DATABASE_URL 변수 추가 |
| 2026-12-07 | 감시 프로그램, Railway Postgres(pgvector), 참고 자료 RAG, 4자리 로그인 구현 진행 | watcher.py, db.py, assistant.py, ingest.py, knowledge/견적_회신_규칙.md, knowledge/답장_말투.md(새 파일), app.py, mailer.py, solar.py, pyproject.toml, uv.lock, README.md | IMAP IDLE(안 되면 주기 확인)로 새 메일만 받아 inboxpilot 스키마에 저장·분류하는 감시 프로그램, 참고 자료와 예전 답장을 벡터로 찾아 초안에 넣는 RAG, 로그인과 DB 목록·30초 자동 갱신 화면, Upstage 임베딩 함수 추가. psycopg, imapclient 패키지 추가 |
| 2026-12-07 | 새 pgvector DB 로 표 만들기·자료 넣기·감시 프로그램·테스트 진행 | watcher.py, README.md | 네이버는 IDLE 을 지원하지 않고 접속을 오래 두면 서버가 끊어, IDLE 이 안 되는 계정은 확인할 때마다 접속하고 바로 나오도록 바꿈 |
| 2026-12-07 | 로그인 후 화면 테스트 2~4 진행 | README.md | 테스트 입력 4개 결과(모두 예)를 "테스트 결과" 표에 적음 |
| 2026-12-07 | 초안은 임시보관함에만 저장하는 방향으로 확정, README 제출 칸 채우기, Railway 1차 배포 | mailer.py, app.py, db.py, assistant.py, requirements.md, README.md, start.py(새 파일), railpack.json(새 파일) | 앱의 발송 기능을 받은 계정 임시보관함 저장(IMAP APPEND, \Draft)으로 바꾸고 requirements 7~9번과 테스트를 고침. 공개 배포에 맞춰 로그인 5번 실패 시 10분 잠금 추가. Railway 에 inboxpilot-web, inboxpilot-worker 서비스를 만들고 start.py 로 역할을 나눠 배포, README 주요 기능·구조·핵심 AI 코드·자가 채점 작성 |
| 2026-12-07 | AI 코드 리뷰 반영 | app.py, README.md | 임시보관함 저장 실패 안내에서 서버 원문을 빼고 서버 로그에만 남김(지적 3 반영). 지적 1, 2 는 코드와 실제 동작을 확인해 해당 없음으로 판단하고 까닭을 README 에 적음 |
| 2026-12-07 | 최종 방향 확정: 백엔드 자동 처리, Discord 우선, 분류 6종(규칙+LLM), 네이버·Gmail 여러 폴더 감시와 중복 방지, 대시보드에서 중요 발신자 관리 | requirements.md, README.md | 1차(제출본) 체크리스트·테스트는 그대로 두고 맨 아래에 2차 요구사항(분류 기준, 우선순위 점수, 분류별 생성물·알림, 수집 폴더와 중복 방지, 두 화면, 체크리스트 12개)을 더함 |
| 2026-12-07 | 2차 1단계: 네이버·Gmail 여러 폴더 감시와 중복 방지 | watcher.py, db.py, mailer.py, README.md | 네이버 INBOX·청구·결제·SNS·프로모션·카페·보낸편지함, Gmail INBOX·보낸편지함을 감시. 폴더별 마지막 번호(folder_sync), 계정+Message-ID 고유 기준, 폴더 이동은 폴더만 갱신, 받은/보낸 구분(both 포함), 보낸 메일은 분류 안 함. 받는 사람·참조·규칙용 머리글·첨부 이름·메일함 분류 표시(네이버 폴더, Gmail 카테고리) 저장, 예전 메일 정보 채우기, 시험용 --once 추가. Railway worker·web 재배포 |
| 2026-12-07 | 2차 2단계: 분류 엔진(규칙 먼저, LLM 은 필요할 때만, 우선순위 점수) | classifier.py(새 파일), rules.json(새 파일), assistant.py, db.py, mailer.py | 분류 6종(회신 필요/일정·요청/참고·공유/알림·결제/광고·프로모션/SNS·커뮤니티). 광고 머리말·메일함 분류 표시·SNS 도메인·대량 발송 머리글·자동 발송 주소·낱말 규칙으로 먼저 분류하고 못 정한 메일만 Solar 에 물음. 우선순위는 규칙 점수(기한 영업일 2일 이내 높음, 중요 발신자 +1, 참조만 −1, 보안·결제 실패 높음). 메일에 날짜 표현이 없으면 LLM 이 적은 기한을 버림. 판단 주체·적용 규칙·기한·요구 행동·설명 필요 여부 저장, 중요 발신자 표 추가, 제목 HTML 표기 정리. 받은 메일 전체를 새 엔진으로 다시 분류 |
| 2026-12-07 | 2차 3단계: 브리핑과 답장 초안 자동 생성 | assistant.py, db.py, watcher.py, app.py | 감시 프로그램이 분류 뒤 브리핑·초안을 자동으로 만듦. 회신 필요·일정·요청은 5~10줄 브리핑(설명이 더 필요하거나 첨부파일이 있으면 [발신자가 누구인지][어떤 내용인지][무엇을 요구하는지][내가 뭘 하면 좋을지] 네 칸), 참고·공유는 3줄 요약, 알림·결제는 한 줄, 광고·SNS 는 만들지 않음. 회신 필요는 항상, 일정·요청은 답장이 필요할 때만 참고 자료를 찾아 초안을 만들고 정하지 않은 금액·날짜는 [확인 필요]로 둠. 실패는 3번까지 다시 시도, 분류가 바뀌면 다시 만듦. Solar 답의 JSON 이 깨지면 한 번 더 물음. 화면에서 고른 메일의 브리핑과 자동 초안을 볼 수 있게 함 |
