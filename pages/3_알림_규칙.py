# 알림 규칙: "이 보낸 사람·이런 제목은 Discord 로 알려 줘 / 알리지 마" 를 내가 정합니다.
# - ① 말로 적으면 Solar 가 저장 전에 한 번만 ② 칸(보낸 사람·제목 낱말·행동)으로 바꿔 채웁니다. 칸을 직접 채워도 됩니다
# - ③ 저장하기 전에 최근 30일 메일 중 어떤 메일이 걸리는지 보여 줍니다(DB 검색이라 Solar 를 부르지 않음)
# - 메일을 처리할 때는 규칙을 코드로 맞춰 보므로 Solar 토큰이 들지 않습니다(notify_rules.py)
# - 분류·우선순위는 바꾸지 않고 알림 여부만 바꿉니다. 새로 온 메일부터 적용됩니다
import psycopg
import streamlit as st
from dotenv import load_dotenv

import assistant
import db
import mailer
import notify_rules
from assistant import kst_text
from auth import login

load_dotenv(".env", override=True)
st.set_page_config(page_title="InboxPilot 알림 규칙", layout="wide")
st.title("알림 규칙")
login()

PREVIEW_DAYS = 30
ACTIONS = ["notify", "mute"]
ACTION_HELP = {"notify": "분류와 관계없이 Discord 로 알려 줍니다", "mute": "알림 대상이어도 Discord 로 알리지 않습니다"}
state = st.session_state
for key, value in (("rule_sender", ""), ("rule_subject", ""), ("rule_action", "notify"), ("rule_memo", "")):
    state.setdefault(key, value)

st.markdown(
    "받고 싶은데 오지 않는 메일, 오지만 필요 없는 메일을 내가 정합니다.  \n"
    ":gray[· 메일 분류는 그대로 두고 **Discord 알림만** 바꿉니다 · 규칙은 **새로 오는 메일부터** 적용됩니다 · "
    "받기와 끄기가 함께 걸리면 **받기**가 이깁니다 · 업무 시간 밖에 온 메일은 아침 정리로 모아 보냅니다]"
)

try:
    rules = db.list_notify_rules()
    recent = db.recent_received(PREVIEW_DAYS)
except (psycopg.Error, RuntimeError) as error:
    st.error(f"DB 에 연결하지 못했습니다. .env 의 DATABASE_URL 을 확인합니다. ({type(error).__name__})")
    st.stop()

st.subheader("새 규칙 만들기")

# ---------- ① 말로 적기 ----------
with st.container(border=True):
    st.markdown("**① 말로 적기** :gray[(선택)]")
    st.caption("한 문장으로 적고 [내 규칙으로 바꾸기]를 누르면 ② 칸이 채워집니다. 칸을 직접 채운다면 건너뜁니다.")
    with st.form("natural", border=False):
        sentence = st.text_area("말로 적기", label_visibility="collapsed", height=80,
                                placeholder="예) wallstreetenglish 메일은 다 알려 줘\n예) 네이버 웹툰 구매 내역 메일은 알리지 마")
        asked = st.form_submit_button("✨ 내 규칙으로 바꾸기", type="primary")
    if asked and sentence.strip():
        try:
            with st.spinner("문장을 규칙으로 바꾸는 중"):
                parsed = assistant.parse_rule(sentence)
            state.rule_sender, state.rule_subject = parsed["sender"], parsed["subject"]
            state.rule_action, state.rule_memo = parsed["action"], sentence.strip()
            st.success("② 칸을 채웠습니다. 맞는지 확인하고 ③ 에서 저장합니다." + (f"  \n{parsed['note']}" if parsed["note"] else ""))
        except Exception as error:  # noqa: BLE001 - Solar 가 못 바꾸면 이유를 보여 주고 칸은 직접 채우게 합니다
            st.warning(f"규칙으로 바꾸지 못했습니다. ② 칸을 직접 채워 주세요. ({error})")
    elif asked:
        st.warning("문장을 먼저 적어 주세요.")

