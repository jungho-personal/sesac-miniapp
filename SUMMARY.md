# InboxPilot 작업 요약 (AI 세션 인수인계용)

새 AI 세션은 이 파일을 먼저 읽고, 그다음 `AGENTS.md` → `requirements.md`(맨 아래 "2차 요구사항") 순서로 읽는다.
마지막 갱신: 2026-12-07 (2차 1~6단계 완료, 커밋 `bb17c27` 까지 push 됨)

---

## 1. 프로젝트 한 줄 요약

네이버·Gmail 메일을 백엔드가 계속 감시해 **수집 → 분류 → 우선순위 → 브리핑·답장 초안 생성**까지 자동으로 하고,
알림 대상 메일은 **Discord DM** 으로 알려 버튼·대화로 초안을 고치고 **받은 계정의 임시보관함에 저장**한다.
앱은 메일을 절대 보내지 않는다(발송은 사람이 메일함에서 직접). 웹은 대시보드와 이력 화면을 둔다.

- 출발점: SeSAC AI 과정 미니 앱 과제(수업은 Codex 기준, 이 저장소는 Claude 로 진행). 1차 제출본은 "Streamlit 에서 메일을 골라 초안 만들기" 였고, 2차에서 "모든 처리를 백엔드가 자동으로" 로 방향을 바꿨다
- 공개 URL: https://inboxpilot-web-production.up.railway.app (숫자 4자리 로그인)
- GitHub: `main` 브랜치 하나만 쓴다. 커밋 메시지는 `[JH] ...` 형식, 한국어

## 2. AI 가 반드시 지킬 규칙 (AGENTS.md 요약 + 작업 중 정해진 것)

- **작업 전에 `requirements.md` 를 읽는다.** "Codex" 라고 적힌 지시는 Claude 에도 똑같이 적용된다(`CLAUDE.md`)
- 실행은 `uv run streamlit run app.py`, 패키지는 `uv add`(pip 금지)
- Solar 호출은 `solar.py` 의 `chat` 을 쓴다(프롬프트·파라미터는 `assistant.py`)
- 답, 화면 글, 커밋 메시지는 **한국어**
- **하지 말 것**: `.env` 열기·고치기 / API 키·실명·연락처·메일 주소를 코드·README·화면 글·답에 적기 / `.github/` 수정 / 묻지 않고 파일 지우기 / `app.py` 의 "바꿀 자리" 주석 지우기
- **README 자동 기록**: 파일을 바꾸는 요청마다 `README.md` 맨 아래 "프롬프트와 수정 이력" 표에 한 줄(날짜 | 요청 요약 | 바꾼 파일 | 바꾼 내용)을 더한다. 앞 줄은 고치지 않는다. 다른 파일을 고친 뒤 README 에 기록만 한 것은 "바꾼 파일"에 README 를 적지 않는다(README 를 직접 고쳐 달라는 요청일 때만 적는다)
- 커밋·push 는 사용자가 요청할 때만 한다. 커밋 끝에 `Co-Authored-By` 줄을 단다
- 사용자는 단계마다 "커밋하고 다음 단계" 처럼 진행을 정한다. 단계가 끝나면 결과를 보고하고 다음 단계로 갈지 묻는다
- Railway 의 포트폴리오 서비스 `Postgres`, `kjh-web-prj` 는 **절대 건드리지 않는다**(같은 프로젝트 안에 있음)

## 3. 구조와 파일

```
[네이버 6개 폴더 · Gmail 2개 폴더]
   │ IMAP (Gmail: IDLE 즉시 / 네이버: 60초마다 다시 접속, 읽기 전용·BODY.PEEK → 읽음 처리 안 함)
   ▼
watcher.py ─ 수집(중복 방지) ─▶ db.py ─▶ PostgreSQL + pgvector (inboxpilot 스키마)
   ├ classifier.classify   규칙 먼저(rules.json) → 못 정하면 Solar 판단 → 우선순위 점수
   ├ assistant.generate    분류별 브리핑 + (필요하면) RAG 답장 초안
   └ discord_bot.run       알림 DM, 버튼, 대화(같은 worker 프로세스, DISCORD_BOT_TOKEN 있을 때)
app.py (1차 화면) · pages/1_대시보드.py · pages/2_이력.py  ← auth.py 로그인 공유
```

