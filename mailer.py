# 메일 계정(네이버, Gmail)에 IMAP 으로 접속해 받은편지함을 읽고, 답장을 임시보관함에 저장하거나 SMTP 로 보내는 클래스입니다.
# 앱은 답장을 직접 보내지 않고 임시보관함에만 저장합니다(save_draft_for). 발송은 사람이 메일함에서 직접 합니다.
# 계정 주소, 앱 비밀번호, 서버 주소와 포트는 모두 .env 에서 읽습니다. 변수 이름은 .env.example 에 있습니다.
# .env 에 채워 둔 계정은 모두 함께 읽고(fetch_all), 답장은 그 메일을 받은 계정으로 보냅니다(reply_from).
#   네이버로 받은 메일 → 네이버 계정으로 답장, Gmail 로 받은 메일 → Gmail 계정으로 답장
# 접속이나 로그인에 실패하면 imaplib.IMAP4.error, smtplib.SMTPException, OSError 가 그대로 올라갑니다.
import hashlib
import html
import imaplib
import os
import re
import smtplib
from dataclasses import dataclass, field
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from email.utils import formatdate, getaddresses, make_msgid, parseaddr, parsedate_to_datetime
from urllib.parse import quote

from imapclient import DRAFT, IMAPClient
from imapclient.imapclient import DRAFTS

# 계정 이름과 .env 변수 이름 앞부분을 잇습니다(예: naver → NAVER_EMAIL)
PROVIDERS = {"naver": "NAVER", "gmail": "GMAIL"}
PROVIDER_NAMES = {"naver": "네이버", "gmail": "Gmail"}
# 메일함 웹의 임시보관함 주소("메일함에서 열기" 링크). 네이버는 메일 한 통을 여는 주소 방식이 없어 임시보관함 폴더(folders/3)까지만 엽니다
DRAFTS_URLS = {"naver": "https://mail.naver.com/v2/folders/3", "gmail": "https://mail.google.com/mail/u/0/#drafts"}


# 표시 이름으로 치지 않는 값(이름 칸에 이런 글이 들어 있으면 이름이 없는 것으로 봅니다)
EMPTY_NAMES = {"", "null", "none", "nil", "undefined", "unknown", "이름없음", "이름 없음", "(이름없음)", "(이름 없음)"}


def display_sender(sender, address=""):
    # 화면·Discord 에 보일 보낸 사람: 표시 이름. 이름이 없으면 메일 주소의 아이디(@ 앞부분)
    name, parsed = parseaddr(sender or "")
    name = name.strip().strip('"').strip()
    if name.lower() in EMPTY_NAMES:
        name = ""
    if name and "@" not in name:
        return name
    if parsed and "@" not in parsed and parsed.strip().lower() not in EMPTY_NAMES:
        return parsed.strip()  # 주소 없이 이름만 적힌 경우
    for value in (parsed, address, name, sender):
        if value and "@" in value:
            return value.split("@", 1)[0].strip(' "<') or "-"  # 이름 없음 → 아이디
    return "-"

# 분류 규칙에 쓸 머리글(대량 발송 표시 등). 메일마다 이 머리글만 골라 저장합니다
RULE_HEADERS = ["In-Reply-To", "List-Unsubscribe", "List-Id", "Precedence", "Auto-Submitted", "X-Mailer", "Reply-To", "Return-Path"]


