# 업무 시간 판단: Discord 알림을 지금 보낼지, 아침 정리에 미룰지 정합니다.
# 값은 rules.json 의 "work_hours" 에 있습니다(고치면 재시작 없이 반영). 시각은 모두 한국 시각입니다(Railway 서버는 UTC).
# - 업무 시간: weekdays 의 요일, start ~ end. 한국 공휴일(korean_holidays)과 days_off("2026-12-31" 꼴)는 쉬는 날
# - 아침 정리 범위: 직전 업무일의 end ~ 오늘 digest_at (월요일이면 금요일 18시부터)
from datetime import date, datetime, time, timedelta

import holidays

import classifier
from assistant import KST

WEEKDAY_NAMES = "월화수목금토일"
DEFAULTS = {"enabled": True, "start": "08:00", "end": "18:00", "weekdays": "월화수목금",
            "korean_holidays": True, "days_off": [], "digest_at": "08:00"}
_kr_holidays = {}


def config():
    return {**DEFAULTS, **classifier.rules().get("work_hours", {})}


def _clock(text):
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def _at(day, text):
    return datetime.combine(day, _clock(text), tzinfo=KST)


def now():
    return datetime.now(KST)


def holiday_name(day):
    # 한국 공휴일 이름(대체공휴일 포함). 공휴일이 아니면 ""
    if day.year not in _kr_holidays:
        _kr_holidays[day.year] = holidays.KR(years=day.year)
    return _kr_holidays[day.year].get(day, "")


def is_work_day(day, cfg=None):
    cfg = cfg or config()
    if WEEKDAY_NAMES[day.weekday()] not in cfg["weekdays"]:
        return False
    if cfg["korean_holidays"] and holiday_name(day):
        return False
    return day.isoformat() not in cfg["days_off"]


def is_work_time(moment=None):
    # 지금 알림을 바로 보내도 되는 시간인지. enabled 가 false 면 늘 True
    cfg = config()
    if not cfg["enabled"]:
        return True
    moment = (moment or now()).astimezone(KST)
    day = moment.date()
    return is_work_day(day, cfg) and _at(day, cfg["start"]) <= moment < _at(day, cfg["end"])


def is_urgent(mail):
    # 시간 밖에도 바로 알릴 메일: 알림·결제 중 우선순위 높음(보안 알림·결제 실패)
    return mail.get("category") == "알림·결제" and mail.get("priority") == "높음"


def previous_work_day(day, cfg=None):
    cfg = cfg or config()
    for back in range(1, 31):
        candidate = day - timedelta(days=back)
        if is_work_day(candidate, cfg):
            return candidate
    return day - timedelta(days=1)


def digest_window(day=None):
    # 아침 정리에 담을 받은 시각 범위 (시작, 끝). 시작 = 직전 업무일 end, 끝 = 그날 digest_at
    cfg = config()
    day = day or now().date()
    return _at(previous_work_day(day, cfg), cfg["end"]), _at(day, cfg["digest_at"])


def digest_due(moment=None):
    # 아침 정리를 보낼 날짜(오늘)를 돌려줍니다. 보낼 때가 아니면 None.
    # 업무일이고 digest_at 이 지났으면 그날 몫입니다(봇이 8시를 넘겨 켜져도 보냄). 이미 보냈는지는 DB 가 따집니다
    cfg = config()
    if not cfg["enabled"]:
        return None
    moment = (moment or now()).astimezone(KST)
    day = moment.date()
    if is_work_day(day, cfg) and moment >= _at(day, cfg["digest_at"]):
        return day
    return None


def day_text(day):
    return f"{day:%m/%d}({WEEKDAY_NAMES[day.weekday()]})"
