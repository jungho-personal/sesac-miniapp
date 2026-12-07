# 감시 프로그램: 네이버·Gmail 의 여러 폴더를 지켜보다가 새 메일만 내려받아 DB 에 저장하고, 분류한 뒤 브리핑·답장 초안까지 만듭니다.
# 실행: uv run python watcher.py          (Railway 에서는 worker 서비스, APP_ROLE=worker)
#       uv run python watcher.py --once   (모든 폴더를 한 번만 확인하고 끝냅니다. 시험용)
# - 감시 폴더는 WATCH_FOLDERS 에 있습니다. 스팸, 휴지통, 임시보관함, 내게쓴메일함, Gmail 전체보관함은 받지 않습니다
# - 폴더마다 마지막으로 처리한 메일 번호(UID)를 DB 에 저장해 두고, 그 뒤의 메일만 내려받습니다
# - 같은 메일은 계정 + Message-ID 로 한 번만 저장합니다. 다른 폴더로 옮겨지면 폴더 정보만 고치고 다시 분류하지 않습니다
# - 보낸편지함 메일은 저장만 하고 분류하지 않습니다(대시보드의 보낸 메일 수, 실제 보낸 답장 확인용)
# - 서버가 IMAP IDLE 을 지원하면(Gmail) 받은편지함에 새 메일이 오는 즉시 깨어나고,
#   지원하지 않으면(네이버) WATCH_POLL_SECONDS(기본 60초)마다 접속해 모든 폴더를 확인합니다
# - 메일함은 읽기 전용으로 열고 BODY.PEEK 로 가져오므로 읽음 처리되지 않습니다
import os
import sys
import threading
import time
from datetime import datetime, timezone

from dotenv import load_dotenv
from imapclient import IMAPClient
from imapclient.imapclient import SENT

load_dotenv(".env")  # 내 컴퓨터에서는 .env, Railway 에서는 서비스 변수에서 읽습니다

import assistant  # noqa: E402
import db  # noqa: E402
import discord_bot  # noqa: E402
import mailer  # noqa: E402

SENT_FOLDER = "<보낸편지함>"  # 실제 이름은 서버가 알려 주는 \Sent 폴더로 바꿔 씁니다
# 계정별 감시 폴더와 받은/보낸 구분. 네이버는 메일을 자동 분류 폴더로 "옮기므로" 각 폴더를 따로 봅니다.
# Gmail 의 프로모션·소셜은 폴더가 아니라 받은편지함 안의 표시라서 INBOX 하나로 받고 표시만 읽습니다
WATCH_FOLDERS = {
    "naver": [("INBOX", "received"), ("청구·결제", "received"), ("SNS", "received"),
              ("프로모션", "received"), ("카페", "received"), (SENT_FOLDER, "sent")],
    "gmail": [("INBOX", "received"), (SENT_FOLDER, "sent")],
}
GMAIL_CATEGORIES = ["promotions", "social", "updates", "forums"]  # Gmail 이 받은편지함 메일에 붙이는 분류

IDLE_SECONDS = 300  # IDLE 로 한 번에 기다리는 최대 시간. 끝나면 모든 폴더를 다시 확인하고 또 기다립니다
POLL_SECONDS = int(os.getenv("WATCH_POLL_SECONDS", "60"))  # IDLE 을 못 쓸 때 확인 간격
FIRST_SYNC_COUNT = 10  # 폴더를 처음 볼 때(또는 메일함 번호 체계가 바뀌었을 때) 가져올 최근 메일 수
FETCH_BATCH = 20  # 한 번에 내려받을 메일 수

analyze_lock = threading.Lock()  # 두 계정이 같은 메일을 동시에 분류하지 않게 합니다


def log(provider, message):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [{provider}] {message}", flush=True)


def resolve_folders(client, provider):
    # 감시할 폴더의 실제 이름 목록. 서버에 없는 폴더는 건너뜁니다
    existing = {name for _, _, name in client.list_folders()}
    sent = client.find_special_folder(SENT)
    folders = []
    for name, direction in WATCH_FOLDERS[provider]:
        real = sent if name == SENT_FOLDER else name
        if real and real in existing:
            folders.append((real, direction))
        else:
            log(provider, f"폴더가 없어 건너뜁니다: {name}")
    return folders