@dataclass
class MailItem:
    # 받은편지함에서 읽어 온 메일 한 통
    provider: str  # 이 메일을 받은 계정(naver 또는 gmail). 답장도 이 계정으로 보냅니다
    uid: str
    sender: str  # 보낸 사람 표시 이름과 주소(예: 홍길동 <a@b.com>)
    sender_address: str  # 답장을 보낼 주소
    subject: str
    received_at: str  # 받은 시각(예: 2026-12-07 14:30)
    body: str  # 본문 글
    message_id: str  # 같은 스레드로 묶을 때 쓰는 원 메일의 Message-ID
    references: str
    received_ts: float = 0.0  # 두 계정 메일을 시간순으로 섞을 때 쓰는 값
    to: list = field(default_factory=list)  # 받는 사람 주소 목록
    cc: list = field(default_factory=list)  # 참조 주소 목록
    headers: dict = field(default_factory=dict)  # 분류 규칙에 쓸 머리글(RULE_HEADERS)
    attachments: list = field(default_factory=list)  # 첨부파일 이름 목록

    @property
    def dedup_key(self):
        # 같은 메일인지 가리는 값. Message-ID 가 있으면 그것을, 없으면 보낸 사람·날짜·제목으로 만듭니다
        # 메일을 다른 폴더로 옮기면 폴더 안 번호(UID)는 바뀌지만 이 값은 그대로입니다
        return dedup_key(self.message_id, self.sender, self.received_ts, self.subject)

    @property
    def key(self):
        # 두 계정의 uid 가 겹칠 수 있어 계정 이름을 붙인 고유 값
        return f"{self.provider}:{self.uid}"


class MailClient:
    def __init__(self, provider):
        # provider 는 naver 또는 gmail 입니다
        self.provider = provider.strip().lower()
        if self.provider not in PROVIDERS:
            raise ValueError(f"메일 계정은 naver 또는 gmail 이어야 합니다(지금 값: {self.provider})")
        self.prefix = PROVIDERS[self.provider]
        self.address = self._env("EMAIL")
        self.password = self._env("APP_PASSWORD")
        self.imap_server = self._env("IMAP_SERVER")
        self.imap_port = int(self._env("IMAP_PORT") or 993)
        self.smtp_server = self._env("SMTP_SERVER")
        self.smtp_port = int(self._env("SMTP_PORT") or 465)
        self.smtp_security = (self._env("SMTP_SECURITY") or "ssl").lower()  # ssl 또는 starttls

    def _env(self, name):
        return os.getenv(f"{self.prefix}_{name}", "").strip()

    def missing_settings(self):
        # .env 에 비어 있는 변수 이름 목록. 비어 있지 않으면 접속하지 않습니다
        names = ["EMAIL", "APP_PASSWORD", "IMAP_SERVER", "SMTP_SERVER"]
        return [f"{self.prefix}_{name}" for name in names if not self._env(name)]

    # ---------- 받은편지함 읽기(IMAP) ----------

    def fetch_recent(self, count=10):
        # 받은편지함 최근 메일 count 통을 최신순으로 돌려줍니다
        # 읽기 전용으로 열고 BODY.PEEK 로 가져오므로 메일함에서 읽음 처리되지 않습니다
        with imaplib.IMAP4_SSL(self.imap_server, self.imap_port) as imap:
            imap.login(self.address, self.password)
            imap.select("INBOX", readonly=True)
            _, data = imap.uid("search", None, "ALL")
            uids = data[0].split()[-count:]
            items = []
            for uid in reversed(uids):
                _, parts = imap.uid("fetch", uid, "(BODY.PEEK[])")
                raw = next((part[1] for part in parts if isinstance(part, tuple)), None)
                if raw:
                    items.append(self._parse(uid.decode(), raw))
            return items

    def _parse(self, uid, raw):
        msg = message_from_bytes(raw)
        sender = _decode(msg.get("From", ""))
        try:
            received = parsedate_to_datetime(msg.get("Date")).astimezone()
            received_at, received_ts = received.strftime("%Y-%m-%d %H:%M"), received.timestamp()
        except (TypeError, ValueError):
            received_at, received_ts = "", 0.0
        return MailItem(
            provider=self.provider,
            uid=uid,
            sender=sender,
            sender_address=parseaddr(sender)[1],
            subject=html.unescape(_decode(msg.get("Subject", ""))),  # 네이버 카페 제목의 &#...; 같은 표기를 풉니다
            received_at=received_at,
            body=_body_text(msg),
            message_id=_one_line(msg.get("Message-ID", "")),
            references=_one_line(msg.get("References", "")),
            received_ts=received_ts,
            to=_addresses(msg.get_all("To", [])),
            cc=_addresses(msg.get_all("Cc", [])),
            headers={name: _decode(msg.get(name)) for name in RULE_HEADERS if msg.get(name)},
            attachments=_attachment_names(msg),
        )

    # ---------- 보내기(SMTP) ----------

    def send(self, to, subject, body, in_reply_to="", references=""):
        # 글 메일 한 통을 보냅니다. in_reply_to 를 주면 원 메일과 같은 스레드로 묶입니다
        msg = self._message(to, subject, body, in_reply_to, references)
        self._deliver(msg)
        return msg

    def _message(self, to, subject, body, in_reply_to="", references="", cc=None):
        msg = EmailMessage()
        msg["From"] = self.address
        msg["To"] = to
        if cc:
            msg["Cc"] = ", ".join(cc)
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=self.address.split("@")[-1] or None)
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = f"{references} {in_reply_to}".strip()
        msg.set_content(body)
        return msg

    def reply_message(self, original, body):
        # 원 메일(MailItem)의 보낸 사람에게 가는 "Re: 제목" 답장 메일을 만듭니다(같은 스레드로 묶이는 머리글 포함)
        # 전체 답장: 원 메일을 함께 받은 다른 사람(받는 사람·참조)은 참조(Cc)에 넣습니다(reply_cc)
        if original.provider != self.provider:
            raise ValueError(
                f"{PROVIDER_NAMES[original.provider]}로 받은 메일은 {PROVIDER_NAMES[original.provider]} 계정으로만 답장합니다"
            )
        subject = original.subject
        if not subject.lower().startswith("re:"):
            subject = "Re: " + subject
        return self._message(original.sender_address, subject, body, original.message_id, original.references,
                             cc=reply_cc(original))

    def reply(self, original, body):
        # 답장을 SMTP 로 바로 보냅니다(앱 화면에서는 쓰지 않습니다)
        msg = self.reply_message(original, body)
        self._deliver(msg)
        return msg

    def save_draft(self, original, body):
        # 답장을 이 계정의 임시보관함에 저장하고 (폴더 이름, 초안의 Message-ID)를 돌려줍니다. 메일은 보내지 않습니다
        msg = self.reply_message(original, body)
        with IMAPClient(self.imap_server, port=self.imap_port, ssl=True, timeout=60) as client:
            client.login(self.address, self.password)
            folder = client.find_special_folder(DRAFTS) or self._env("DRAFTS_FOLDER") or "Drafts"
            client.append(folder, msg.as_bytes(), flags=[DRAFT])
        return folder, msg["Message-ID"]

    def _deliver(self, msg):
        if self.smtp_security == "starttls":
            # Gmail 방식: 587 포트로 연결한 뒤 TLS 로 암호화합니다
            with smtplib.SMTP(self.smtp_server, self.smtp_port) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.ehlo()
                smtp.login(self.address, self.password)
                smtp.send_message(msg)
        else:
            # 네이버 방식: 465 포트로 처음부터 SSL 로 연결합니다
            with smtplib.SMTP_SSL(self.smtp_server, self.smtp_port) as smtp:
                smtp.login(self.address, self.password)
                smtp.send_message(msg)


