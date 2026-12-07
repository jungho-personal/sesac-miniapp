# Solar 로 메일을 판단하고, 참고 자료를 찾아 답장 초안을 쓰는 함수입니다.
# 화면(app.py)과 감시 프로그램(watcher.py)이 같이 씁니다. 프롬프트와 생성 파라미터는 여기서 바꿉니다.
# 분류 전체 흐름(규칙 먼저, LLM 은 필요할 때만, 우선순위 점수)은 classifier.py 에 있습니다.
import json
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


def ask_json(system, user, log):
    # Solar 에 묻고 답에서 JSON 을 꺼냅니다. 모양이 다르면 ValueError 가 납니다
    print(f"[Solar 호출] {log}", flush=True)  # 터미널에서 호출 여부를 확인합니다
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    result = chat(messages, model=MODEL, temperature=TEMPERATURE, max_tokens=MAX_TOKENS)
    content = result["choices"][0]["message"]["content"]
    start, end = content.find("{"), content.rfind("}")
    return json.loads(content[start : end + 1])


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
