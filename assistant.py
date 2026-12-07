# Solar 로 메일을 판단하고, 참고 자료를 찾아 답장 초안을 쓰는 함수입니다.
# 화면(app.py)과 감시 프로그램(watcher.py)이 같이 씁니다. 프롬프트와 생성 파라미터는 여기서 바꿉니다.
# 분류 전체 흐름(규칙 먼저, LLM 은 필요할 때만, 우선순위 점수)은 classifier.py 에 있습니다.
# 분류가 끝난 메일의 브리핑과 자동 답장 초안은 generate 가 만듭니다(감시 프로그램이 자동으로 부름).
import json
import re
from datetime import timedelta, timezone

import db
from solar import chat, embed

JUDGE_PROMPT = (
    "너는 업무 메일을 판단하는 도우미다. 규칙으로 분류하지 못한 메일 한 통을 읽고 JSON 하나만 답한다. 다른 글은 쓰지 않는다.\n"
    '형식: {"분류": "아래 6개 중 하나", "근거": "그렇게 판단한 이유 한 문장", '
    '"기한": "YYYY-MM-DD 또는 null", "요구 행동": "상대가 나에게 바라는 행동 한 문장, 없으면 빈 글", '
    '"설명 더 필요": true 또는 false, "요약": ["한 줄", "한 줄", "한 줄"]}\n'
    "분류 기준:\n"
    "- 회신 필요: 상대가 내 답장(회신, 확인, 의견)을 기다린다\n"
    "- 일정·요청: 답장보다 행동이 필요하다(회의 참석, 자료 제출, 결재, 기한 있는 처리)\n"
    "- 참고·공유: 읽기만 하면 된다(보고·회의록 공유, 공지, 참조로 받은 메일)\n"
    "- 알림·결제: 사람이 아니라 서비스가 자동으로 보낸 알림, 결제, 배송, 보안 안내\n"
    "- 광고·프로모션: 광고, 할인, 교육·행사 홍보, 뉴스레터\n"
    "- SNS·커뮤니티: SNS, 카페, 커뮤니티 소식\n"
    "사람이 직접 쓴 메일이면 앞의 세 개 중에서 고른다. 우선순위는 정하지 않는다.\n"
    "기한은 메일에 날짜나 '내일', '목요일까지' 같은 표현이 있을 때만 받은 날짜를 기준으로 YYYY-MM-DD 로 바꿔 적고, 없으면 null 로 한다.\n"
    "설명 더 필요는 요청이 여러 개이거나 조건·숫자가 복잡해 3줄 요약으로는 무엇을 해야 할지 알기 어려우면 true 로 한다.\n"
    "요약은 3줄 이내로 쓰고, 메일에 없는 금액, 날짜, 이름은 쓰지 않는다."
)
REPLY_PROMPT = (
    "너는 업무 메일 답장을 쓰는 도우미다. 원 메일, 사용자가 정한 답장 방향, 참고 자료, 예전 답장 예시를 받아 JSON 하나만 답한다. "
    "다른 글은 쓰지 않는다.\n"
    '형식: {"관련": true 또는 false, "초안": "답장 본문", "쓴 자료": ["참고한 자료 파일 이름", ...]}\n'
    "답장 방향이 이 메일에 답장하는 내용과 관계없는 요청(예: 요리법, 잡담, 다른 작업 지시)이면 관련을 false, 초안을 빈 글로 한다.\n"
    "관련이 true 이면 존댓말로 5문장 이내의 답장 본문을 쓴다.\n"
    "금액, 날짜, 이름은 원 메일, 답장 방향, 참고 자료에 있는 것만 쓰고 지어내지 않는다. "
    "참고 자료는 이 메일과 관계있는 내용만 쓰고, 실제로 쓴 자료의 파일 이름만 '쓴 자료'에 적는다. "
    "예전 답장 예시는 말투와 구성만 참고하고, 그 안의 금액, 날짜, 이름은 가져오지 않는다.\n"
    "서명에 내 이름을 지어 넣지 않는다. 보낸 사람 표시 이름이 없으면 메일 주소 아이디를 호칭으로 쓰지 말고 \"안녕하세요\"로 시작한다."
)
BRIEF_PROMPT = (
    "너는 메일함을 열기 전에 사용자에게 메일 한 통을 브리핑하는 비서다. JSON 하나만 답한다. 다른 글은 쓰지 않는다.\n"
    "공통 규칙: 메일에 없는 금액, 날짜, 이름, 수량은 쓰지 않는다. 첨부파일은 이름만 알 수 있으므로 내용을 추측하지 않는다. "
    "사용자를 '나'로 보고, 반말 대신 '~함', '~필요' 같은 짧은 메모체로 쓴다. "
    "보낸 사람 메일 주소, 받은 시각, 제목, 분류 이름은 알림에 따로 나오므로 다시 쓰지 않는다. "
    "보낸 사람은 본문·서명에 있는 이름이나 회사로만 쓰고, 알 수 없으면 '상대'라고 쓴다.\n"
)
# 일정·요청 메일이라도 본문이 답을 달라고 하면 초안을 만듭니다(LLM 이 '답장 필요'를 놓치는 경우 대비)
EMAIL_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
REPLY_WORDS = re.compile(r"회신|답장|답변|알려\s*주|연락\s*주|확인\s*부탁|reply|let me know", re.IGNORECASE)
BRIEF_FORMATS = {
    # 형식마다 Solar 에 주는 지시. 바꿀 자리: 줄 수와 칸 이름
    "detail": (
        '형식: {"발신자": "누가 어떤 관계로 보냈는지 1~2줄", "내용": "메일 내용 2~4줄", '
        '"요구": "상대가 나에게 요구하는 것과 기한 1~3줄", "할 일": "내가 하면 좋을 일 1~3줄", "답장 필요": true 또는 false}\n'
        "칸마다 줄은 줄바꿈(\\n)으로 나눈다. 첨부파일이 있으면 '내용' 칸에 첨부파일 이름과 확인이 필요하다는 점을 적는다."
    ),
    "normal": (
        '형식: {"브리핑": ["한 줄", ...], "답장 필요": true 또는 false}\n'
        "브리핑은 5~10줄로, 누가 보냈는지 → 핵심 내용 → 요구 사항 → 내가 할 일 순서로 쓴다. "
        "일정·요청 메일이면 마지막 줄을 '할 일: ... / 기한: ...' 으로 쓴다(기한이 없으면 '기한: 없음')."
    ),
    "summary": '형식: {"브리핑": ["한 줄", "한 줄", "한 줄"], "답장 필요": false}\n브리핑은 3줄 이내 요약이다.',
    "oneline": (
        '형식: {"브리핑": "한 줄", "답장 필요": false}\n'
        "무슨 서비스의 어떤 알림인지 한 줄로 쓴다. 금액이나 기한(납부일, 만료일)이 메일에 있으면 함께 쓴다."
    ),
}
DETAIL_SECTIONS = [("발신자", "발신자가 누구인지"), ("내용", "어떤 내용인지"),
                   ("요구", "무엇을 요구하는지"), ("할 일", "내가 뭘 하면 좋을지")]