| 파일 | 역할 |
|---|---|
| `app.py` | 1차 제출 화면(받은편지함 목록, 답장 방향 → 초안, 임시보관함 저장, 브리핑·자동 초안 불러오기). "바꿀 자리" 주석 3곳 유지, `feature_1`·`feature_2` 는 과제 형식 |
| `pages/1_대시보드.py` | 일/주/월·계정 선택, 받은·보낸 수, 답하지 않은 회신 필요, 높음 수, LLM 비율, 분류별·날짜별 차트, 분류×우선순위 표, 판단 주체 표, 중요 발신자 추가·삭제 |
| `pages/2_이력.py` | 기간·계정·분류·검색 목록 → 한 줄 고르면 분류 근거·적용 규칙·브리핑·자동 초안·Discord 수정 초안·Discord 기록·임시보관함 저장본·실제 보낸 답장·원문 |
| `auth.py` | 4자리 로그인(`LOGIN_PASSWORD`), 5번 틀리면 10분 모든 접속 잠금. 세션 안에서는 화면을 옮겨도 유지 |
| `watcher.py` | 감시 프로그램. `WATCH_FOLDERS`, `sync_folder`, `analyze_pending` → `generate_pending`, `--once`(시험용 한 번 확인) |
| `classifier.py` | 신호 수집(`signals`), 규칙 분류(`rule_category`), 우선순위(`priority`), 전체(`classify`), LLM 기한 검증(날짜 표현 없으면 버림) |
| `rules.json` | 규칙 값(메일함 분류 표시 매핑, 광고 머리말, 자동 발송 주소, SNS 도메인, 보안·결제·공지·광고 낱말, 우선순위 기준). 고치면 재시작 없이 반영 |
| `assistant.py` | 프롬프트 전부(JUDGE / BRIEF·BRIEF_FORMATS / REPLY / CHAT / AUTO_DIRECTION), `judge_mail`, `generate`, `brief_mail`, `auto_draft`, `draft_reply`(RAG), `chat_about_mail`, `ask_json`(JSON 깨지면 한 번 더 물음) |
| `discord_bot.py` | 알림 루프(15초), 버튼(`ip:<행동>:<메일 id>` custom_id → 재시작해도 동작), DM 대화 처리, 분류 정정 시 우선순위 재계산·재생성 |
| `mailer.py` | IMAP 읽기·해석(`MailItem`, `dedup_key`), 답장 메일 만들기(Re:, In-Reply-To, References), 임시보관함 저장(IMAP APPEND `\Draft`). SMTP 발송 함수는 남아 있지만 앱은 쓰지 않음 |
| `db.py` | 스키마(`SCHEMA_SQL`, `init_db` 는 여러 번 불러도 안전한 마이그레이션) + 모든 읽기·쓰기 함수 |
| `solar.py` | `chat`(solar-mini-4-5), `embed`(Upstage embedding-query/passage, 4096차원) |
| `ingest.py`, `knowledge/` | 참고 자료 `.md` 를 문단 단위로 임베딩해 DB 에 넣음(바뀐 파일만) |
| `start.py`, `railpack.json` | Railway 시작 명령 `python start.py`, `APP_ROLE=web/worker` 로 역할 선택 |
| `.env.example` | 변수 이름만: `UPSTAGE_API_KEY`, `NAVER_*`, `GMAIL_*`(EMAIL, APP_PASSWORD, IMAP/SMTP 서버·포트·보안), `LOGIN_PASSWORD`, `DATABASE_URL`, `DISCORD_BOT_TOKEN`, `DISCORD_USER_ID` |

