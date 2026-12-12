# Solar 로 메일을 판단하고, 참고 자료를 찾아 답장 초안을 쓰는 함수입니다.
# 화면(app.py)과 감시 프로그램(watcher.py)이 같이 씁니다. 프롬프트와 생성 파라미터는 여기서 바꿉니다.
# 분류 전체 흐름(규칙 먼저, LLM 은 필요할 때만, 우선순위 점수)은 classifier.py 에 있습니다.
# 분류가 끝난 메일의 브리핑과 자동 답장 초안은 generate 가 만듭니다(감시 프로그램이 자동으로 부름).
# 답은 구조화 출력으로 받습니다: 칸 이름과 값의 종류를 아래 스키마(BaseModel)로 정해 ChatUpstage 에 함께 보내고,
# 스키마에 맞춘 객체로 받습니다. 그래서 프롬프트에는 '형식' 줄을 쓰지 않고, 칸마다 쓸 내용은 스키마의 description 에 적습니다.
import os
import re
from datetime import timedelta, timezone
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

import db
from solar import embed, llm

JUDGE_PROMPT = (
    "너는 업무 메일을 판단하는 도우미다. 규칙으로 분류하지 못한 메일 한 통을 읽고 정해진 칸에 맞춰 답한다.\n"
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
    "너는 업무 메일 답장을 쓰는 도우미다. 원 메일, 사용자가 정한 답장 방향, 참고 자료, 예전 답장 예시를 받아 정해진 칸에 맞춰 답한다.\n"
    "답장 방향이 이 메일에 답장하는 내용과 관계없는 요청(예: 요리법, 잡담, 다른 작업 지시)이면 관련을 false, 초안을 빈 글로 한다.\n"
    "관련이 true 이면 존댓말로 5문장 이내의 답장 본문을 쓴다.\n"
    "인사('안녕하세요'), 내 소개, 맺음('감사합니다'), 서명은 프로그램이 정해진 틀로 붙이므로 '초안'에 쓰지 않는다. "
    "'초안'에는 상대 요청에 바로 답하는 본문만 쓰고, 내용이 바뀌는 곳에서만 빈 줄(\\n\\n)로 문단을 나눈다. "
    "첫 문장을 '~에 감사드립니다' 같은 틀에 박힌 인사로 채우지 말고 답부터 쓴다.\n"
    "'호칭'에는 보낸 사람 표시 이름이나 본문 서명에 있는 상대 사람 이름만 쓴다(예: '이수진'). 직함, '님', 회사 이름, "
    "메일 주소 아이디는 쓰지 않고, 사람 이름을 알 수 없으면 빈 글로 둔다.\n"
    "금액, 날짜, 이름은 원 메일, 답장 방향, 참고 자료에 있는 것만 쓰고 지어내지 않는다. "
    "참고 자료는 상대가 요청한 일과 같은 주제일 때만 쓴다(예: 견적 요청이면 견적 규칙). "
    "상대가 묻지 않은 다른 주제의 조건(배송비, 유효기간 등)은 덧붙이지 않는다. 실제로 쓴 자료의 파일 이름만 '쓴 자료'에 적는다. "
    "예전 답장 예시는 말투와 구성만 참고하고, 그 안의 금액, 날짜, 이름은 가져오지 않는다."
)
# 답장의 틀: 인사·내 소개·맺음·서명은 Solar 가 아니라 코드가 붙입니다(compose_draft). Solar 는 본문만 씁니다
# 바꿀 자리: 답장 틀. 내 이름은 실명이라 코드에 적지 않고 환경 변수 MY_NAME(.env, Railway 변수)에서 읽습니다
REPLY_GREETING = "안녕하세요, {name}님."  # 상대 이름을 모르면 REPLY_GREETING_PLAIN
REPLY_GREETING_PLAIN = "안녕하세요."
REPLY_INTRO = "{me}입니다."
REPLY_CLOSING = "감사합니다."
REPLY_SIGNATURE = "{me} 드림."
BRIEF_PROMPT = (
    "너는 메일함을 열기 전에 사용자에게 메일 한 통을 브리핑하는 비서다. 정해진 칸에 맞춰 답한다.\n"
    "공통 규칙: 메일에 없는 금액, 날짜, 이름, 수량은 쓰지 않는다. 첨부파일은 이름만 알 수 있으므로 내용을 추측하지 않는다. "
    "사용자를 '나'로 보고, 반말 대신 '~함', '~필요' 같은 짧은 메모체로 쓴다. "
    "보낸 사람 메일 주소, 받은 시각, 제목, 분류 이름(회신 필요, 일정·요청 등)은 알림에 따로 나오므로 다시 쓰지 않는다. "
    "보낸 사람은 본문·서명에 있는 이름이나 회사로만 쓰고, 알 수 없으면 주어 없이 쓴다. "
    "'보낸 사람:', '~가 보낸 메일로' 같은 머리말이나 '이름 확인 안 됨' 같은 설명은 쓰지 않는다.\n"
)
# 일정·요청 메일이라도 본문이 답을 달라고 하면 초안을 만듭니다(LLM 이 '답장 필요'를 놓치는 경우 대비)
EMAIL_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
REPLY_WORDS = re.compile(r"회신|답장|답변|알려\s*주|연락\s*주|확인\s*부탁|reply|let me know", re.IGNORECASE)
BRIEF_FORMATS = {
    # 형식마다 Solar 에 주는 지시. 칸 이름과 칸마다 쓸 내용은 아래 브리핑 스키마(BRIEF_SCHEMAS)에 있습니다
    # 바꿀 자리: 줄 수와 칸 이름
    "detail": (
        "칸마다 줄은 줄바꿈(\\n)으로 나누고, 한 줄은 40자 안팎의 짧은 메모로 쓴다. "
        "첨부파일이 있으면 '내용' 칸에 첨부파일 이름과 확인이 필요하다는 점을 적고, 없으면 첨부 이야기는 쓰지 않는다. 발신자를 본문·서명으로 알 수 없으면 '발신자' 칸에 입력의 '보낸 사람 표시'를 한 줄만 쓴다."
    ),
    "normal": (
        "요점은 3~7줄로, 핵심 내용과 상대의 요구 사항(날짜·수량 포함)을 한 줄에 하나씩 쓴다. "
        "입력에 첨부파일 목록이 있을 때만 요점에 그 이름을 적고, 목록이 없으면 첨부 이야기는 쓰지 않는다. "
        "한 줄 요약과 할 일은 요점과 같은 말을 되풀이하지 않는다. 기한은 따로 붙이므로 '할 일'에 쓰지 않는다."
    ),
    "summary": "브리핑은 3줄 이내 요약이다.",
    "oneline": "무슨 서비스의 어떤 알림인지 한 줄로 쓴다. 금액이나 기한(납부일, 만료일)이 메일에 있으면 함께 쓴다.",
}
# 네 칸 이름: 발신자가 누구인지 / 어떤 내용인지 / 무엇을 요구하는지 / 내가 뭘 하면 좋을지(스키마의 칸 이름, 화면 제목)
DETAIL_SECTIONS = [("sender", "👤 누가"), ("content", "📄 내용"), ("request", "🙋 요구"), ("todo", "✅ 할 일")]
# 브리핑에 끼어든 머리말·분류 이름을 지웁니다(프롬프트로 막아도 가끔 씀)
BRIEF_NOISE = re.compile(r"^(보낸\s*사람|발신자)\s*:\s*|(회신 필요|일정·요청|참고·공유|알림·결제)\s*(분류|메일)(로|이며|이고|임)?[,.]?\s*")
# 자동 초안의 답장 방향. 사용자가 방향을 주지 않으므로 지어내지 않고 빈칸으로 두게 합니다
AUTO_DIRECTION = (
    "상대 요청에 맞춰 회신한다. 상대가 바라는 것: {action}. "
    "내가 정하지 않은 금액, 날짜, 수량, 수락 여부는 지어내지 말고 [확인 필요]로 비워 둔다"
)
CHAT_PROMPT = (
    "너는 Discord 에서 사용자와 메일 한 통을 두고 대화하는 비서다. 원 메일, 브리핑, 지금 답장 초안, 사용자의 말을 받아 "
    "정해진 칸에 맞춰 답한다. '행동'은 아래 넷 중 하나다.\n"
    "- 초안 수정: 사용자가 초안의 말투, 내용, 길이를 바꾸라고 하거나, 초안이 없는데 답장을 써 달라고 하면. "
    "고치거나 새로 쓴 본문 전체를 '초안'에 쓴다. 사용자가 말한 부분만 고치고 나머지 문장은 그대로 둔다\n"
    "- 저장: 사용자가 지금 초안을 임시보관함에 저장(또는 '이대로 넣어 줘')하라고 하면. 초안은 빈 글로 둔다\n"
    "- 분류 변경: 사용자가 이 메일의 분류가 틀렸다고 하면. '분류'에 회신 필요, 일정·요청, 참고·공유, 알림·결제, "
    "광고·프로모션, SNS·커뮤니티 중 하나를 쓴다\n"
    "- 답변: 메일 내용에 대한 질문이거나 위 셋이 아니면. '답'에 대답을 쓴다\n"
    "초안을 고칠 때도 금액, 날짜, 이름은 원 메일과 사용자의 말에 있는 것만 쓰고, 정하지 않은 값은 [확인 필요]로 둔다. "
    "'지금 답장 초안'은 본문만 주어진다. 인사, 내 소개, 맺음, 서명은 프로그램이 정해진 틀로 붙이므로 '초안'에도 본문만 쓰고, "
    "문단은 빈 줄(\\n\\n)로 나눈다. 존댓말로 쓴다."
)
RULE_PROMPT = (
    "너는 사용자가 자연어로 적은 메일 알림 규칙을 칸으로 바꾸는 도우미다. 정해진 칸에 맞춰 답한다.\n"
    "프로그램은 보낸 사람과 제목 낱말을 '그 글자가 들어 있는지'로만 맞춰 본다(둘 다 적으면 둘 다 맞아야 함). "
    "그러므로 사용자가 말한 회사·서비스 이름이나 주소를 짧고 정확하게 옮기고, 사용자가 말하지 않은 조건은 더하지 않는다. "
    "'알려 줘', '받고 싶어', '놓치지 않게'는 알림 받기, '알리지 마', '끄기', '필요 없어'는 알림 끄기다. "
    "예: '네이버 웹툰 결제는 알리지 마' → 보낸 사람 '네이버 웹툰', 제목 낱말 '결제', 행동 알림 끄기. "
    "'페이팔 메일 중 영수증은 알려 줘' → 보낸 사람 '페이팔', 제목 낱말 '영수증', 행동 알림 받기. "
    "'wallstreetenglish 메일은 다 알려 줘' → 보낸 사람 'wallstreetenglish', 제목 낱말 빈 글, 행동 알림 받기. "
    "보낸 사람과 제목 낱말이 모두 비면 안 된다. 알림 규칙이 아닌 말이면 둘 다 빈 글로 두고 확인에 이유를 적는다."
)


