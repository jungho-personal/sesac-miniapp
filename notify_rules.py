# 내 알림 규칙: "이 보낸 사람·이런 제목은 알려 줘 / 알리지 마" 를 코드로 맞춰 봅니다(메일 처리 때 Solar 를 부르지 않음).
# - 규칙 한 줄 = 보낸 사람(보낸 주소나 이름에 포함) + 제목 낱말(제목에 포함) + 행동(notify 알림 받기 / mute 알림 끄기)
#   보낸 사람·제목 낱말은 하나만 적어도 되고, 둘 다 적으면 둘 다 맞아야 걸립니다. 대소문자는 가리지 않습니다
# - 여러 규칙이 걸리면 알림 받기가 알림 끄기보다 먼저입니다(중요한 메일을 놓치지 않게)
# - 분류·우선순위는 바꾸지 않고 Discord 알림 여부만 바꿉니다. 규칙은 DB(notify_rules)에 있고 알림 규칙 화면에서 고칩니다
import time

import db

ACTION_NAMES = {"notify": "🔔 알림 받기", "mute": "🔕 알림 끄기"}
CACHE_SECONDS = 15  # 규칙을 DB 에서 다시 읽는 간격(알림 확인 간격과 같게)
_cache = {"at": 0.0, "rules": []}


def active_rules():
    if time.monotonic() - _cache["at"] > CACHE_SECONDS:
        _cache["rules"] = db.list_notify_rules(enabled_only=True)
        _cache["at"] = time.monotonic()
    return _cache["rules"]


def matches(rule, mail):
    sender = rule["sender"].strip().lower()
    subject = rule["subject"].strip().lower()
    if not sender and not subject:
        return False
    who = f"{mail.get('sender') or ''} {mail.get('sender_address') or ''}".lower()
    if sender and sender not in who:
        return False
    return not subject or subject in (mail.get("subject") or "").lower()


def describe(rule):
    # 규칙 한 줄 설명: "🔔 알림 받기 · 보낸 사람 'a.com' · 제목 '결제'"
    parts = [ACTION_NAMES.get(rule["action"], rule["action"])]
    if rule["sender"]:
        parts.append(f"보낸 사람 '{rule['sender']}'")
    if rule["subject"]:
        parts.append(f"제목 '{rule['subject']}'")
    return " · ".join(parts)


def decide(mail, rules=None):
    # 이 메일에 걸리는 내 규칙 → (행동 "notify"/"mute", 규칙 설명). 걸리는 규칙이 없으면 (None, None)
    hit = [rule for rule in (active_rules() if rules is None else rules) if matches(rule, mail)]
    for action in ("notify", "mute"):
        for rule in hit:
            if rule["action"] == action:
                return action, "내 규칙: " + describe(rule)
    return None, None
