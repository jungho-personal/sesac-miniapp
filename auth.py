# 모든 화면(app.py, pages/ 의 대시보드·이력)이 같이 쓰는 4자리 로그인입니다.
# 한 번 로그인하면 같은 브라우저 접속(session)에서는 다른 화면으로 옮겨도 다시 묻지 않습니다.
import hmac
import os
import time

import streamlit as st

LOGIN_MAX_FAILS = 5  # 이 횟수만큼 틀리면
LOGIN_LOCK_SECONDS = 600  # 이 시간(초) 동안 모든 접속의 로그인을 막습니다(4자리 비밀번호를 하나씩 대입해 보는 것을 막음)


@st.cache_resource(show_spinner=False)
def login_guard():
    # 모든 접속이 같이 쓰는 틀린 횟수 기록(앱이 다시 켜지면 초기화됩니다)
    return {"fails": 0, "locked_until": 0.0}


def login():
    # .env 의 LOGIN_PASSWORD(숫자 4자리)를 맞게 넣어야 화면이 열립니다
    expected = os.getenv("LOGIN_PASSWORD", "")
    if not expected:
        st.error("LOGIN_PASSWORD 가 없어 화면을 열 수 없습니다. .env(배포에서는 Railway 변수)에 숫자 4자리를 넣습니다.")
        st.stop()
    if st.session_state.get("logged_in"):
        return
    guard = login_guard()
    wait = int(guard["locked_until"] - time.time())
    if wait > 0:
        st.error(f"비밀번호를 여러 번 틀려 로그인을 잠시 막았습니다. {wait // 60 + 1}분 뒤 다시 시도합니다.")
        st.stop()
    with st.form("login"):
        password = st.text_input("비밀번호 4자리", type="password", max_chars=4)
        if st.form_submit_button("들어가기", type="primary"):
            if hmac.compare_digest(password, expected):
                guard["fails"] = 0
                st.session_state.logged_in = True
                st.rerun()
            guard["fails"] += 1
            if guard["fails"] >= LOGIN_MAX_FAILS:
                guard["fails"], guard["locked_until"] = 0, time.time() + LOGIN_LOCK_SECONDS
                print("[로그인] 비밀번호를 여러 번 틀려 로그인을 막았습니다", flush=True)
            st.error("비밀번호가 맞지 않습니다.")
    st.stop()