# ---------- 구조화 출력 스키마 ----------
# 칸 이름(alias)은 프롬프트에서 부르는 한글 이름 그대로 Solar 에 보내고, 코드에서는 영문 속성 이름으로 씁니다
Category = Literal["회신 필요", "일정·요청", "참고·공유", "알림·결제", "광고·프로모션", "SNS·커뮤니티"]


class Judgment(BaseModel):
    category: Category = Field(alias="분류", description="분류 기준에 따른 6개 분류 중 하나")
    reason: str = Field(alias="근거", description="그렇게 판단한 이유 한 문장")
    deadline: str | None = Field(alias="기한", description="YYYY-MM-DD. 메일에 기한 표현이 없으면 null")
    action: str = Field(alias="요구 행동", description="상대가 나에게 바라는 행동 한 문장. 없으면 빈 글")
    needs_detail: bool = Field(alias="설명 더 필요", description="3줄 요약으로는 무엇을 해야 할지 알기 어려우면 true")
    summary: list[str] = Field(alias="요약", description="메일 요약. 한 항목에 한 줄씩, 3줄 이내")


class Reply(BaseModel):
    related: bool = Field(alias="관련", description="답장 방향이 이 메일에 답장하는 내용이면 true, 관계없는 요청이면 false")
    name: str = Field(alias="호칭", description="상대 사람 이름. 알 수 없으면 빈 글")
    body: str = Field(alias="초안", description="답장 본문. 관련이 false 이면 빈 글")
    used: list[str] = Field(alias="쓴 자료", description="실제로 참고한 자료 파일 이름 목록")


