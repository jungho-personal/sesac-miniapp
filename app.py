# 미니 앱: Streamlit 화면 하나에 Solar 호출을 이은 앱입니다.
# 실행: uv run streamlit run app.py
# "바꿀 자리" 주석 세 곳을 내 주제에 맞게 바꿉니다.
# InboxPilot 화면: 감시 프로그램(watcher.py)이 DB 에 저장한 메일 목록을 보여 주고,
# 참고 자료를 찾아 답장 초안을 쓴 뒤, 그 메일을 받은 계정의 임시보관함에 저장합니다(발송은 사람이 직접).
import imaplib
import os

import openai  # ChatUpstage 가 안에서 openai SDK 로 호출하므로, 호출 실패도 openai 오류로 옵니다
import psycopg
import requests
import streamlit as st
from imapclient.exceptions import IMAPClientError
from dotenv import load_dotenv

import assistant
from auth import login
import db
import mailer
from assistant import kst_text

# 바꿀 자리: SYSTEM_PROMPT 와 생성 파라미터
# 프롬프트와 생성 파라미터는 감시 프로그램과 같이 쓰므로 assistant.py 에 있습니다
# (JUDGE_PROMPT, REPLY_PROMPT 같은 프롬프트, 구조화 출력 스키마, MODEL, TEMPERATURE, MAX_TOKENS)
LIST_LIMIT = 50  # 목록에 보여 줄 최근 메일 수
REFRESH_SECONDS = 30  # 새 메일이 저장됐는지 확인하는 간격(초)

KEY_HELP = ".env 파일에 UPSTAGE_API_KEY=키 한 줄을 적고 저장합니다. 배포한 앱은 Streamlit Secrets 에 같은 이름으로 넣습니다."
RETRY_DIRECTION = "답장 방향을 다시 입력해 주세요"


# 바꿀 자리: 기능 함수 두 자리. 기능 1 은 예시입니다. 기능 2 는 같은 모양으로 이 아래에 만듭니다
def feature_1(mail):
    # 메일 한 통 → 분류, 우선순위, 판단 근거, 3줄 요약을 DB 에 저장(감시 프로그램이 못 한 메일을 다시 분류할 때)
    result = assistant.classify(mail)
    db.save_analysis(mail["id"], result)
    return result


def feature_2(mail, direction):
    # 메일 한 통과 답장 방향 → 참고 자료를 찾아 존댓말 답장 초안. 방향이 관계없으면 초안이 빈 글
    return assistant.draft_reply(mail, direction)


def error_text(error):
    # 호출 실패를 상태 코드별 한글 안내로 바꿉니다
    # 답장 초안은 ChatUpstage(openai 오류)와 임베딩 embed(requests 오류)를 함께 부르므로 둘 다 봅니다
    code = None
    if isinstance(error, openai.APIStatusError):
        code = error.status_code
    elif isinstance(error, requests.HTTPError):
        code = error.response.status_code
    if code is not None:
        if code == 401:
            return "키가 맞지 않습니다(401). .env 의 UPSTAGE_API_KEY 를 확인합니다. 배포한 앱은 Streamlit Secrets 를 확인합니다."
        if code == 403:
            return "이 키로는 호출할 수 없습니다(403). Upstage Console 에서 크레딧을 확인합니다."
        if code == 429:
            return "요청이 많아 잠시 막혔습니다(429). 잠시 뒤 다시 누릅니다."
        return f"Solar 가 답하지 못했습니다(상태 코드 {code}). 잠시 뒤 다시 누릅니다."
    return "Solar 에 연결하지 못했습니다. 인터넷 연결을 확인하고 다시 누릅니다."


def run_feature(feature, *inputs):
    # 키를 확인하고 기능 함수를 호출합니다. 실패하면 한글 안내를 보이고 None 을 돌려줍니다
    # inputs 에는 기능 함수에 넘길 입력이 차례로 들어갑니다(예: run_feature(feature_1, text))
    if not os.getenv("UPSTAGE_API_KEY"):
        st.warning("API 키가 없어 호출하지 않았습니다. " + KEY_HELP)
        return None
    try:
        with st.spinner("Solar 가 답을 쓰고 있습니다"):
            return feature(*inputs)
    except (KeyError, IndexError, ValueError, TypeError, AttributeError):  # 답이 예상과 다른 모양일 때
        st.error("Solar 가 예상과 다른 응답을 돌려줬습니다. 잠시 뒤 다시 누릅니다.")
    except (openai.APIError, requests.RequestException) as error:
        st.error(error_text(error))
    except psycopg.Error:
        st.error("DB 에 연결하지 못했습니다. .env 의 DATABASE_URL 을 확인합니다.")
    return None


@st.cache_resource(show_spinner=False)
def prepare_db():
    db.init_db()  # 표가 없으면 만듭니다(앱이 켜질 때 한 번)
    return True


