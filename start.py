# Railway 시작 명령: 같은 코드로 화면(web)과 감시 프로그램(worker) 두 서비스를 띄웁니다.
# 서비스 변수 APP_ROLE 로 무엇을 띄울지 고릅니다.
#   APP_ROLE=web    → Streamlit 화면(app.py). Railway 가 주는 PORT 로 엽니다
#   APP_ROLE=worker → 감시 프로그램(watcher.py)
# 내 컴퓨터에서는 쓰지 않아도 됩니다(uv run streamlit run app.py, uv run python watcher.py).
import os
import sys

role = os.getenv("APP_ROLE", "web").strip().lower()

if role == "worker":
    os.execvp(sys.executable, [sys.executable, "watcher.py"])
elif role == "web":
    port = os.getenv("PORT", "8501")
    os.execvp(
        sys.executable,
        [
            sys.executable, "-m", "streamlit", "run", "app.py",
            "--server.port", port,
            "--server.address", "0.0.0.0",
            "--server.headless", "true",
            "--server.fileWatcherType", "none",
            "--browser.gatherUsageStats", "false",
        ],
    )
else:
    sys.exit(f"APP_ROLE 은 web 또는 worker 여야 합니다(지금 값: {role})")
