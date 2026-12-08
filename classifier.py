# 메일 분류 엔진: 규칙을 먼저 쓰고, 규칙으로 결론이 안 나거나 사람이 보낸 메일만 LLM(Solar)에 묻습니다.
# 우선순위는 LLM 이 아니라 아래 점수 규칙으로 정합니다(기한, 중요 발신자, 참조 여부, 보안·결제 실패).
# 규칙 목록은 rules.json 에 있습니다. 파일을 고치면 다음 메일부터 바로 반영됩니다.
#
# 분류 6종
#   사람이 보낸 메일: 회신 필요 / 일정·요청 / 참고·공유   (주로 LLM)
#   자동 발송 메일:   알림·결제 / 광고·프로모션 / SNS·커뮤니티 (주로 규칙)
import html
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import db
import mailer

PERSON_CATEGORIES = ["회신 필요", "일정·요청", "참고·공유"]
AUTO_CATEGORIES = ["알림·결제", "광고·프로모션", "SNS·커뮤니티"]
CATEGORIES = PERSON_CATEGORIES + AUTO_CATEGORIES
PRIORITIES = ["낮음", "보통", "높음"]  # 점수 0, 1, 2
KST = timezone(timedelta(hours=9))
RULES_PATH = Path(__file__).parent / "rules.json"
_rules_cache = {"mtime": None, "rules": {}}


def rules():
    # rules.json 을 읽습니다. 파일이 바뀌었으면 다시 읽습니다
    mtime = RULES_PATH.stat().st_mtime
    if _rules_cache["mtime"] != mtime:
        _rules_cache["rules"] = json.loads(RULES_PATH.read_text(encoding="utf-8"))
        _rules_cache["mtime"] = mtime
    return _rules_cache["rules"]


def _found(text, words):
    return [word for word in words if word.lower() in text]


def signals(mail):
    # 규칙에 쓸 신호를 모읍니다. mail 은 DB 의 메일 한 줄(dict)입니다
    r = rules()
    subject = html.unescape(mail.get("subject") or "")
    subject_l = subject.lower()
    address = (mail.get("sender_address") or "").lower()
    local, _, domain = address.partition("@")
    headers = {k.lower(): str(v).lower() for k, v in (mail.get("headers") or {}).items()}
    labels = mail.get("mailbox_labels") or []
    to = [a.lower() for a in (mail.get("to_addresses") or [])]
    cc = [a.lower() for a in (mail.get("cc_addresses") or [])]
    me = mailer.MailClient(mail["provider"]).address.lower() if mail.get("provider") in mailer.PROVIDERS else ""

    bulk = []
    if "list-unsubscribe" in headers:
        bulk.append("수신 거부 머리글(List-Unsubscribe)")
    if "list-id" in headers:
        bulk.append("메일링 목록 머리글(List-Id)")
    if headers.get("precedence") in r["bulk_precedence_values"]:
        bulk.append(f"대량 발송 표시(Precedence: {headers['precedence']})")
    if headers.get("auto-submitted", "no") != "no":
        bulk.append("자동 발송 표시(Auto-Submitted)")

    automated_sender = next((p for p in r["automated_sender_patterns"] if p in local), None) if local else None
    return {
        "subject": subject,
        "address": address,
        "domain": domain,
        "labels": labels,
        "bulk": bulk,
        "automated_sender": automated_sender,
        "no_address": not address,
        "ad_prefix": next((p for p in r["ad_subject_prefixes"] if subject.strip().lower().startswith(p.lower())), None),
        "sns_domain": next((d for d in r["sns_domains"] if domain == d or domain.endswith("." + d)), None),
        "security": _found(subject_l, r["security_keywords"]),
        "payment_failure": _found(subject_l, r["payment_failure_keywords"]),
        "payment": _found(subject_l, r["payment_keywords"]),
        "notice": _found(subject_l, r["notice_keywords"]),
        "promo": _found(subject_l, r["promo_keywords"]),
        # 답장·후속 조치를 바라는 낱말은 제목과 본문에서 모두 찾습니다(영업·제안 메일은 제목이 밋밋한 경우가 많음)
        "reply_request": _found(f"{subject_l}\n{(mail.get('body') or '').lower()}", r["reply_request_keywords"]["words"]),
        "important": db.match_important_sender(address),
        "cc_only": bool(me) and me not in to and me in cc,
        "attachments": mail.get("attachments") or [],
    }