class DetailBrief(BaseModel):
    sender: str = Field(alias="발신자", description="누가 어떤 관계로 보냈는지 1~2줄")
    content: str = Field(alias="내용", description="메일 내용 1~3줄")
    request: str = Field(alias="요구", description="상대가 나에게 요구하는 것과 기한 1~3줄")
    todo: str = Field(alias="할 일", description="내가 하면 좋을 일 1~3줄")
    reply_needed: bool = Field(alias="답장 필요", description="상대가 내 답장을 기다리면 true")


class NormalBrief(BaseModel):
    head: str = Field(alias="한 줄 요약", description="무엇 때문에 온 메일인지 40자 이내 한 줄")
    points: list[str] = Field(alias="요점", description="핵심 내용과 요구 사항. 한 항목에 한 줄씩 3~7개")
    todo: str = Field(alias="할 일", description="내가 할 일 한 줄")
    reply_needed: bool = Field(alias="답장 필요", description="상대가 내 답장을 기다리면 true")


class SummaryBrief(BaseModel):
    lines: list[str] = Field(alias="브리핑", description="3줄 이내 요약. 한 항목에 한 줄씩")
    reply_needed: bool = Field(alias="답장 필요", description="상대가 내 답장을 기다리면 true")


class OnelineBrief(BaseModel):
    line: str = Field(alias="브리핑", description="무슨 서비스의 어떤 알림인지 한 줄")
    reply_needed: bool = Field(alias="답장 필요", description="상대가 내 답장을 기다리면 true")