def configured_providers():
    # .env 에 계정 주소, 앱 비밀번호, 서버 주소가 모두 채워진 계정 목록(예: ["naver", "gmail"])
    return [name for name in PROVIDERS if not MailClient(name).missing_settings()]


def fetch_all(count=10):
    # 채워 둔 계정마다 최근 메일 count 통을 읽어 받은 시각 최신순으로 합칩니다
    # 한 계정이 실패해도 다른 계정 메일은 돌려줍니다. 돌려주는 값: (메일 목록, {계정: 오류})
    items, errors = [], {}
    for name in configured_providers():
        try:
            items.extend(MailClient(name).fetch_recent(count))
        except (imaplib.IMAP4.error, OSError) as error:
            errors[name] = error
    items.sort(key=lambda item: item.received_ts, reverse=True)
    return items, errors


def reply_from(original, body):
    # 원 메일을 받은 계정으로 답장을 바로 보냅니다(앱 화면에서는 쓰지 않습니다)
    return MailClient(original.provider).reply(original, body)


def save_draft_for(original, body):
    # 원 메일을 받은 계정의 임시보관함에 답장 초안을 저장하고 폴더 이름을 돌려줍니다. 보내는 것은 사람이 메일함에서 직접 합니다
    return save_draft_info(original, body)[0]