# 자동 초안의 답장 방향. 사용자가 방향을 주지 않으므로 지어내지 않고 빈칸으로 두게 합니다
AUTO_DIRECTION = (
    "상대 요청에 맞춰 회신한다. 상대가 바라는 것: {action}. "
    "내가 정하지 않은 금액, 날짜, 수량, 수락 여부는 지어내지 말고 [확인 필요]로 비워 둔다"
)
CHAT_PROMPT = (
    "너는 Discord 에서 사용자와 메일 한 통을 두고 대화하는 비서다. 원 메일, 브리핑, 지금 답장 초안, 사용자의 말을 받아 "
    "JSON 하나만 답한다. 다른 글은 쓰지 않는다.\n"
    '형식: {"행동": "초안 수정" 또는 "저장" 또는 "분류 변경" 또는 "답변", "초안": "고친 답장 본문 전체", '
    '"분류": "바꿀 분류", "답": "사용자에게 할 말 한두 문장"}\n'
    "- 초안 수정: 사용자가 초안의 말투, 내용, 길이를 바꾸라고 하거나, 초안이 없는데 답장을 써 달라고 하면. "
    "고치거나 새로 쓴 본문 전체를 '초안'에 쓴다\n"
    "- 저장: 사용자가 지금 초안을 임시보관함에 저장(또는 '이대로 넣어 줘')하라고 하면. 초안은 빈 글로 둔다\n"
    "- 분류 변경: 사용자가 이 메일의 분류가 틀렸다고 하면. '분류'에 회신 필요, 일정·요청, 참고·공유, 알림·결제, "
    "광고·프로모션, SNS·커뮤니티 중 하나를 쓴다\n"
    "- 답변: 메일 내용에 대한 질문이거나 위 셋이 아니면. '답'에 대답을 쓴다\n"
    "초안을 고칠 때도 금액, 날짜, 이름은 원 메일과 사용자의 말에 있는 것만 쓰고, 정하지 않은 값은 [확인 필요]로 둔다. "
    "존댓말로 쓰고, 서명에 이름을 지어 넣지 않는다."
)
MODEL = "solar-mini-4-5"
TEMPERATURE = 0.3  # 낮을수록 같은 입력에 비슷한 답이 나옵니다
MAX_TOKENS = 2000  # 답 길이의 상한(토큰 수). 작으면 답이 중간에 잘립니다
BODY_LIMIT = 3000  # Solar 에 넘길 본문 글자 수 상한
KST = timezone(timedelta(hours=9))  # 서버(Railway)가 UTC 여도 한국 시각으로 보여 줍니다


