# 이력: 메일마다 LLM·규칙이 만든 값(분류, 우선순위, 근거, 적용 규칙, 브리핑, 자동 초안)과
# Discord 에서 고친 내역, 임시보관함에 저장한 초안, 보낸편지함에서 찾은 실제 답장을 한 화면에 보여 줍니다.
from datetime import datetime, time, timedelta

import psycopg
import streamlit as st
from dotenv import load_dotenv

import classifier
import db
import mailer
from assistant import KST, kst_text
from auth import login

load_dotenv(".env", override=True)
st.set_page_config(page_title="InboxPilot 이력", layout="wide")
st.title("이력")
login()

JUDGE_NAMES = {"rule": "규칙", "llm": "LLM", "user": "직접 고침"}
KIND_NAMES = {"detail": "네 칸", "normal": "5~10줄", "summary": "3줄 요약", "oneline": "한 줄", "none": "만들지 않음"}
ACTION_NAMES = {"draft_edit": "초안 수정", "save": "임시보관함 저장", "reclassify": "분류 정정", "answer": "질문 답변"}
NOTIFY_NAMES = {"sent": "보냄", "none": "대상 아님", "old": "봇 이전 메일"}

accounts = mailer.configured_providers()
today = datetime.now(KST).date()
a, b, c, d = st.columns([2, 2, 2, 2])
picked_days = a.date_input("기간", value=(today - timedelta(days=6), today), format="YYYY-MM-DD")
shown = b.multiselect("계정", accounts, default=accounts, format_func=lambda p: mailer.PROVIDER_NAMES[p])
categories = c.multiselect("분류", classifier.CATEGORIES, placeholder="전체")
keyword = d.text_input("검색(제목, 보낸 사람)")
if not isinstance(picked_days, tuple) or len(picked_days) != 2:
    st.info("기간의 끝 날짜까지 고릅니다.")
    st.stop()
start = datetime.combine(picked_days[0], time.min, tzinfo=KST)
end = datetime.combine(picked_days[1] + timedelta(days=1), time.min, tzinfo=KST)

try:
    rows = db.history_mails(start, end, shown or accounts, categories, keyword)
except (psycopg.Error, RuntimeError) as error:
    st.error(f"DB 에 연결하지 못했습니다. .env 의 DATABASE_URL 을 확인합니다. ({type(error).__name__})")
    st.stop()

st.caption(f"받은 메일 {len(rows)}통 · 줄을 누르면 아래에 자세한 내용이 나옵니다.")
table = [
    {"받은 시각": kst_text(r["received_at"]), "계정": mailer.PROVIDER_NAMES[r["provider"]],
     "보낸 사람": r["sender"] or r["sender_address"], "제목": r["subject"], "분류": r["category"] or "분류 중",
     "우선순위": r["priority"] or "-", "판단": JUDGE_NAMES.get(r["classified_by"], "-"),
     "Discord 알림": NOTIFY_NAMES.get(r["notify_status"], "대기"), "Discord 에서 한 일": r["discord_actions"],
     "답장": "보냄" if r["replied"] else "-"}
    for r in rows
]
event = st.dataframe(table, width="stretch", hide_index=True, on_select="rerun", selection_mode="single-row")
selected = event.selection.rows
if not selected:
    st.stop()

mail = db.get_mail(rows[selected[0]]["id"])
st.divider()
st.subheader(mail["subject"])
st.caption(f"{mailer.PROVIDER_NAMES[mail['provider']]} · {kst_text(mail['received_at'])} · "
           f"보낸 사람 {mail['sender'] or mail['sender_address']} · 폴더 {mail['folder']}")

left, right = st.columns(2)
with left:
    st.markdown("#### 분류와 우선순위")
    st.write(f"**{mail['category'] or '분류 중'}** · 우선순위 **{mail['priority'] or '-'}** · "
             f"판단: {JUDGE_NAMES.get(mail['classified_by'], '-')}")
    if mail["deadline"] or mail["requested_action"]:
        st.write(f"기한: {mail['deadline'] or '없음'} · 요구 행동: {mail['requested_action'] or '-'}")
    st.write(f"근거: {mail['reason'] or '-'}")
    if mail["rule_hits"]:
        with st.expander("적용한 규칙과 우선순위 계산"):
            for hit in mail["rule_hits"]:
                st.write(f"- {hit}")
    if mail["attachments"]:
        st.write("첨부파일: " + ", ".join(mail["attachments"]))
with right:
    st.markdown(f"#### 브리핑 ({KIND_NAMES.get(mail['briefing_kind'], '아직 없음')})")
    st.text(mail["briefing"] or "없음")

drafts_left, drafts_right = st.columns(2)
with drafts_left:
    st.markdown("#### 자동 답장 초안")
    st.text(mail["auto_draft"] or "없음")
    if mail["working_draft"]:
        st.markdown("#### Discord 에서 고친 지금 초안")
        st.text(mail["working_draft"])
with drafts_right:
    st.markdown("#### 실제로 보낸 답장")
    replies = db.actual_replies(mail["id"])
    if replies:
        for reply in replies:
            st.caption(f"{kst_text(reply['sent_at'])} · {reply['subject']}")
            st.text(reply["body"][:2000])
    else:
        st.caption("보낸편지함에서 이 메일에 대한 답장을 찾지 못했습니다.")

st.markdown("#### Discord 에서 한 일")
logs = db.discord_history(mail["id"])
if logs:
    st.dataframe(
        [{"시각": kst_text(l["created_at"]), "한 일": ACTION_NAMES.get(l["action"], l["action"]), "내가 한 말": l["user_text"],
          "전": l["before_text"], "후": l["after_text"]} for l in logs],
        width="stretch", hide_index=True,
    )
else:
    st.caption("없습니다.")

saved = db.saved_drafts(mail["id"])
if saved:
    st.markdown("#### 임시보관함에 저장한 초안")
    for item in saved:
        with st.expander(f"{kst_text(item['sent_at'])} · {item['subject']}"):
            st.text(item["body"])

with st.expander("원문 보기"):
    st.text(mail["body"][:5000])