def save_draft_info(original, body):
    # save_draft_for 와 같고, (폴더 이름, 메일함에서 그 초안을 여는 링크)를 돌려줍니다
    folder, message_id = MailClient(original.provider).save_draft(original, body)
    return folder, drafts_link(original.provider, message_id)


def drafts_link(provider, message_id=""):
    # 메일함 웹에서 임시보관함을 여는 주소. Gmail 은 Message-ID 를 주면 그 초안 한 통만 찾는 검색 주소
    # (u/0 은 브라우저에 처음 로그인한 구글 계정입니다. 계정이 여러 개면 다른 계정이 열릴 수 있습니다)
    if provider == "gmail" and message_id:
        return "https://mail.google.com/mail/u/0/#search/" + quote(f"rfc822msgid:{message_id.strip().strip('<>')}", safe="")
    return DRAFTS_URLS.get(provider, "")


def parse_message(provider, uid, raw):
    # 메일 원문(bytes)을 MailItem 으로 바꿉니다. 감시 프로그램이 씁니다
    return MailClient(provider)._parse(str(uid), raw)


def item_from_row(row):
    # DB 에 저장한 메일 한 줄(dict)을 답장에 쓸 MailItem 으로 바꿉니다
    received = row.get("received_at")
    return MailItem(
        provider=row["provider"],
        uid=str(row["uid"]),
        sender=row["sender"],
        sender_address=row["sender_address"],
        subject=row["subject"],
        received_at=received.astimezone().strftime("%Y-%m-%d %H:%M") if received else "",
        body=row["body"],
        message_id=row["message_id"],
        references=row["references_"],
        received_ts=received.timestamp() if received else 0.0,
        to=list(row.get("to_addresses") or []),
        cc=list(row.get("cc_addresses") or []),
    )


def my_addresses():
    # .env 에 적은 내 계정 주소들(소문자). 전체 답장의 참조에서 나를 빼는 데 씁니다
    return {MailClient(name).address.lower() for name in PROVIDERS if MailClient(name).address}


def reply_cc(original):
    # 전체 답장의 참조: 원 메일의 받는 사람 + 참조 − 나(내 모든 계정) − 원 메일을 보낸 사람. 순서는 원 메일 그대로, 중복 없음
    skip = my_addresses() | {(original.sender_address or "").lower()}
    result = []
    for address in list(original.to or []) + list(original.cc or []):
        address = (address or "").strip().lower()
        if address and "@" in address and address not in skip and address not in result:
            result.append(address)
    return result


def dedup_key(message_id, sender, received_ts, subject):
    message_id = (message_id or "").strip().strip("<>").strip().lower()
    if message_id:
        return message_id
    seed = f"{sender}|{int(received_ts or 0)}|{subject}"
    return "nomid:" + hashlib.sha1(seed.encode("utf-8")).hexdigest()


def _addresses(values):
    return [address.lower() for _, address in getaddresses([_decode(v) for v in values]) if address]


def _attachment_names(msg: Message):
    names = []
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        filename = part.get_filename()
        if filename or part.get_content_disposition() == "attachment":
            names.append(_decode(filename or "(이름 없는 첨부)"))
    return names


def _decode(value):
    # =?UTF-8?B?...?= 처럼 인코딩된 머리글을 한글로 풉니다
    try:
        return _one_line(str(make_header(decode_header(value or ""))))
    except (UnicodeDecodeError, LookupError):
        return _one_line(value or "")


def _one_line(value):
    return " ".join(str(value).split())


def _body_text(msg: Message):
    # 본문 글을 꺼냅니다. 일반 글(text/plain)을 먼저 쓰고, 없으면 HTML 에서 태그를 걷어 냅니다
    plain, html = "", ""
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_maintype() == "multipart" or part.get_filename():
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if part.get_content_type() == "text/plain" and not plain:
            plain = text
        elif part.get_content_type() == "text/html" and not html:
            html = text
    if plain.strip():
        return plain.strip()
    text = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"&nbsp;", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()
