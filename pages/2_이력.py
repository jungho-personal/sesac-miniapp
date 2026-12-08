# 이력: 메일마다 LLM·규칙이 만든 값(분류, 우선순위, 근거, 적용 규칙, 브리핑, 자동 초안)과
# Discord 에서 고친 내역, 임시보관함에 저장한 초안, 보낸편지함에서 찾은 실제 답장을 한 화면에 보여 줍니다.
import re
from datetime import datetime, time, timedelta

import psycopg
import streamlit as st
from dotenv import load_dotenv

import classifier
import db
import mailer
import notify_rules
from assistant import KST, kst_text
from auth import login

load_dotenv(".env", override=True)
st.set_page_config(page_title="InboxPilot 이력", layout="wide")
st.title("이력")
login()

JUDGE_NAMES = {"rule": "규칙", "llm": "LLM", "user": "직접 고침"}
KIND_NAMES = {"detail": "네 칸", "normal": "5~10줄", "summary": "3줄 요약", "oneline": "한 줄", "none": "만들지 않음"}
ACTION_NAMES = {"draft_edit": "초안 수정", "save": "임시보관함 저장", "reclassify": "분류 정정", "answer": "질문 답변"}
NOTIFY_NAMES = {"sent": "보냄", "none": "대상 아님", "old": "봇 이전 메일", "later": "아침 정리 대기", "digest": "아침 정리"}
PRIORITY_MARK = {"높음": "🔴", "보통": "🟡", "낮음": "⚪"}
MARKDOWN_CHARS = re.compile(r"([\\`*_{}\[\]<>#|~$])")


def show_text(text):
    # 브리핑·초안을 테두리 상자에 줄바꿈 그대로, 글자 크기는 본문과 같게 보여 줍니다(마크다운 기호는 그대로 보이게)
    with st.container(border=True):
        if text:
            st.markdown(MARKDOWN_CHARS.sub(r"\\\1", text).replace("\n", "  \n"))
        else:
            st.caption("없음")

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
    {"우선순위": f"{PRIORITY_MARK.get(r['priority'], '')} {r['priority'] or '-'}", "분류": r["category"] or "분류 중",
     "받은 시각": kst_text(r["received_at"])[5:], "보낸 사람": mailer.display_sender(r["sender"], r["sender_address"]),
     "제목": r["subject"], "Discord": NOTIFY_NAMES.get(r["notify_status"], "대기")
     + (" · 내 규칙" if r.get("notify_rule") else "")
     + (f" · {r['discord_actions']}번" if r["discord_actions"] else ""),
     "답장": "보냄" if r["replied"] else "-", "계정": mailer.PROVIDER_NAMES[r["provider"]],
     "판단": JUDGE_NAMES.get(r["classified_by"], "-")}
    for r in rows
]
event = st.dataframe(table, width="stretch", hide_index=True, on_select="rerun", selection_mode="single-row",
                     column_config={"제목": st.column_config.TextColumn(width="large")})
selected = event.selection.rows
if not selected:
    st.stop()

mail = db.get_mail(rows[selected[0]]["id"])
st.divider()
st.subheader(mail["subject"])
st.caption(f"{PRIORITY_MARK.get(mail['priority'], '')} {mail['priority'] or '-'} · {mail['category'] or '분류 중'} · "
           f"{mailer.PROVIDER_NAMES[mail['provider']]} · {kst_text(mail['received_at'])} · "
           f"보낸 사람 {mailer.display_sender(mail['sender'], mail['sender_address'])} · 폴더 {mail['folder']}")

# 이 메일의 보낸 주소로 내 알림 규칙을 바로 만듭니다(분류는 그대로, 새로 온 메일부터 적용)
address = (mail["sender_address"] or "").strip().lower()
if address:
    rule_on, rule_off, rule_note = st.columns([1, 1, 3], vertical_alignment="center")
    for column, action, label in ((rule_on, "notify", "🔔 이 보낸 사람 알림 받기"), (rule_off, "mute", "🔕 이 보낸 사람 알림 끄기")):
        if column.button(label, key=f"rule_{action}_{mail['id']}", width="stretch"):
            db.add_notify_rule(address, "", action, f"이력 화면에서 '{mail['subject'][:40]}' 메일로 만듦")
            st.toast(f"{notify_rules.ACTION_NAMES[action]} 규칙을 저장했습니다. 알림 규칙 화면에서 고칠 수 있습니다.", icon="✅")
    rule_note.caption("보낸 주소가 같은 메일에 새로 온 메일부터 적용됩니다. 제목 조건은 알림 규칙 화면에서 더합니다.")

logs = db.discord_history(mail["id"])
saved = db.saved_drafts(mail["id"])
replies = db.actual_replies(mail["id"])
tab_made, tab_why, tab_discord, tab_body = st.tabs(
    ["브리핑·초안", "분류 근거", f"Discord·저장 ({len(logs)})", "원문"])

with tab_made:
    left, right = st.columns(2)
    with left:
        st.markdown(f"**브리핑** · {KIND_NAMES.get(mail['briefing_kind'], '아직 없음')}")
        show_text(mail["briefing"])
        st.markdown("**자동 답장 초안**")
        show_text(mail["auto_draft"])
        if mail["working_draft"]:
            st.markdown("**Discord 에서 고친 지금 초안**")
            show_text(mail["working_draft"])
    with right:
        st.markdown("**실제로 보낸 답장**")
        if replies:
            for reply in replies:
                st.caption(f"{kst_text(reply['sent_at'])} · {reply['subject']}")
                show_text(reply["body"][:2000])
        else:
            st.caption("보낸편지함에서 이 메일에 대한 답장을 찾지 못했습니다.")

with tab_why:
    st.write(f"**{mail['category'] or '분류 중'}** · 우선순위 **{mail['priority'] or '-'}** · "
             f"판단: {JUDGE_NAMES.get(mail['classified_by'], '-')}")
    if mail["deadline"] or mail["requested_action"]:
        st.write(f"기한: {mail['deadline'] or '없음'} · 요구 행동: {mail['requested_action'] or '-'}")
    st.write(f"근거: {mail['reason'] or '-'}")
    if mail["notify_rule"]:
        st.write(f"Discord 알림: {NOTIFY_NAMES.get(mail['notify_status'], '대기')} ({mail['notify_rule']})")
    if mail["attachments"]:
        st.write("첨부파일: " + ", ".join(mail["attachments"]))
    if mail["rule_hits"]:
        st.markdown("**적용한 규칙과 우선순위 계산**")
        for hit in mail["rule_hits"]:
            st.write(f"- {hit}")

with tab_discord:
    if logs:
        st.dataframe(
            [{"시각": kst_text(l["created_at"]), "한 일": ACTION_NAMES.get(l["action"], l["action"]),
              "내가 한 말": l["user_text"], "전": l["before_text"], "후": l["after_text"]} for l in logs],
            width="stretch", hide_index=True,
        )
    else:
        st.caption("Discord 에서 한 일이 없습니다.")
    if saved:
        st.markdown(f"**임시보관함에 저장한 초안 {len(saved)}통**")
        account = mailer.PROVIDER_NAMES[mail["provider"]]
        if mailer.drafts_link(mail["provider"]):
            st.link_button(f"{account} 임시보관함 열기", mailer.drafts_link(mail["provider"]), icon="📬")
        for item in saved:
            with st.expander(f"{kst_text(item['sent_at'])} · {item['subject']}"):
                show_text(item["body"])

with tab_body:
    st.text(mail["body"][:5000])