def rule_category(sig):
    # 규칙으로 분류할 수 있으면 (분류, [적용한 규칙]) 을, 아니면 (None, [이유]) 를 돌려줍니다
    r = rules()
    if sig["important"]:
        return None, [f"중요 발신자({sig['important']}) → LLM 판단"]
    if sig["ad_prefix"]:
        return "광고·프로모션", [f"제목이 \"{sig['ad_prefix']}\"로 시작"]
    for label in sig["labels"]:
        category = r["label_categories"].get(label)
        if category and not (sig["security"] and category != "알림·결제"):
            return category, [f"메일함 분류 표시 {label}"]
    if sig["sns_domain"]:
        return "SNS·커뮤니티", [f"SNS 도메인 {sig['sns_domain']}"]

    automated = []
    if sig["bulk"]:
        automated += sig["bulk"]
    if sig["automated_sender"]:
        automated.append(f"자동 발송 주소({sig['automated_sender']})")
    if sig["no_address"]:
        automated.append("보낸 사람 주소 없음")
    if "gmail:updates" in sig["labels"]:
        automated.append("Gmail 업데이트 탭")
    if automated:
        if sig["security"]:
            return "알림·결제", automated + [f"보안 낱말({', '.join(sig['security'])})"]
        if sig["payment_failure"] or sig["payment"]:
            return "알림·결제", automated + [f"결제 낱말({', '.join(sig['payment_failure'] + sig['payment'])})"]
        if sig["notice"]:
            return "알림·결제", automated + [f"공지 낱말({', '.join(sig['notice'])})"]
        if sig["promo"]:
            return "광고·프로모션", automated + [f"광고 낱말({', '.join(sig['promo'])})"]
        if sig["reply_request"] and not any("List-Unsubscribe" in b for b in sig["bulk"]):
            # 자동 발송 표시만 있고 정할 낱말이 없는데 답장·후속 조치를 바라는 글이면 사람이 보낸 메일일 수 있어 LLM 에 묻습니다
            return None, automated + [f"답장·후속 조치 낱말({', '.join(sig['reply_request'][:5])}) → LLM 판단"]
        if "gmail:updates" in sig["labels"]:
            return "알림·결제", automated
        if any("List-Unsubscribe" in b for b in sig["bulk"]):
            return "광고·프로모션", automated + ["뉴스레터로 판단"]
        return "알림·결제", automated
    if sig["notice"]:
        return "알림·결제", [f"공지 낱말({', '.join(sig['notice'])})"]
    return None, ["규칙으로 정하지 못함 → LLM 판단"]


def business_days_between(start, end):
    # start 다음 날부터 end 까지의 평일 수(주말 제외, 공휴일은 따지지 않음)
    days, current = 0, start
    while current < end:
        current += timedelta(days=1)
        if current.weekday() < 5:
            days += 1
    return days


def priority(category, sig, received_at, deadline):
    # (우선순위, [근거]) 를 돌려줍니다
    p = rules()["priority"]
    if category in AUTO_CATEGORIES:
        if category == "알림·결제" and sig["security"]:
            return "높음", ["보안 알림 → 높음"]
        if sig["payment_failure"]:
            return "높음", [f"결제 실패·연체({', '.join(sig['payment_failure'])}) → 높음"]
        return "낮음", ["자동 발송 메일 기본 → 낮음"]

    level = 0 if category == "참고·공유" else 1
    why = [f"{category} 기본 → {PRIORITIES[level]}"]
    if deadline:
        received_day = received_at.astimezone(KST).date() if received_at else datetime.now(KST).date()
        if deadline < received_day:
            level = 2
            why.append(f"기한 {deadline:%m/%d} 이 이미 지남 → 높음")
        elif business_days_between(received_day, deadline) <= p["high_within_business_days"]:
            level = 2
            why.append(f"기한 {deadline:%m/%d} 영업일 {p['high_within_business_days']}일 이내 → 높음")
        elif (deadline - received_day).days <= p["normal_within_days"]:
            level = max(level, 1)
            why.append(f"기한 {deadline:%m/%d} {p['normal_within_days']}일 이내 → 보통 이상")
    if sig["important"]:
        level = min(level + 1, 2)
        why.append("중요 발신자 +1")
    if sig["cc_only"]:
        level = max(level - 1, 0)
        why.append("참조로만 받음 −1")
    return PRIORITIES[level], why


def classify(mail):
    # 메일 한 통 → 분류 결과(dict). db.save_analysis 가 그대로 저장합니다
    import assistant  # 순환 import 를 피하려고 여기서 불러옵니다

    sig = signals(mail)
    category, hits = rule_category(sig)
    judged = None
    if category is None:
        judged = assistant.judge_mail(mail, sig)
        category = judged["분류"]
    deadline = judged["기한"] if judged else None
    if deadline and not has_date_expression(mail):
        hits.append(f"LLM 이 적은 기한 {deadline} 은 메일에 날짜 표현이 없어 버림")
        deadline = None
    level, why = priority(category, sig, mail.get("received_at"), deadline)
    if judged:
        reason = judged["근거"]
    else:
        reason = "규칙: " + ", ".join(hits)
    return {
        "분류": category,
        "우선순위": level,
        "근거": reason,
        "요약": judged["요약"] if judged else [],
        "판단": "llm" if judged else "rule",
        "규칙": hits + why,
        "기한": deadline,
        "요구 행동": judged["요구 행동"] if judged else "",
        "설명 필요": bool(judged and judged["설명 더 필요"]),
    }


def parse_deadline(value):
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


# 메일에 날짜·기한 표현이 실제로 있을 때만 LLM 이 적은 기한을 믿습니다(없는 기한을 지어내 우선순위가 올라가는 것을 막음)
DATE_EXPRESSION = re.compile(
    r"\d{1,2}\s*월\s*\d{1,2}\s*일|\d{1,2}\s*[/.]\s*\d{1,2}|\d{4}-\d{1,2}-\d{1,2}"
    r"|오늘|내일|모레|이번\s*주|다음\s*주|금주|차주|[월화수목금토일]요일|주말|까지|이내|마감|기한|deadline|due",
    re.IGNORECASE,
)


def has_date_expression(mail):
    return bool(DATE_EXPRESSION.search(f"{mail.get('subject') or ''}\n{mail.get('body') or ''}"))