def kst_text(value):
    return value.astimezone(KST).strftime("%Y-%m-%d %H:%M") if value else ""


def mail_text(mail):
    # mail 은 DB 의 메일 한 줄(dict)입니다
    received = kst_text(mail.get("received_at"))
    return f"보낸 사람: {mail['sender']}\n제목: {mail['subject']}\n받은 시각: {received}\n\n{mail['body'][:BODY_LIMIT]}"


def ask_json(system, user, log, tries=2):
    # Solar 에 묻고 답에서 JSON 을 꺼냅니다. JSON 모양이 깨져 있으면 한 번 더 묻고, 그래도 깨지면 ValueError 가 납니다
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for attempt in range(1, tries + 1):
        print(f"[Solar 호출] {log}" + (f" (다시 묻기 {attempt - 1})" if attempt > 1 else ""), flush=True)
        result = chat(messages, model=MODEL, temperature=TEMPERATURE, max_tokens=MAX_TOKENS)
        content = result["choices"][0]["message"]["content"]
        start, end = content.find("{"), content.rfind("}")
        try:
            return json.loads(content[start : end + 1])
        except json.JSONDecodeError:
            if attempt == tries:
                raise


def classify(mail):
    # 메일 한 통 → 분류 결과. 규칙 먼저, 필요할 때만 LLM(judge_mail)을 부릅니다(classifier.py)
    import classifier

    return classifier.classify(mail)


def judge_mail(mail, sig):
    # 규칙으로 정하지 못한 메일을 Solar 에 묻습니다 → {"분류", "근거", "기한", "요구 행동", "설명 더 필요", "요약"}
    import classifier

    received = mail.get("received_at")
    weekday = "월화수목금토일"[received.astimezone(KST).weekday()] if received else ""
    extra = [f"받은 날짜: {kst_text(received)[:10]}({weekday})" if received else "받은 날짜: 알 수 없음"]
    if sig["attachments"]:
        extra.append("첨부파일: " + ", ".join(sig["attachments"][:10]))
    if sig["cc_only"]:
        extra.append("나는 받는 사람이 아니라 참조(CC)로 받았다")
    if sig["important"]:
        extra.append("보낸 사람은 내가 지정한 중요 발신자다")
    data = ask_json(JUDGE_PROMPT, "\n".join(extra) + "\n\n" + mail_text(mail), f"판단: {mail['subject']}")
    category = data.get("분류")
    if category not in classifier.CATEGORIES:
        raise ValueError("분류가 정한 값이 아닙니다")
    summary = data.get("요약") or []
    if isinstance(summary, str):
        summary = [line for line in summary.splitlines() if line.strip()]
    return {
        "분류": category,
        "근거": str(data.get("근거", "")),
        "기한": classifier.parse_deadline(data.get("기한")),
        "요구 행동": str(data.get("요구 행동") or ""),
        "설명 더 필요": data.get("설명 더 필요") is True,
        "요약": [str(line) for line in summary[:3]],
    }