## 4. 데이터 (PostgreSQL `inboxpilot` 스키마)

- `mails`: 받은·보낸 메일 한 통 = 한 줄
  - 수집: provider, folder, direction(`received`/`sent`/`both`), uidvalidity, uid, **dedup_key**(Message-ID 소문자, 없으면 sha1 `nomid:`), message_id, references_, sender, sender_address, subject, received_at, body, to/cc_addresses, headers(규칙용 일부), attachments(이름), mailbox_labels(`naver:프로모션`, `gmail:promotions` 등)
  - 분류: category, priority, reason, summary, classified_by(`rule`/`llm`/`user`), rule_hits(적용 규칙 + 우선순위 계산 근거), deadline, requested_action, needs_detail, analyzed_at
  - 생성: briefing_kind(`detail`/`normal`/`summary`/`oneline`/`none`), briefing, auto_draft, auto_draft_direction, auto_draft_sources, generated_at, generate_tries(3번 실패하면 멈춤)
  - Discord: notify_status(`sent`/`none`/`old`/NULL=아직), notified_at, working_draft(대화로 고친 지금 초안)
  - 고유 인덱스 `(provider, dedup_key)`
- `folder_sync`(계정+폴더별 UIDVALIDITY·마지막 UID), `mail_sync`(1차 유물, folder_sync 로 옮겨짐)
- `knowledge`(자료 조각+임베딩), `sent_replies`(임시보관함에 저장한 답장+임베딩, 다음 초안의 예시), `important_senders`(주소 또는 @도메인), `discord_messages`(봇 메시지 → 메일 id), `discord_log`(draft_edit/save/reclassify/answer)
- 임베딩 4096차원이 pgvector 인덱스 한도를 넘어 **인덱스 없이** 전체 비교한다(데이터가 적어 문제없음)

## 5. 처리 규칙 (확정된 의사결정)

**분류 6종**: 사람이 보낸 메일 = 회신 필요 / 일정·요청 / 참고·공유, 자동 발송 = 알림·결제 / 광고·프로모션 / SNS·커뮤니티

**규칙 순서**(`classifier.rule_category`): 중요 발신자면 LLM 으로 → 제목 "(광고)" 류 → 메일함 분류 표시(보안 낱말이 있으면 제외) → SNS 도메인 → 대량 발송 머리글·자동 발송 주소·주소 없음·Gmail 업데이트 탭이면 낱말로 알림·결제/광고 결정 → 공지 낱말 → 나머지는 LLM

**우선순위**(LLM 이 아니라 점수): 자동 발송은 기본 낮음, 보안 알림·결제 실패는 높음 / 사람 메일은 기본 보통(참고·공유는 낮음), 기한이 영업일 2일 이내거나 지났으면 높음, 7일 이내면 보통 이상, 중요 발신자 +1, 참조(CC)로만 받으면 −1. LLM 이 적은 기한은 메일에 날짜 표현이 없으면 버린다(지어낸 기한 방지)

**브리핑·초안**(`assistant.generate`)
| 분류 | 브리핑 | 초안 | Discord 알림 |
|---|---|---|---|
| 회신 필요 | 5~10줄, (a) 설명이 더 필요하거나 (b) 첨부가 있으면 네 칸 [발신자가 누구인지][어떤 내용인지][무엇을 요구하는지][내가 뭘 하면 좋을지] | 항상 | 보냄 |
| 일정·요청 | 5~10줄, 마지막 줄 "할 일 / 기한" | LLM 이 필요하다고 하거나 본문에 회신·답장·알려 주세요 등이 있으면 | 보냄 |
| 참고·공유 | 3줄 요약(분류 때 요약 재사용) | 없음 | 안 보냄 |
| 알림·결제 | 한 줄(금액·기한) | 없음 | 높음만 보냄(한 줄을 알림에 붙임) |
| 광고·SNS | 없음 | 없음 | 안 보냄 |
- (c) 분류·우선순위로 네 칸을 정하는 것은 선택 사항이라 구현하지 않음
- 초안은 금액·날짜·이름을 지어내지 않고, 정하지 않은 값은 `[확인 필요]`. 브리핑에 들어간 메일 주소는 코드로 이름(없으면 "상대")으로 바꾼다
- 브리핑은 받은 시각·제목·분류 이름·메일 주소를 되풀이하지 않는다(알림에 따로 나옴)