BRIEF_SCHEMAS = {"detail": DetailBrief, "normal": NormalBrief, "summary": SummaryBrief, "oneline": OnelineBrief}


class ChatTurn(BaseModel):
    action: Literal["초안 수정", "저장", "분류 변경", "답변"] = Field(alias="행동", description="사용자의 말에 맞는 행동 하나")
    draft: str = Field(alias="초안", description="초안 수정이면 고친 답장 본문 전체, 아니면 빈 글")
    category: str = Field(alias="분류", description="분류 변경이면 바꿀 분류, 아니면 빈 글")
    answer: str = Field(alias="답", description="사용자에게 할 말 한두 문장")


class NotifyRule(BaseModel):
    sender: str = Field(alias="보낸 사람", description="보낸 주소·도메인·이름에 들어 있을 글자. 없으면 빈 글")
    subject: str = Field(alias="제목 낱말", description="제목에 들어 있을 글자 하나. 없으면 빈 글")
    action: Literal["알림 받기", "알림 끄기"] = Field(alias="행동", description="알림 받기 또는 알림 끄기")
    note: str = Field(alias="확인", description="사용자가 다시 볼 한 문장. 규칙으로 바꿀 수 없으면 그 이유")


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


def ask(system, user, schema, log, tries=2):
    # ChatUpstage 에 스키마를 함께 보내 구조화 출력으로 묻고, 스키마에 맞춘 객체를 돌려줍니다
    # 답이 스키마와 맞지 않으면(칸이 빠짐, 정한 값이 아님) 한 번 더 묻고, 그래도 안 되면 ValueError 가 납니다
    model = llm(model=MODEL, temperature=TEMPERATURE, max_tokens=MAX_TOKENS)
    structured = model.with_structured_output(schema, method="json_schema", include_raw=True)
    messages = [SystemMessage(content=system), HumanMessage(content=user)]
    for attempt in range(1, tries + 1):
        result = structured.invoke(messages)
        usage = result["raw"].usage_metadata or {}
        print(f"[Solar 호출] {log}" + (f" (다시 묻기 {attempt - 1})" if attempt > 1 else "")
              + f" 토큰 {usage.get('input_tokens', '?')}+{usage.get('output_tokens', '?')}", flush=True)
        if result["parsed"] is not None:
            return result["parsed"]
        if attempt == tries:
            raise ValueError(f"답이 스키마와 맞지 않습니다: {result['parsing_error']}")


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
    # 분류는 스키마의 Literal 로 6개 중 하나만 받으므로, 예전처럼 정한 값인지 따로 검사하지 않습니다
    data = ask(JUDGE_PROMPT, "\n".join(extra) + "\n\n" + mail_text(mail), Judgment, f"판단: {mail['subject']}")
    return {
        "분류": data.category,
        "근거": data.reason,
        "기한": classifier.parse_deadline(data.deadline),
        "요구 행동": data.action,
        "설명 더 필요": data.needs_detail,
        "요약": [line.strip() for line in data.summary if line.strip()][:3],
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


def clean_line(line):
    # 브리핑 한 줄의 앞 기호(•, -, 숫자.)와 머리말·분류 이름을 지웁니다
    text = re.sub(r"^\s*(?:[•\-*·▶]|\d+[.)])\s*", "", str(line or "")).strip()
    return BRIEF_NOISE.sub("", text).strip()


def brief_mail(mail, kind):
    # 메일 한 통 → (브리핑 글, 답장 필요 여부)
    import mailer

    shown = mailer.display_sender(mail.get("sender"), mail.get("sender_address"))  # 이름, 없으면 메일 아이디
    extra = [f"분류: {mail.get('category')}", f"보낸 사람 표시: {shown}"]
    if mail.get("deadline"):
        extra.append(f"기한: {mail['deadline']:%Y-%m-%d}")
    if mail.get("requested_action"):
        extra.append(f"상대가 바라는 행동: {mail['requested_action']}")
    if mail.get("attachments"):
        extra.append("첨부파일: " + ", ".join(mail["attachments"][:10]))
    # 형식마다 스키마가 달라서(네 칸 / 요점 목록 / 3줄 / 한 줄) 형식에 맞는 스키마로 묻습니다
    data = ask(BRIEF_PROMPT + BRIEF_FORMATS[kind], "\n".join(extra) + "\n\n" + mail_text(mail), BRIEF_SCHEMAS[kind],
               f"브리핑({kind}): {mail['subject']}")
    if kind == "detail":
        parts = []
        for key, title in DETAIL_SECTIONS:
            lines = [clean_line(line) for line in getattr(data, key).splitlines() if clean_line(line)]
            if not lines:
                raise ValueError(f"네 칸 브리핑의 '{title}' 칸이 비어 있습니다")
            parts.append(title + "\n" + "\n".join(f"  {line}" for line in lines))
        briefing = "\n".join(parts)
    elif kind == "normal":
        # 한 줄 요약 → • 요점 3~7줄 → ▶ 할 일 / 기한. 기한은 LLM 이 아니라 분류 때 검증한 값을 씁니다
        points = [clean_line(p) for p in data.points if clean_line(p)][:8]
        head = clean_line(data.head)
        todo = re.sub(r"^할\s*일\s*:\s*", "", clean_line(data.todo))
        if not head or not points:
            raise ValueError("브리핑이 비어 있습니다")
        due = f"{mail['deadline']:%m/%d}({'월화수목금토일'[mail['deadline'].weekday()]})" if mail.get("deadline") else "없음"
        briefing = "\n".join([head] + [f"• {p}" for p in points] + [f"▶ 할 일: {todo or '-'} / 기한: {due}"])
    else:
        lines = data.lines if kind == "summary" else data.line.splitlines()
        limit = {"summary": 3, "oneline": 1}[kind]
        lines = [clean_line(line) for line in lines if clean_line(line)][:limit]
        if not lines:
            raise ValueError("브리핑이 비어 있습니다")
        briefing = "\n".join(lines)
    # 프롬프트로 막아도 메일 주소를 적는 경우가 있어, 보낸 사람 이름(없으면 메일 아이디)으로 바꿉니다
    briefing = EMAIL_ADDRESS.sub(shown, briefing)
    return briefing, data.reply_needed


def generate(mail):
    # 분류가 끝난 메일 한 통 → 브리핑과 (필요하면) 답장 초안. db.save_generated 가 그대로 저장합니다
    #   회신 필요: 브리핑 + 초안 항상 / 일정·요청: 브리핑 + 답장이 필요할 때만 초안
    #   참고·공유: 3줄 요약(분류 때 LLM 이 만든 요약이 있으면 다시 부르지 않음) / 알림·결제: 한 줄
    #   광고·SNS: 없음(내 알림 규칙으로 알림 받기면 한 줄)
    import notify_rules

    kind = briefing_kind(mail)
    if kind == "none" and notify_rules.decide(mail)[0] == "notify":
        kind = "oneline"  # 광고·SNS 라도 내 규칙으로 알림 받기로 한 메일은 알림 카드에 붙일 한 줄 브리핑을 만듭니다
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


def parse_rule(text):
    # 자연어 알림 규칙 → {"sender", "subject", "action"(notify/mute), "note"}. 규칙을 저장할 때 한 번만 부릅니다
    data = ask(RULE_PROMPT, text.strip(), NotifyRule, "알림 규칙 바꾸기")
    action = {"알림 받기": "notify", "알림 끄기": "mute"}[data.action]  # 스키마가 두 값만 받습니다
    sender, subject, note = data.sender.strip(), data.subject.strip(), data.note.strip()
    if not (sender or subject):
        raise ValueError(note or "알림 규칙으로 바꾸지 못했습니다")
    return {"sender": sender, "subject": subject, "action": action, "note": note}


def auto_draft(mail):
    # 사용자가 방향을 주지 않은 자동 답장 초안 → {"초안", "초안 방향", "자료"}
    direction = AUTO_DIRECTION.format(action=mail.get("requested_action") or "메일 본문 참고")
    draft = draft_reply(mail, direction)
    return {"초안": draft["초안"], "초안 방향": direction, "자료": draft["자료"]}


def current_draft(mail):
    return mail.get("working_draft") or mail.get("auto_draft") or ""


def my_name():
    return os.getenv("MY_NAME", "").strip()


def honorific(mail, suggested):
    # 인사에 쓸 상대 이름. Solar 가 고른 이름이 메일(보낸 사람 표시·본문)에 실제로 있을 때만 씁니다(지어낸 이름 방지)
    name = re.sub(r"\s*님$", "", str(suggested or "").strip())
    seen = f"{mail.get('sender') or ''}\n{mail.get('body') or ''}"
    local = (mail.get("sender_address") or "").split("@")[0]
    if not name or "@" in name or len(name) > 20 or name.lower() == local.lower() or name not in seen:
        return ""
    return name


def compose_draft(name, body):
    # 답장 틀: 안녕하세요, ○○님. / 내 이름입니다. / (빈 줄) 본문 (빈 줄) / 감사합니다. / 내 이름 드림.
    me = my_name()
    lines = [REPLY_GREETING.format(name=name) if name else REPLY_GREETING_PLAIN]
    if me:
        lines.append(REPLY_INTRO.format(me=me))
    lines += ["", body.strip(), "", REPLY_CLOSING]
    if me:
        lines.append(REPLY_SIGNATURE.format(me=me))
    return "\n".join(lines)


def split_draft(text):
    # 틀을 붙인 초안 → (상대 이름, 본문). 예전 초안처럼 틀이 없거나 Solar 가 인사·맺음을 넣은 경우도 걷어 냅니다
    lines = [line.rstrip() for line in (text or "").strip().splitlines()]
    name = ""
    if lines:
        found = re.match(r"^안녕하세요[,.!]?\s*(?:(.+?)\s*님[.!]?)?$", lines[0].strip())
        if found:
            name, lines = found.group(1) or "", lines[1:]
    me = my_name()
    while lines and (not lines[0].strip() or (me and lines[0].strip() == REPLY_INTRO.format(me=me))):
        lines = lines[1:]
    while lines and (not lines[-1].strip() or lines[-1].strip() in (REPLY_CLOSING, "감사합니다")
                     or lines[-1].strip().endswith("드림.") or lines[-1].strip().endswith("드림")):
        lines = lines[:-1]
    body = "\n".join(lines).strip()
    # 본문 첫 문장의 '안녕하세요.', 마지막 문장의 '감사합니다.'가 같은 줄에 붙어 있으면 떼어 냅니다(틀과 겹침)
    body = re.sub(r"^안녕하세요[^.!\n]{0,20}[.!]\s*", "", body)
    body = re.sub(r"\s*감사합니다[.!]?$", "", body).strip()
    return name, body


def chat_about_mail(mail, text):
    # Discord 에서 사용자가 한 말 → {"행동", "초안", "분류", "답"}. 무엇을 할지는 discord_bot.py 가 정합니다
    import classifier

    name, body = split_draft(current_draft(mail))
    parts = [f"[원 메일]\n{mail_text(mail)}", f"[분류] {mail.get('category')}",
             f"[브리핑]\n{mail.get('briefing') or '없음'}", f"[지금 답장 초안]\n{body or '없음'}",
             f"[사용자의 말]\n{text}"]
    data = ask(CHAT_PROMPT, "\n\n".join(parts), ChatTurn, f"Discord 대화: {mail['subject']}")
    action = data.action  # 스키마가 네 행동 중 하나만 받습니다
    category = data.category.strip()
    if action == "분류 변경" and category not in classifier.CATEGORIES:
        action = "답변"
    draft = split_draft(data.draft)[1]
    if action == "초안 수정" and not draft:
        action = "답변"
    if draft:
        draft = compose_draft(name, draft)  # 고친 본문에 같은 틀(같은 호칭)을 다시 붙입니다
    return {"행동": action, "초안": draft, "분류": category, "답": data.answer.strip()}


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
        parts.append("[예전 답장 예시]\n" + "\n\n".join(f"(답장 방향: {e['direction']})\n{split_draft(e['body'])[1]}"
                                                     for e in examples))

    names = sorted({c["source"] for c in chunks})
    data = ask(REPLY_PROMPT, "\n\n".join(parts), Reply,
               f"답장 초안: {mail['subject']} (자료 {len(chunks)}개, 예시 {len(examples)}개)")
    if not data.related:
        return {"초안": "", "자료": [], "예시 수": 0}
    used = [name for name in data.used if name in names]  # 찾아 넣은 자료에 실제로 있는 이름만 남깁니다
    body = split_draft(data.body)[1]  # Solar 가 인사·맺음을 넣었어도 걷어 내고 틀을 붙입니다
    draft = compose_draft(honorific(mail, data.name), body) if body else ""
    return {"초안": draft, "자료": used, "예시 수": len(examples)}


def remember_reply(mail, direction, body):
    # 임시보관함에 저장한 답장을 다음 답장의 예시로 쓰도록 DB 에 남깁니다. 임베딩이 실패해도 답장은 저장합니다
    try:
        vector = embed([search_text(mail, direction)], kind="passage")[0]
    except Exception as error:  # noqa: BLE001 - 예시 저장 실패가 발송을 막지 않게 합니다
        print(f"[임베딩 실패] 보낸 답장 예시: {error}", flush=True)
        vector = None
    subject = mail["subject"] if mail["subject"].lower().startswith("re:") else "Re: " + mail["subject"]
    db.save_sent_reply(mail["id"], mail["provider"], mail["sender_address"], subject, direction, body, vector)