def briefing_kind(mail):
    # 분류별 브리핑 형식. 회신 필요·일정·요청은 (a) 설명이 더 필요하거나 (b) 첨부파일이 있으면 네 칸 형식
    category = mail.get("category")
    if category in ("회신 필요", "일정·요청"):
        return "detail" if mail.get("needs_detail") or mail.get("attachments") else "normal"
    if category == "참고·공유":
        return "summary"
    if category == "알림·결제":
        return "oneline"
    return "none"  # 광고·프로모션, SNS·커뮤니티는 만들지 않습니다(대시보드 건수만)


def brief_mail(mail, kind):
    # 메일 한 통 → (브리핑 글, 답장 필요 여부)
    extra = [f"분류: {mail.get('category')}"]
    if mail.get("deadline"):
        extra.append(f"기한: {mail['deadline']:%Y-%m-%d}")
    if mail.get("requested_action"):
        extra.append(f"상대가 바라는 행동: {mail['requested_action']}")
    if mail.get("attachments"):
        extra.append("첨부파일: " + ", ".join(mail["attachments"][:10]))
    data = ask_json(BRIEF_PROMPT + BRIEF_FORMATS[kind], "\n".join(extra) + "\n\n" + mail_text(mail),
                    f"브리핑({kind}): {mail['subject']}")
    if kind == "detail":
        parts = []
        for key, title in DETAIL_SECTIONS:
            text = str(data.get(key) or "").strip()
            if not text:
                raise ValueError(f"네 칸 브리핑에 '{key}' 칸이 없습니다")
            parts.append(f"[{title}]\n{text}")
        briefing = "\n\n".join(parts)
    else:
        lines = data.get("브리핑") or []
        if isinstance(lines, str):
            lines = lines.splitlines()
        limit = {"normal": 10, "summary": 3, "oneline": 1}[kind]
        lines = [str(line).strip() for line in lines if str(line).strip()][:limit]
        if not lines:
            raise ValueError("브리핑이 비어 있습니다")
        briefing = "\n".join(lines)
    # 프롬프트로 막아도 메일 주소를 적는 경우가 있어, 보낸 사람 이름(없으면 '상대')으로 바꿉니다
    name = mail.get("sender") if mail.get("sender") and "@" not in mail["sender"] else "상대"
    briefing = EMAIL_ADDRESS.sub(name, briefing)
    return briefing, data.get("답장 필요") is True


def generate(mail):
    # 분류가 끝난 메일 한 통 → 브리핑과 (필요하면) 답장 초안. db.save_generated 가 그대로 저장합니다
    #   회신 필요: 브리핑 + 초안 항상 / 일정·요청: 브리핑 + 답장이 필요할 때만 초안
    #   참고·공유: 3줄 요약(분류 때 LLM 이 만든 요약이 있으면 다시 부르지 않음) / 알림·결제: 한 줄
    kind = briefing_kind(mail)
    result = {"형식": kind, "브리핑": "", "초안": "", "초안 방향": "", "자료": []}
    if kind == "none":
        return result
    if kind == "summary" and mail.get("summary"):
        result["브리핑"] = "\n".join(mail["summary"][:3])
        return result
    result["브리핑"], reply_needed = brief_mail(mail, kind)
    asks_reply = reply_needed or bool(REPLY_WORDS.search(mail.get("body") or ""))
    if mail["category"] == "회신 필요" or (mail["category"] == "일정·요청" and asks_reply):
        result.update(auto_draft(mail))
    return result