def gmail_labels(client, uids):
    # Gmail 받은편지함 메일마다 붙은 분류(프로모션, 소셜 등)를 {uid: [분류]} 로 돌려줍니다
    labels = {uid: [] for uid in uids}
    if not uids:
        return labels
    span = f"{min(uids)}:{max(uids)}"
    for category in GMAIL_CATEGORIES:
        for uid in client.search(["UID", span, "X-GM-RAW", f"category:{category}"]):
            if uid in labels:
                labels[uid].append(f"gmail:{category}")
    return labels


def folder_labels(provider, folder, direction):
    # 네이버 자동 분류 폴더 이름을 분류 규칙 신호로 남깁니다(예: naver:프로모션)
    if direction == "received" and folder != "INBOX":
        return [f"{provider}:{folder}"]
    return []


def sync_folder(client, provider, folder, direction):
    # 한 폴더의 새 메일을 내려받아 저장하고 (새로 저장한 수, 폴더만 옮긴 수)를 돌려줍니다
    info = client.select_folder(folder, readonly=True)
    uidvalidity = int(info[b"UIDVALIDITY"])
    state = db.get_folder_sync(provider, folder)
    first = state is None or state["uidvalidity"] != uidvalidity
    if first:
        last_uid = 0
        uids = sorted(client.search("ALL"))[-FIRST_SYNC_COUNT:]
        log(provider, f"[{folder}] 처음 동기화: 최근 메일 {len(uids)}통을 확인합니다")
    else:
        last_uid = state["last_uid"]
        # "UID n:*" 는 새 메일이 없어도 마지막 메일 하나를 돌려주므로 last_uid 보다 큰 것만 남깁니다
        uids = sorted(uid for uid in client.search(["UID", f"{last_uid + 1}:*"]) if uid > last_uid)

    extra = gmail_labels(client, uids) if provider == "gmail" and folder == "INBOX" else {}
    saved = moved = 0
    for start in range(0, len(uids), FETCH_BATCH):
        batch = uids[start : start + FETCH_BATCH]
        response = client.fetch(batch, ["BODY.PEEK[]"])
        for uid in batch:
            raw = response.get(uid, {}).get(b"BODY[]")
            if not raw:
                continue
            item = mailer.parse_message(provider, uid, raw)
            received = datetime.fromtimestamp(item.received_ts, timezone.utc) if item.received_ts else None
            labels = folder_labels(provider, folder, direction) + extra.get(uid, [])
            status, _ = db.save_mail(item, folder, direction, uidvalidity, received, labels)
            if status == "new":
                saved += 1
                log(provider, f"[{folder}] 새 메일 저장: {item.subject}")
            elif status == "moved":
                moved += 1
                log(provider, f"[{folder}] 폴더 이동만 기록(다시 분류 안 함): {item.subject}")
        # 한 묶음씩 진행 상황을 저장해 두면 중간에 꺼져도 이어서 받습니다
        db.set_folder_sync(provider, folder, uidvalidity, max(batch))
    if first:
        db.set_folder_sync(provider, folder, uidvalidity, max(uids, default=0))
    return saved, moved


def backfill_details(client, provider):
    # 1차에 저장해 받는 사람·머리글·첨부 정보가 없는 메일을 한 번 채웁니다
    rows = db.mails_missing_details(provider)
    if not rows:
        return
    log(provider, f"예전 메일 {len(rows)}통의 받는 사람·머리글·첨부 정보를 채웁니다")
    by_folder = {}
    for row in rows:
        by_folder.setdefault(row["folder"], []).append(row)
    for folder, items in by_folder.items():
        info = client.select_folder(folder, readonly=True)
        uidvalidity = int(info[b"UIDVALIDITY"])
        targets = {row["uid"]: row["id"] for row in items if row["uidvalidity"] == uidvalidity}
        if not targets:
            continue
        response = client.fetch(list(targets), ["BODY.PEEK[]"])
        extra = gmail_labels(client, sorted(targets)) if provider == "gmail" and folder == "INBOX" else {}
        for uid, mail_id in targets.items():
            raw = response.get(uid, {}).get(b"BODY[]")
            if raw:
                item = mailer.parse_message(provider, uid, raw)
                db.fill_details(mail_id, item, folder_labels(provider, folder, "received") + extra.get(uid, []))


