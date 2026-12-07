# 대시보드: 월/주/일 단위로 받은·보낸 메일 수, 분류별·우선순위별 분포, 아직 답하지 않은 회신 필요 메일,
# 규칙/LLM 처리 비율을 보여 주고, 중요 발신자를 추가·삭제합니다(다음 메일부터 우선순위에 반영).
from datetime import datetime, time, timedelta

import pandas as pd
import psycopg
import streamlit as st
from dotenv import load_dotenv

import classifier
import db
import mailer
from assistant import KST, kst_text
from auth import login

load_dotenv(".env", override=True)
st.set_page_config(page_title="InboxPilot 대시보드", layout="wide")
st.title("대시보드")
login()

UNITS = {"일": "day", "주": "week", "월": "month"}
JUDGE_NAMES = {"rule": "규칙", "llm": "LLM", "user": "직접 고침"}


def period(unit, day):
    # 기준 날짜가 들어 있는 하루/주(월~일)/달의 (시작, 끝, 이름). 한국 시각 기준
    if unit == "day":
        start, end, name = day, day + timedelta(days=1), f"{day:%Y-%m-%d}"
    elif unit == "week":
        start = day - timedelta(days=day.weekday())
        end, name = start + timedelta(days=7), f"{start:%m/%d}~{start + timedelta(days=6):%m/%d}"
    else:
        start = day.replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1)
        name = f"{start:%Y년 %m월}"
    as_time = lambda d: datetime.combine(d, time.min, tzinfo=KST)  # noqa: E731
    return as_time(start), as_time(end), name


accounts = mailer.configured_providers()
left, middle, right = st.columns([1, 1, 2])
unit = UNITS[left.radio("단위", list(UNITS), index=1, horizontal=True)]
day = middle.date_input("기준 날짜", value=datetime.now(KST).date(), format="YYYY-MM-DD")
shown = right.multiselect("계정", accounts, default=accounts, format_func=lambda p: mailer.PROVIDER_NAMES[p])
start, end, name = period(unit, day)

try:
    rows = db.mails_between(start, end, shown or accounts)
    senders = db.list_important_senders()
except (psycopg.Error, RuntimeError) as error:
    st.error(f"DB 에 연결하지 못했습니다. .env 의 DATABASE_URL 을 확인합니다. ({type(error).__name__})")
    st.stop()

received = [r for r in rows if r["direction"] != "sent"]
sent = [r for r in rows if r["direction"] != "received"]
need_reply = [r for r in received if r["category"] == "회신 필요"]
waiting = [r for r in need_reply if not r["replied"]]
judged = [r for r in received if r["classified_by"]]
llm_share = sum(r["classified_by"] == "llm" for r in judged) / len(judged) if judged else 0

st.subheader(f"{name} 요약")
tiles = st.columns(5)
tiles[0].metric("받은 메일", len(received))
tiles[1].metric("보낸 메일", len(sent))
tiles[2].metric("답하지 않은 회신 필요", len(waiting), help=f"회신 필요 {len(need_reply)}통 중 보낸편지함에서 답장을 찾지 못한 메일")
tiles[3].metric("우선순위 높음", sum(r["priority"] == "높음" for r in received))
tiles[4].metric("LLM 이 판단한 비율", f"{llm_share:.0%}", help="나머지는 규칙(또는 직접 고침)으로 정했습니다")

if not received and not sent:
    st.info("이 기간에는 메일이 없습니다. 단위나 기준 날짜를 바꿔 봅니다.")
else:
    chart_left, chart_right = st.columns(2)
    with chart_left:
        st.markdown("**분류별 받은 메일 수**")
        by_category = pd.DataFrame(
            {"메일 수": [sum(r["category"] == c for r in received) for c in classifier.CATEGORIES]},
            index=pd.Index(classifier.CATEGORIES, name="분류"),
        )
        st.bar_chart(by_category, horizontal=True, height=260, sort=False)
    with chart_right:
        if unit == "day":
            st.markdown("**시간대별 받은 메일 수**")
            # 글자 이름표는 차트가 순서를 섞으므로 숫자(시)·날짜 값을 그대로 축으로 씁니다
            index = pd.Index(range(24), name="시")
            counts = [sum(r["received_at"].astimezone(KST).hour == h for r in received) for h in range(24)]
        else:
            st.markdown("**날짜별 받은 메일 수**")
            days = [(start + timedelta(days=i)).date() for i in range((end - start).days)]
            index = pd.DatetimeIndex(days, name="날짜")
            counts = [sum(r["received_at"].astimezone(KST).date() == d for r in received) for d in days]
        st.bar_chart(pd.DataFrame({"메일 수": counts}, index=index), height=260)

    table_left, table_right = st.columns(2)
    with table_left:
        st.markdown("**분류 × 우선순위**")
        grid = pd.DataFrame(
            [[sum(r["category"] == c and r["priority"] == p for r in received) for p in reversed(classifier.PRIORITIES)]
             for c in classifier.CATEGORIES],
            index=classifier.CATEGORIES, columns=list(reversed(classifier.PRIORITIES)),
        )
        st.table(grid)
    with table_right:
        st.markdown("**누가 분류했는지**")
        by_judge = pd.DataFrame(
            {"메일 수": [sum(r["classified_by"] == k for r in received) for k in JUDGE_NAMES]},
            index=list(JUDGE_NAMES.values()),
        )
        st.table(by_judge)

    st.markdown("**답하지 않은 회신 필요 메일**")
    if waiting:
        st.dataframe(
            [{"받은 시각": kst_text(r["received_at"]), "계정": mailer.PROVIDER_NAMES[r["provider"]],
              "보낸 사람": r["sender"] or r["sender_address"], "제목": r["subject"], "우선순위": r["priority"],
              "기한": f"{r['deadline']:%m/%d}" if r["deadline"] else "-"} for r in waiting],
            width="stretch", hide_index=True,
        )
    else:
        st.caption("없습니다.")

# ---------- 중요 발신자 ----------
st.subheader("중요 발신자")
st.caption("여기 있는 주소(또는 @도메인)에서 온 메일은 규칙 대신 LLM 이 분류하고 우선순위가 한 단계 오릅니다. "
           "목록은 DB 에만 저장하고 저장소에는 올리지 않습니다.")
with st.form("add_sender", clear_on_submit=True):
    a, b, c = st.columns([2, 2, 1])
    pattern = a.text_input("메일 주소 또는 @도메인", placeholder="예: someone@company.com 또는 @company.com")
    memo = b.text_input("메모(선택)", placeholder="예: 주요 거래처")
    c.write("")
    if c.form_submit_button("추가", type="primary"):
        try:
            db.add_important_sender(pattern, memo)
            st.rerun()
        except ValueError as error:
            st.warning(str(error))
if senders:
    for sender in senders:
        a, b, c = st.columns([2, 2, 1])
        a.write(sender["pattern"])
        b.write(sender["memo"] or "-")
        if c.button("삭제", key=f"remove_{sender['pattern']}"):
            db.remove_important_sender(sender["pattern"])
            st.rerun()
else:
    st.caption("아직 없습니다.")