def auto_draft(mail):
    # 사용자가 방향을 주지 않은 자동 답장 초안 → {"초안", "초안 방향", "자료"}
    direction = AUTO_DIRECTION.format(action=mail.get("requested_action") or "메일 본문 참고")
    draft = draft_reply(mail, direction)
    return {"초안": draft["초안"], "초안 방향": direction, "자료": draft["자료"]}


def current_draft(mail):
    return mail.get("working_draft") or mail.get("auto_draft") or ""


def chat_about_mail(mail, text):
    # Discord 에서 사용자가 한 말 → {"행동", "초안", "분류", "답"}. 무엇을 할지는 discord_bot.py 가 정합니다
    import classifier

    parts = [f"[원 메일]\n{mail_text(mail)}", f"[분류] {mail.get('category')}",
             f"[브리핑]\n{mail.get('briefing') or '없음'}", f"[지금 답장 초안]\n{current_draft(mail) or '없음'}",
             f"[사용자의 말]\n{text}"]
    data = ask_json(CHAT_PROMPT, "\n\n".join(parts), f"Discord 대화: {mail['subject']}")
    action = data.get("행동")
    if action not in ("초안 수정", "저장", "분류 변경", "답변"):
        action = "답변"
    category = data.get("분류")
    if action == "분류 변경" and category not in classifier.CATEGORIES:
        action = "답변"
    draft = str(data.get("초안") or "").strip()
    if action == "초안 수정" and not draft:
        action = "답변"
    return {"행동": action, "초안": draft, "분류": category, "답": str(data.get("답") or "").strip()}


def search_text(mail, direction):
    # 참고 자료와 예전 답장을 찾을 때 쓰는 글. 보낸 답장도 같은 모양으로 저장합니다
    return f"제목: {mail['subject']}\n{mail['body'][:1000]}\n답장 방향: {direction}"


def draft_reply(mail, direction):
    # 메일과 답장 방향 → {"초안": 글, "자료": [파일 이름], "예시 수": n}
    # 답장 방향이 관계없는 요청이면 초안이 빈 글("")입니다
    query = embed([search_text(mail, direction)], kind="query")[0]
    chunks = db.search_knowledge(query)
    examples = db.search_sent_replies(query)

    parts = [f"[원 메일]\n{mail_text(mail)}", f"[답장 방향]\n{direction}"]
    if chunks:
        parts.append("[참고 자료]\n" + "\n\n".join(f"(파일: {c['source']})\n{c['content']}" for c in chunks))
    else:
        parts.append("[참고 자료]\n없음")
    if examples:
        parts.append("[예전 답장 예시]\n" + "\n\n".join(f"(답장 방향: {e['direction']})\n{e['body']}" for e in examples))

    names = sorted({c["source"] for c in chunks})
    data = ask_json(REPLY_PROMPT, "\n\n".join(parts), f"답장 초안: {mail['subject']} (자료 {len(chunks)}개, 예시 {len(examples)}개)")
    if data.get("관련") is not True:
        return {"초안": "", "자료": [], "예시 수": 0}
    used = [name for name in (data.get("쓴 자료") or []) if name in names]
    return {"초안": str(data.get("초안", "")).strip(), "자료": used, "예시 수": len(examples)}


def remember_reply(mail, direction, body):
    # 임시보관함에 저장한 답장을 다음 답장의 예시로 쓰도록 DB 에 남깁니다. 임베딩이 실패해도 답장은 저장합니다
    try:
        vector = embed([search_text(mail, direction)], kind="passage")[0]
    except Exception as error:  # noqa: BLE001 - 예시 저장 실패가 발송을 막지 않게 합니다
        print(f"[임베딩 실패] 보낸 답장 예시: {error}", flush=True)
        vector = None
    subject = mail["subject"] if mail["subject"].lower().startswith("re:") else "Re: " + mail["subject"]
    db.save_sent_reply(mail["id"], mail["provider"], mail["sender_address"], subject, direction, body, vector)