def analyze_pending():
    # 아직 분류하지 않은 받은 메일을 Solar 로 분류합니다. 실패한 메일은 다음 확인 때 다시 시도합니다
    with analyze_lock:
        for mail in db.unanalyzed_mails():
            try:
                db.save_analysis(mail["id"], assistant.classify(mail))
            except Exception as error:  # noqa: BLE001 - 한 통이 실패해도 나머지는 계속합니다
                log(mail["provider"], f"분류 실패(다음에 다시 시도): {mail['subject']} / {type(error).__name__}")
        generate_pending()


def generate_pending():
    # 분류가 끝난 메일의 브리핑과 답장 초안을 만듭니다. 실패하면 다음 확인 때 다시 시도합니다(3번까지)
    for mail in db.ungenerated_mails():
        try:
            result = assistant.generate(mail)
            db.save_generated(mail["id"], result)
            if result["형식"] != "none":
                made = "브리핑" + (" + 답장 초안" if result["초안"] else "")
                log(mail["provider"], f"{made} 만듦({mail['category']}, {result['형식']}): {mail['subject']}")
        except Exception as error:  # noqa: BLE001 - 한 통이 실패해도 나머지는 계속합니다
            db.mark_generate_failed(mail["id"])
            log(mail["provider"], f"브리핑·초안 실패(다시 시도): {mail['subject']} / {type(error).__name__}: {error}")


def run_cycle(client, provider, folders):
    # 모든 감시 폴더를 한 번 확인하고 새 메일을 분류합니다
    for folder, direction in folders:
        sync_folder(client, provider, folder, direction)
    analyze_pending()


def connect(account):
    client = IMAPClient(account.imap_server, port=account.imap_port, ssl=True, timeout=60)
    client.login(account.address, account.password)
    return client


def watch(provider, stop):
    account = mailer.MailClient(provider)
    wait = 5
    announced = backfilled = False
    while not stop.is_set():
        try:
            with connect(account) as client:
                can_idle = b"IDLE" in client.capabilities()
                folders = resolve_folders(client, provider)
                if not announced:
                    how = "받은편지함은 IDLE 로 기다리고" if can_idle else f"{POLL_SECONDS}초마다 접속해"
                    log(provider, f"접속했습니다. {how} 폴더 {len(folders)}개를 확인합니다: {', '.join(f for f, _ in folders)}")
                    announced = True
                if not backfilled:
                    backfill_details(client, provider)
                    backfilled = True
                wait = 5
                while not stop.is_set():
                    run_cycle(client, provider, folders)
                    if not can_idle:
                        break  # 접속을 오래 붙잡아 두면 서버가 끊으므로, 확인할 때마다 접속하고 바로 나옵니다
                    client.select_folder("INBOX", readonly=True)
                    client.idle()
                    client.idle_check(timeout=IDLE_SECONDS)
                    client.idle_done()
            if not can_idle:
                stop.wait(POLL_SECONDS)
        except Exception as error:  # noqa: BLE001 - 끊기면 잠시 뒤 다시 접속합니다
            log(provider, f"연결 오류, {wait}초 뒤 다시 접속합니다: {type(error).__name__}: {error}")
            stop.wait(wait)
            wait = min(wait * 2, 300)


def run_once(providers):
    # 모든 계정의 모든 감시 폴더를 한 번만 확인하고 끝냅니다(시험용)
    for provider in providers:
        with connect(mailer.MailClient(provider)) as client:
            folders = resolve_folders(client, provider)
            log(provider, f"폴더 {len(folders)}개 확인: {', '.join(f for f, _ in folders)}")
            backfill_details(client, provider)
            run_cycle(client, provider, folders)
    log("전체", "한 번 확인을 마쳤습니다")


def main():
    providers = mailer.configured_providers()
    if not providers:
        print("메일 계정 설정이 없습니다. .env.example 을 보고 NAVER_ 또는 GMAIL_ 값을 채웁니다.", flush=True)
        return
    db.init_db()
    if "--once" in sys.argv:
        run_once(providers)
        return
    stop = threading.Event()
    for provider in providers:
        threading.Thread(target=watch, args=(provider, stop), name=provider, daemon=True).start()
    print(f"감시 시작: {', '.join(providers)} (끝내려면 Ctrl+C)", flush=True)
    if discord_bot.settings()[0]:
        discord_bot.run()  # Discord 봇 설정이 있으면 이 자리에서 봇을 돌립니다(끝날 때까지 여기서 기다림)
        stop.set()
        return
    try:
        while not stop.wait(1):
            pass
    except KeyboardInterrupt:
        stop.set()
        print("감시를 끝냅니다.", flush=True)


if __name__ == "__main__":
    main()