# ---------- ② 규칙 확인·고치기 ----------
with st.container(border=True):
    st.markdown("**② 규칙 확인·고치기**")
    st.caption("둘 중 하나만 적어도 됩니다. 둘 다 적으면 둘 다 들어 있는 메일만 걸립니다. 대소문자는 가리지 않습니다.")
    a, b = st.columns(2)
    a.text_input("보낸 사람", key="rule_sender", placeholder="예) wallstreetenglish.com  /  네이버 웹툰",
                 help="보낸 메일 주소(도메인)나 보낸 사람 이름에 이 글자가 들어 있으면 걸립니다")
    b.text_input("제목 낱말", key="rule_subject", placeholder="예) 구매 내역  /  결제 실패",
                 help="메일 제목에 이 글자가 들어 있으면 걸립니다")
    st.radio("걸리면", ACTIONS, key="rule_action", horizontal=True,
             format_func=lambda a: f"{notify_rules.ACTION_NAMES[a]} — {ACTION_HELP[a]}")

# ---------- ③ 걸리는 메일 확인 → 저장 ----------
draft = {"sender": state.rule_sender, "subject": state.rule_subject, "action": state.rule_action}
with st.container(border=True):
    st.markdown("**③ 걸리는 메일 확인하고 저장**")
    if not (draft["sender"].strip() or draft["subject"].strip()):
        st.caption(f"② 에 보낸 사람이나 제목 낱말을 적으면 최근 {PREVIEW_DAYS}일 메일 중 걸리는 메일을 여기에 보여 줍니다.")
    else:
        hit = [m for m in recent if notify_rules.matches(draft, m)]
        st.markdown(f"{notify_rules.describe(draft)} → 최근 {PREVIEW_DAYS}일 메일 중 **{len(hit)}통**이 걸립니다.")
        if hit:
            st.dataframe(
                [{"받은 시각": kst_text(m["received_at"])[5:], "보낸 사람": mailer.display_sender(m["sender"], m["sender_address"]),
                  "제목": m["subject"], "분류": m["category"] or "분류 중", "우선순위": m["priority"] or "-"} for m in hit[:50]],
                width="stretch", hide_index=True, height=min(35 * (min(len(hit), 50) + 1) + 3, 280),
                column_config={"제목": st.column_config.TextColumn(width="large")},
            )
        else:
            st.caption("걸리는 메일이 없습니다. 실제 메일의 보낸 사람·제목 글자와 같은지 확인합니다(저장하면 앞으로 오는 메일에는 적용됩니다).")
        save, clear = st.columns([1, 6])
        if save.button("✅ 내 규칙에 저장", type="primary"):
            db.add_notify_rule(draft["sender"], draft["subject"], draft["action"], state.rule_memo)
            for key in ("rule_sender", "rule_subject", "rule_memo"):
                del state[key]
            st.toast("내 규칙에 저장했습니다. 새로 오는 메일부터 적용됩니다.", icon="✅")
            st.rerun()
        if clear.button("지우고 다시"):
            for key in ("rule_sender", "rule_subject", "rule_memo"):
                del state[key]
            st.rerun()

# ---------- 내 규칙 목록 ----------
st.divider()
st.subheader(f"내 규칙 ({len(rules)})")
if not rules:
    st.caption("아직 규칙이 없습니다. 위에서 만들거나, 이력 화면에서 메일을 고르고 '🔔 이 보낸 사람 알림 받기 / 🔕 끄기'를 눌러도 됩니다.")
else:
    st.caption(f"오른쪽 스위치로 잠시 끄거나 켤 수 있고, 지우면 되돌릴 수 없습니다. '최근 {PREVIEW_DAYS}일'은 그 규칙에 걸린 메일 수입니다.")
for rule in rules:
    with st.container(border=True):
        left, middle, right = st.columns([7, 1, 1], vertical_alignment="center")
        count = sum(notify_rules.matches(rule, m) for m in recent)
        left.markdown(f"{notify_rules.describe(rule)}  \n"
                      f":gray[{rule['memo'] or '직접 적음'} · 최근 {PREVIEW_DAYS}일 {count}통 · {kst_text(rule['created_at'])} 만듦]")
        enabled = middle.toggle("켜짐" if rule["enabled"] else "꺼짐", value=rule["enabled"], key=f"on_{rule['id']}")
        if enabled != rule["enabled"]:
            db.set_notify_rule_enabled(rule["id"], enabled)
            st.rerun()
        with right.popover("삭제", width="stretch"):
            st.write("이 규칙을 지웁니다. 되돌릴 수 없습니다.")
            if st.button("지우기", key=f"del_{rule['id']}", type="primary"):
                db.delete_notify_rule(rule["id"])
                st.rerun()