**Discord**: 사용자 개인 계정 DM 하나(Slack·Teams 는 나중). `DISCORD_USER_ID` 한 사람에게만 응답. 봇 메시지에 Reply 하면 그 메일, 그냥 말하면 가장 최근에 이야기한 메일로 대화. Solar 가 말을 보고 초안 수정 / 저장 / 분류 변경 / 답변 중 하나를 고른다. 봇을 처음 켤 때 있던 메일은 `old` 로 표시해 알리지 않았다. 같은 메일을 여러 번 저장하면 임시보관함에 초안이 여러 통 쌓인다(메일함 메일을 지우는 일이라 자동 삭제하지 않기로 함)

**수집·중복 방지**: 네이버 `INBOX, 청구·결제, SNS, 프로모션, 카페, Sent Messages`, Gmail `INBOX, [Gmail]/보낸편지함`. 스팸·휴지통·임시보관함·내게쓴메일함·Gmail 전체보관함은 제외. Gmail 프로모션·소셜은 폴더가 아니라 INBOX 의 표시(X-GM-RAW `category:`)라 신호로만 쓴다. 폴더 이동은 폴더 정보만 고치고 다시 분류하지 않는다. 보낸 메일은 분류하지 않는다. 폴더를 처음 볼 때는 최근 10통만 가져왔다

**실제 보낸 답장 연결**(`db.REPLY_MATCH_SQL`): 같은 계정의 보낸 메일 중 In-Reply-To/References 에 원 Message-ID 가 있거나, 없으면 제목 "Re: 원 제목" + 받는 사람에 원 보낸 사람

## 6. 배포·실행 환경

- Railway 프로젝트 `perceptive-acceptance`
  - `inboxpilot-web`(APP_ROLE=web), `inboxpilot-worker`(APP_ROLE=worker, 감시+Discord 봇), `PG_Vector`(pgvector, `DATABASE_URL=${{PG_Vector.DATABASE_URL}}`)
  - 배포: `railway up --service inboxpilot-worker --detach`, `railway up --service inboxpilot-web --detach`(GitHub 자동 배포가 아니라 CLI 업로드). 변수를 바꾸면 Railway 가 알아서 다시 배포한다
  - 로그: `railway logs --service inboxpilot-worker`, 상태: `railway deployment list --service ...`
  - `railway.toml` 은 무시되어 지웠고 `railpack.json` 의 startCommand 를 쓴다
- 내 컴퓨터(Windows, PowerShell + Git Bash): DB 는 `railway connect PG_Vector --tunnel-only -P 54815` 터널로 접속(`.env` 의 DATABASE_URL 이 127.0.0.1:54815). SSH 키는 등록돼 있다
- **Discord 봇은 같은 토큰으로 한 곳에서만** 돌린다. 지금은 Railway worker 에서 돈다. 내 컴퓨터에서 `uv run python discord_bot.py` 로 시험하려면 Railway worker 의 봇과 겹쳐 답이 두 번 온다는 점에 주의
- 미리보기: `.claude/launch.json` 의 `inboxpilot`(포트 8501)

## 7. AI 작업 시 알아 둘 함정 (실제로 겪은 것)

