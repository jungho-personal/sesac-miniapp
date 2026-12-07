# 감시 프로그램: 네이버·Gmail 받은편지함을 계속 지켜보다가 새 메일만 내려받아 DB 에 저장하고 Solar 로 분류합니다.
# 실행: uv run python watcher.py   (Railway 에서는 worker 서비스의 시작 명령)
# - 계정마다 하나씩 돌아갑니다. 서버가 IMAP IDLE 을 지원하면 새 메일이 오는 즉시 깨어나고,
#   지원하지 않으면 WATCH_POLL_SECONDS(기본 60초)마다 확인합니다
# - 계정별로 마지막으로 처리한 메일 번호(UID)를 DB 에 저장해 두고, 그 뒤의 메일만 내려받습니다
# - 메일함은 읽기 전용으로 열고 BODY.PEEK 로 가져오므로 읽음 처리되지 않습니다
import os
import threading
import time
from datetime import datetime, timezone

from dotenv import load_dotenv
from imapclient import IMAPClient

load_dotenv(".env")  # 내 컴퓨터에서는 .env, Railway 에서는 서비스 변수에서 읽습니다

import assistant  # noqa: E402
import db  # noqa: E402
import mailer  # noqa: E402

IDLE_SECONDS = 300  # IDLE 로 한 번에 기다리는 최대 시간. 끝나면 다시 확인하고 또 기다립니다
POLL_SECONDS = int(os.getenv("WATCH_POLL_SECONDS", "60"))  # IDLE 을 못 쓸 때 확인 간격
FIRST_SYNC_COUNT = 10  # 처음 켤 때(또는 메일함 번호 체계가 바뀌었을 때) 가져올 최근 메일 수
FETCH_BATCH = 20  # 한 번에 내려받을 메일 수

analyze_lock = threading.Lock()  # 두 계정이 같은 메일을 동시에 분류하지 않게 합니다


def log(provider, message):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [{provider}] {message}", flush=True)


def sync_new(client, provider):
    # 새 메일을 내려받아 저장하고, 저장한 수를 돌려줍니다
    info = client.select_folder("INBOX", readonly=True)
    uidvalidity = int(info[b"UIDVALIDITY"])
    state = db.get_sync(provider)
    if state is None or state["uidvalidity"] != uidvalidity:
        last_uid = 0
        uids = sorted(client.search("ALL"))[-FIRST_SYNC_COUNT:]
        log(provider, f"처음 동기화: 최근 메일 {len(uids)}통을 가져옵니다")
    else:
        last_uid = state["last_uid"]
        # "UID n:*" 는 새 메일이 없어도 마지막 메일 하나를 돌려주므로 last_uid 보다 큰 것만 남깁니다
        uids = sorted(uid for uid in client.search(["UID", f"{last_uid + 1}:*"]) if uid > last_uid)

    saved = 0
    for start in range(0, len(uids), FETCH_BATCH):
        batch = uids[start : start + FETCH_BATCH]
        response = client.fetch(batch, ["BODY.PEEK[]"])
        for uid in batch:
            raw = response.get(uid, {}).get(b"BODY[]")
            if not raw:
                continue
            item = mailer.parse_message(provider, uid, raw)
            received = datetime.fromtimestamp(item.received_ts, timezone.utc) if item.received_ts else None
            if db.save_mail(item, uidvalidity, received):
                saved += 1
                log(provider, f"새 메일 저장: {item.subject}")
        # 한 묶음씩 진행 상황을 저장해 두면 중간에 꺼져도 이어서 받습니다
        db.set_sync(provider, uidvalidity, max(batch))
    if state is None or state["uidvalidity"] != uidvalidity:
        db.set_sync(provider, uidvalidity, max(uids, default=0))
    return saved


def analyze_pending():
    # 아직 분류하지 않은 메일을 Solar 로 분류합니다. 실패한 메일은 다음 확인 때 다시 시도합니다
    with analyze_lock:
        for mail in db.unanalyzed_mails():
            try:
                db.save_analysis(mail["id"], assistant.classify(mail))
            except Exception as error:  # noqa: BLE001 - 한 통이 실패해도 나머지는 계속합니다
                log(mail["provider"], f"분류 실패(다음에 다시 시도): {mail['subject']} / {type(error).__name__}")


def watch(provider, stop):
    account = mailer.MailClient(provider)
    wait = 5
    announced = False
    while not stop.is_set():
        try:
            with IMAPClient(account.imap_server, port=account.imap_port, ssl=True, timeout=60) as client:
                client.login(account.address, account.password)
                can_idle = b"IDLE" in client.capabilities()
                if not announced or can_idle:
                    log(provider, "접속했습니다. " + ("IDLE 로 새 메일을 기다립니다" if can_idle else f"{POLL_SECONDS}초마다 접속해 확인합니다"))
                    announced = True
                wait = 5
                while not stop.is_set():
                    sync_new(client, provider)
                    analyze_pending()  # 새 메일과, 예전에 분류에 실패한 메일을 분류합니다
                    if not can_idle:
                        break  # 접속을 오래 붙잡아 두면 서버가 끊으므로, 확인할 때마다 접속하고 바로 나옵니다
                    client.idle()
                    client.idle_check(timeout=IDLE_SECONDS)
                    client.idle_done()
            if not can_idle:
                stop.wait(POLL_SECONDS)
        except Exception as error:  # noqa: BLE001 - 끊기면 잠시 뒤 다시 접속합니다
            log(provider, f"연결 오류, {wait}초 뒤 다시 접속합니다: {type(error).__name__}: {error}")
            stop.wait(wait)
            wait = min(wait * 2, 300)


def main():
    providers = mailer.configured_providers()
    if not providers:
        print("메일 계정 설정이 없습니다. .env.example 을 보고 NAVER_ 또는 GMAIL_ 값을 채웁니다.", flush=True)
        return
    db.init_db()
    stop = threading.Event()
    for provider in providers:
        threading.Thread(target=watch, args=(provider, stop), name=provider, daemon=True).start()
    print(f"감시 시작: {', '.join(providers)} (끝내려면 Ctrl+C)", flush=True)
    try:
        while not stop.wait(1):
            pass
    except KeyboardInterrupt:
        stop.set()
        print("감시를 끝냅니다.", flush=True)


if __name__ == "__main__":
    main()