@st.fragment(run_every=REFRESH_SECONDS)
def watch_new_mail():
    # 감시 프로그램이 새 메일을 저장하면 화면 전체를 다시 그립니다. 입력하던 글과 초안은 그대로 남습니다
    try:
        latest = db.latest_mail_id()
    except psycopg.Error:
        return
    if st.session_state.get("latest_id") != latest:
        st.session_state.latest_id = latest
        st.rerun(scope="app")


def mail_label(mail):
    account = mailer.PROVIDER_NAMES.get(mail["provider"], mail["provider"])
    return f"[{account}] {kst_text(mail['received_at'])} · {mail['sender']} · {mail['subject']}"


def clear_draft():
    for name in ("draft", "draft_for", "draft_direction", "draft_sources", "draft_examples",
                 "draft_box", "retry_direction"):
        st.session_state.pop(name, None)


load_dotenv(".env", override=True)  # 화면을 다시 그릴 때마다 .env 를 다시 읽습니다
state = st.session_state


def inbox_page():
    # 1차 제출 화면: 받은편지함 목록에서 메일을 골라 답장 방향을 적고 초안을 만들어 임시보관함에 저장합니다
    # 바꿀 자리: 화면 글(탭 제목, 제목, 설명, 입력 칸 이름, 버튼 글자, 안내 문장)
    st.title("직접 답장 쓰기")
    login()
    st.write("네이버·Gmail 에 새 메일이 오면 감시 프로그램이 분류해 저장합니다. 메일을 골라 답장 방향을 적으면 참고 자료를 찾아 답장 초안을 써서 임시보관함에 넣어 둡니다. 보내기는 메일함에서 직접 합니다.")
    if not os.getenv("UPSTAGE_API_KEY"):
        st.warning("API 키가 없습니다. " + KEY_HELP)
    try:
        prepare_db()
        accounts = mailer.configured_providers()
        rows = db.list_mails(LIST_LIMIT)
    except (psycopg.Error, RuntimeError) as error:
        st.error(f"DB 에 연결하지 못했습니다. .env 의 DATABASE_URL 을 확인합니다. ({type(error).__name__})")
        st.stop()
    state.setdefault("latest_id", max((row["id"] for row in rows), default=None))
    watch_new_mail()

    # ---------- 기능 1: 받은편지함 목록 ----------
    st.subheader("받은편지함")
    names = [mailer.PROVIDER_NAMES[name] for name in accounts]
    st.caption(f"연결한 계정: {', '.join(names) or '없음'} · {REFRESH_SECONDS}초마다 새 메일을 확인합니다. "
               "목록이 늘지 않으면 감시 프로그램(uv run python watcher.py)이 켜져 있는지 확인합니다.")

    shown = st.multiselect("볼 계정", options=accounts, default=accounts, format_func=lambda name: mailer.PROVIDER_NAMES[name])
    reply_only = st.toggle("회신 필요만 보기")
    visible = [row for row in rows if row["provider"] in shown and (not reply_only or row["category"] == "회신 필요")]

    if visible:
        table = [
            {
                "계정": mailer.PROVIDER_NAMES.get(row["provider"], row["provider"]),
                "받은 시각": kst_text(row["received_at"]),
                "보낸 사람": row["sender"],
                "제목": row["subject"],
                "분류": row["category"] or "분류 중",
                "우선순위": row["priority"] or "-",
                "판단 근거": row["reason"] or "-",
                "요약": "\n".join(row["summary"] or []) or "-",
            }
            for row in visible
        ]
        st.dataframe(table, width="stretch", hide_index=True)
    else:
        st.info("보여 줄 메일이 없습니다. 감시 프로그램이 켜져 있으면 새 메일이 오는 대로 여기에 나타납니다.")

    pending = [row for row in rows if row["analyzed_at"] is None]
    if pending and st.button(f"분류 안 된 메일 {len(pending)}통 지금 분류하기"):
        for row in pending:
            if run_feature(feature_1, row) is None:
                break
        st.rerun()

    # ---------- 기능 2: 답장 초안과 임시보관함 저장 ----------
    st.subheader("답장")
    mails_by_id = {row["id"]: row for row in visible}
    picked = st.selectbox(
        "답장할 메일",
        options=list(mails_by_id),
        index=None,
        format_func=lambda mail_id: mail_label(mails_by_id[mail_id]),
        placeholder="메일을 고릅니다",
        on_change=clear_draft,
    )
    if picked is not None:
        chosen = mails_by_id[picked]
        if chosen.get("briefing"):
            with st.expander("브리핑(감시 프로그램이 자동으로 만듦)", expanded=True):
                st.text(chosen["briefing"])
        if chosen.get("auto_draft") and st.button("자동 초안 불러오기"):
            clear_draft()
            state.draft, state.draft_for, state.draft_direction = chosen["auto_draft"], picked, chosen["auto_draft_direction"]
            state.draft_sources, state.draft_examples = chosen["auto_draft_sources"] or [], 0

    direction = st.text_input("답장 방향 한 줄", placeholder="예: 12월 9일까지 견적서를 보내겠다고 회신", on_change=clear_draft)

    if st.button("답장 초안 만들기"):
        clear_draft()
        if picked is None:
            st.info("답장할 메일을 먼저 고릅니다.")  # 빈 입력은 호출하지 않습니다
        elif not direction.strip():
            st.info("답장 방향이 비어 있습니다. 한 줄로 적은 뒤 다시 누릅니다.")
        else:
            result = run_feature(feature_2, mails_by_id[picked], direction.strip())
            if result is not None and not result["초안"]:
                state.retry_direction = True
            elif result:
                state.draft, state.draft_for, state.draft_direction = result["초안"], picked, direction.strip()
                state.draft_sources, state.draft_examples = result["자료"], result["예시 수"]

    if state.get("retry_direction"):
        st.warning(RETRY_DIRECTION)

    has_draft = bool(state.get("draft")) and state.get("draft_for") == picked and picked in mails_by_id
    if has_draft:
        mail = mails_by_id[picked]
        account = mailer.PROVIDER_NAMES[mail["provider"]]
        subject = mail["subject"] if mail["subject"].lower().startswith("re:") else "Re: " + mail["subject"]
        cc = mailer.reply_cc(mailer.item_from_row(mail))  # 전체 답장: 함께 받은 사람은 참조로
        st.caption(f"저장할 계정: {account} 임시보관함 · 받는 사람: {mail['sender_address']} · "
                   f"참조: {', '.join(cc) or '없음'} · 제목: {subject}")
        st.caption(f"참고한 자료: {', '.join(state.draft_sources) or '없음'} · 참고한 예전 답장: {state.draft_examples}통")
        st.text_area("답장 초안(고칠 수 있습니다)", value=state.draft, key="draft_box", height=200)

    # 앱은 메일을 보내지 않습니다. 받은 계정의 임시보관함에 저장만 하고, 발송은 사람이 메일함에서 직접 합니다
    if st.button("임시보관함에 저장", type="primary", disabled=not has_draft):
        mail = mails_by_id[picked]
        account = mailer.PROVIDER_NAMES[mail["provider"]]
        body = state.get("draft_box", state.draft).strip()
        if not body:
            st.info("초안이 비어 있어 저장하지 않았습니다.")
        else:
            try:
                with st.spinner("임시보관함에 저장하고 있습니다"):
                    folder, link = mailer.save_draft_info(mailer.item_from_row(mail), body)
            except (imaplib.IMAP4.error, IMAPClientError, OSError) as error:
                # 서버가 돌려준 원문은 화면에 보이지 않고 서버 로그에만 남깁니다(AI 코드 리뷰 반영)
                print(f"[임시보관함 저장 실패] {mail['provider']}: {type(error).__name__}: {error}", flush=True)
                st.error("임시보관함에 저장하지 못했습니다. .env(배포에서는 Railway 변수)의 IMAP 설정과 앱 비밀번호를 확인합니다.")
            else:
                try:
                    assistant.remember_reply(mail, state.draft_direction, body)
                except psycopg.Error:
                    st.warning("임시보관함에는 저장했지만 DB 에 기록하지 못했습니다.")
                clear_draft()
                state.flash = f"{account} 임시보관함({folder})에 저장했습니다. 메일함에서 확인하고 직접 보내 주세요."
                state.flash_link = (link, "Gmail 에서 이 초안 열기" if mail["provider"] == "gmail" else f"{account} 임시보관함 열기")
                st.rerun()

    if state.get("flash"):
        st.success(state.pop("flash"))
        link, label = state.pop("flash_link", ("", ""))
        if link:
            st.link_button(label, link, icon="📬")  # 새 탭으로 메일함 웹을 엽니다(자동으로 옮겨 가지는 않음)


# 화면 목록: 2차의 대시보드를 처음 화면으로 두고, 1차 제출 화면(inbox_page)은 맨 아래 "직접 답장 쓰기"로 둡니다
# st.navigation 을 쓰면 pages/ 폴더를 자동으로 읽지 않으므로 화면을 더하면 여기에도 적습니다
st.set_page_config(page_title="InboxPilot", page_icon="📬", layout="wide")
if not state.get("logged_in"):
    st.title("InboxPilot")
login()  # 로그인 전에는 메뉴도 보이지 않습니다
st.navigation([
    st.Page("pages/1_대시보드.py", title="대시보드", icon="📊", default=True),
    st.Page("pages/2_이력.py", title="이력", icon="🗂️"),
    st.Page("pages/3_알림_규칙.py", title="알림 규칙", icon="🔔"),
    st.Page(inbox_page, title="직접 답장 쓰기(1차)", icon="✍️", url_path="reply"),
]).run()