- **Streamlit 페이지를 주소로 직접 열면(navigate) 세션이 새로 생겨 로그인이 풀린다.** 화면 이동은 왼쪽 메뉴 클릭으로, 코드 수정 반영은 페이지에서 `r` 키(다시 실행)로 한다. 로그인은 사용자에게 부탁한다(AI 가 비밀번호를 넣지 않음)
- 로그인 없이 화면 오류를 확인할 때는 `streamlit.testing.v1.AppTest` 로 `session_state["logged_in"]=True` 를 넣고 실행한다(스크립트 경로는 절대 경로)
- `pages/` 를 새로 만들면 Streamlit 서버를 다시 켜야 메뉴에 나온다
- DB 터널이 끊기면 예전 `ssh` 프로세스가 54815 포트를 잡고 있어 새 터널이 안 열린다 → 그 ssh 프로세스를 끄고 다시 연다
- Git Bash 에서 `python - <<EOF` 처럼 표준 입력으로 한글 코드를 넘기면 깨진다 → 파일 수정은 Edit 도구, 스크립트는 파일로 써서 실행
- Solar 는 JSON 을 가끔 깨뜨린다(괄호 누락) → `ask_json` 이 한 번 더 묻는다. 목록보다 글 하나가 덜 깨진다
- 네이버는 IMAP IDLE 이 없고 오래 붙잡은 접속을 끊는다 → 확인할 때마다 다시 접속
- 네이버 메일 화면은 받은·보낸 메일을 따로 보여 줘서 스레드가 안 묶인 것처럼 보이지만, 머리글은 바르고 Gmail 에서는 같은 스레드로 묶인다(6단계에서 확인, 고칠 것 없음)
- 시험 메일은 사용자 본인의 네이버 ↔ Gmail 계정끼리 주고받는다(제목에 `[InboxPilot 테스트 HHMMSS]`)

## 8. 진행 이력 (2차)

| 단계 | 내용 | 커밋 |
|---|---|---|
| 1 | 여러 폴더 감시와 중복 방지 | `97b5742` |
| 2 | 규칙 먼저·LLM 필요할 때만 분류 엔진, 우선순위 점수 | `3a68ae1` |
| 3 | 브리핑·답장 초안 자동 생성 | `db70208` |
| 4 | Discord 봇 알림·버튼·대화 | `52e8061` |
| 5 | 대시보드·이력 화면, 로그인 공유 | `03da11b` |
| 6 | 스레드 문제 확인(코드 수정 없음) | `bb17c27` |

시험 결과(12-07): 받은 메일 66통 중 규칙 57 · LLM 9 로 분류, 보낸 메일은 분류 안 됨. Discord 알림은 Gmail 기준 도착 후 약 20초. 대화 수정("유효기간 21일로")·임시보관함 저장·분류 정정 모두 동작

## 9. 남은 일과 열린 질문

- **다음 작업(예정)**: UI/UX, 출력물 디자인(Discord 메시지, 브리핑·초안 모양), 출력물 형태 수정
- README 의 "파일 안내", "주요 기능", "시스템 구조"는 아직 1차 기준이다(classifier, discord_bot, pages, auth 가 빠져 있음). 2차 내용으로 고쳐야 한다
- `requirements.md` 의 체크박스는 아직 모두 `[ ]` 다(1차는 완료됐지만 표시 안 함)
- 사용자 결정 대기
  - 내 다른 계정에서 온 메일을 참고·공유로 낮출지(시험을 내 계정끼리 해서 보류)
  - 알림·결제 한 줄 브리핑을 전부 만들지, 높음만 만들지(지금은 전부 → Solar 호출이 그만큼 늘어남)
- 대시보드의 보낸 메일 수는 감시 시작 뒤 수집한 것만 센다(처음엔 폴더별 최근 10통)
- 1차 화면(`app.py`)의 "분류 안 된 메일 지금 분류하기"는 브리핑·초안까지는 만들지 않는다(worker 가 만듦)
