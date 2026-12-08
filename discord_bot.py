# Discord 봇: 알림 대상 메일이 오면 내 Discord 로 한 줄 정보를 DM 으로 보내고, 버튼과 대화로 브리핑·초안을 다룹니다.
# 실행: 감시 프로그램(watcher.py)이 DISCORD_BOT_TOKEN 이 있으면 함께 띄웁니다(Railway worker).
#       uv run python discord_bot.py  (봇만 따로 띄웁니다. 시험용)
# - 알림 대상: 회신 필요, 일정·요청, 알림·결제 중 우선순위 높음. 나머지는 보내지 않습니다
#   단, 내 알림 규칙(notify_rules.py, 알림 규칙 화면)에 걸리면 그 규칙(알림 받기 / 끄기)을 먼저 따릅니다
# - 메시지 모양: 알림·브리핑·초안은 Embed(우선순위 색 띠). 보낸 사람은 이름만(없으면 메일 아이디)
# - 버튼: 초안 보기(또는 초안 만들기) / 브리핑 / 분류 고치기. 임시보관함에 저장은 초안 메시지에만 둡니다
# - 대화: 봇 메시지에 답장(Reply)으로 말하면 그 메일, 그냥 말하면 가장 최근에 이야기한 메일을 두고
#   초안 수정, 임시보관함 저장, 분류 변경, 질문 답변을 합니다. 앱은 메일을 보내지 않습니다(임시보관함 저장까지)
# - 업무 시간(rules.json "work_hours", 기본 평일 08~18시, 공휴일 제외) 밖에는 알림을 미루고(later),
#   업무일 아침 8시에 "아침 정리" 한 통으로 모아 보냅니다. 알림·결제 중 우선순위 높음은 시간 밖에도 바로 보냅니다
#   아침 정리의 고르기 메뉴(custom_id ip:pick:0, 고른 값 = 메일 id)로 메일을 고르면 기존 알림 카드와 버튼이 옵니다
# - DISCORD_USER_ID 로 정한 나에게만 DM 을 보내고, 나 말고 다른 사람의 버튼·말에는 답하지 않습니다
import asyncio
import os
from datetime import date, datetime

import discord
from discord.ext import tasks
from dotenv import load_dotenv

load_dotenv(".env")

import assistant  # noqa: E402
import classifier  # noqa: E402
import db  # noqa: E402
import mailer  # noqa: E402
import notify_rules  # noqa: E402
import worktime  # noqa: E402

NOTIFY_SECONDS = 15  # 알림 보낼 메일을 DB 에서 확인하는 간격
DIGEST_CHECK_SECONDS = 60  # 아침 정리를 보낼 때인지 확인하는 간격
DIGEST_MENU_LIMIT = 25  # Discord 고르기 메뉴 한 개에 넣을 수 있는 최대 항목 수
DISCORD_LIMIT = 1900  # Discord 메시지 한 통 글자 수 상한(2000)보다 조금 작게
PRIORITY_MARK = {"높음": "🔴", "보통": "🟡", "낮음": "⚪"}
PRIORITY_COLOR = {"높음": 0xE03E3E, "보통": 0xE5B53A, "낮음": 0x8A8F98}  # Embed 왼쪽 색 띠
WEEKDAYS = "월화수목금토일"
REPLY_HINT = "이 메시지에 답장(Reply)으로 고칠 점을 적으면 고쳐 드립니다."
# 바꿀 자리: 알림 대상
NOTIFY_CATEGORIES = {"회신 필요", "일정·요청"}
NOTIFY_HIGH_ONLY = {"알림·결제"}


def log(message):
    print(f"[Discord] {message}", flush=True)


def notify_decision(mail):
    # (알릴지, 내 규칙 설명). 내 알림 규칙(notify_rules)이 먼저, 걸리는 규칙이 없으면 분류·우선순위 기준
    action, rule = notify_rules.decide(mail)
    if action:
        return action == "notify", rule
    category = mail.get("category")
    return category in NOTIFY_CATEGORIES or (category in NOTIFY_HIGH_ONLY and mail.get("priority") == "높음"), None


def should_notify(mail):
    return notify_decision(mail)[0]


def account_name(mail):
    return mailer.PROVIDER_NAMES.get(mail["provider"], mail["provider"])


def sender_name(mail):
    return mailer.display_sender(mail.get("sender"), mail.get("sender_address"))


def deadline_text(deadline):
    # 기한 → "12/09(수) · D-2", 오늘이면 "D-day", 지났으면 "기한 지남"
    left = (deadline - datetime.now(assistant.KST).date()).days
    when = "D-day" if left == 0 else (f"D-{left}" if left > 0 else "기한 지남")
    return f"{deadline:%m/%d}({WEEKDAYS[deadline.weekday()]}) · {when}"


def mail_embed(mail, title_prefix="", description=""):
    # 메일 하나를 보여 주는 Embed: 우선순위 색 띠, 위에 우선순위·분류, 큰 글씨 제목, 아래에 보낸 사람·계정·기한·첨부 칸
    priority = mail.get("priority") or "낮음"
    embed = discord.Embed(title=cut(title_prefix + (mail.get("subject") or "(제목 없음)"), 256),
                          description=cut(description, 4000) if description else None,
                          color=PRIORITY_COLOR.get(priority, PRIORITY_COLOR["낮음"]))
    embed.set_author(name=f"{PRIORITY_MARK.get(priority, '')} {priority} · {mail.get('category') or '분류 중'}")
    return embed


def notify_embed(mail):
    # 새 메일 알림: 칸으로 보낸 사람 / 계정 / 기한 / 첨부. 한 줄 브리핑(알림·결제)은 본문에 바로 붙입니다
    oneline = mail["briefing"] if mail.get("briefing_kind") == "oneline" and mail.get("briefing") else ""
    embed = mail_embed(mail, description=oneline)
    embed.add_field(name="보낸 사람", value=cut(sender_name(mail), 1000))
    embed.add_field(name="계정", value=account_name(mail))
    embed.add_field(name="​", value="​")  # 한 줄에 두 칸씩 보이게 빈칸을 넣습니다
    embed.add_field(name="기한", value=deadline_text(mail["deadline"]) if mail.get("deadline") else "없음")
    attachments = mail.get("attachments") or []
    embed.add_field(name="첨부", value=f"{len(attachments)}개" if attachments else "없음")
    embed.add_field(name="​", value="​")
    return embed


def notify_text(mail):
    # 휴대폰 알림에 보일 한 줄(Embed 만 있으면 알림 미리보기가 비어 보입니다)
    return f"📬 새 메일 · {PRIORITY_MARK.get(mail['priority'], '')} {mail['subject']}"


def brief_embed(mail):
    return mail_embed(mail, "📝 ", discord.utils.escape_markdown(mail.get("briefing") or "브리핑이 없습니다."))


def mail_view(mail, on_draft=False):
    # 메일 메시지마다 같은 줄의 버튼: [브리핑] [초안 보기 / 초안 만들기] [분류 고치기]
    # 초안 메시지(on_draft)에서는 [초안 보기] 자리에 [임시보관함에 저장]을 둡니다(초안을 본 뒤에만 저장)
    # custom_id 에 메일 번호를 넣어(ip:<행동>:<메일 id>) 봇을 다시 켜도 버튼이 동작합니다
    view = discord.ui.View(timeout=None)
    mail_id = mail["id"]
    if assistant.current_draft(mail):
        if on_draft:
            view.add_item(discord.ui.Button(label="임시보관함에 저장", emoji="📥", custom_id=f"ip:save:{mail_id}",
                                            style=discord.ButtonStyle.success))
        else:
            view.add_item(discord.ui.Button(label="초안 보기", emoji="✉️", custom_id=f"ip:draft:{mail_id}",
                                            style=discord.ButtonStyle.primary))
    elif mail.get("category") in classifier.PERSON_CATEGORIES:
        view.add_item(discord.ui.Button(label="초안 만들기", emoji="✍️", custom_id=f"ip:mkdraft:{mail_id}"))
    if mail.get("briefing") and mail.get("briefing_kind") != "oneline":
        view.add_item(discord.ui.Button(label="브리핑", emoji="📝", custom_id=f"ip:brief:{mail_id}"))
    view.add_item(discord.ui.Select(
        custom_id=f"ip:cat:{mail_id}", placeholder="🏷️ 분류 고치기",
        options=[discord.SelectOption(label=name, default=name == mail.get("category")) for name in classifier.CATEGORIES],
    ))
    return view


def cc_text(mail):
    # 전체 답장으로 참조에 들어갈 사람(아이디로 표시). 없으면 "없음"
    cc = mailer.reply_cc(mailer.item_from_row(mail))
    return f"{len(cc)}명 · " + ", ".join(mailer.display_sender(a) for a in cc) if cc else "없음"


def draft_embed(mail):
    # 답장 초안: 본문은 메일처럼 줄바꿈을 살려 보여 주고, 저장할 곳·받는 사람·제목을 칸으로 둡니다
    subject = mail["subject"] if mail["subject"].lower().startswith("re:") else "Re: " + mail["subject"]
    body = discord.utils.escape_markdown(assistant.current_draft(mail))
    embed = discord.Embed(title="✉️ 답장 초안", description=cut(body, 4000),
                          color=PRIORITY_COLOR.get(mail.get("priority"), PRIORITY_COLOR["낮음"]))
    embed.add_field(name="저장할 곳", value=f"{account_name(mail)} 임시보관함")
    embed.add_field(name="받는 사람", value=cut(sender_name(mail), 1000))
    embed.add_field(name="참조", value=cut(cc_text(mail), 1000))
    embed.add_field(name="제목", value=cut(subject, 1000), inline=False)
    embed.set_footer(text=REPLY_HINT + " 메일은 보내지 않고 임시보관함에 저장만 합니다.")
    return embed


def digest_pending():
    # 오늘 아침 정리를 보낼 때가 됐는데 아직 안 보냈으면 True(그동안 온 메일은 하나씩 알리지 않고 아침 정리에 넣습니다)
    day = worktime.digest_due()
    return day is not None and not db.digest_sent(day)


def _sort_key(mail):
    # 우선순위 높은 것 먼저, 같으면 기한 빠른 것, 그다음 받은 순
    rank = {"높음": 0, "보통": 1, "낮음": 2}.get(mail.get("priority"), 3)
    return rank, mail.get("deadline") or date.max, mail.get("received_at") or datetime.min.replace(tzinfo=assistant.KST)


def is_imminent(mail, today):
    # 기한 임박: 기한이 지났거나 영업일 기준 high_within_business_days(기본 2일) 이내
    deadline = mail.get("deadline")
    if not deadline:
        return False
    within = classifier.rules()["priority"]["high_within_business_days"]
    return deadline < today or classifier.business_days_between(today, deadline) <= within


def build_digest(mails, day, start, end):
    # 아침 정리 한 통: 기한 임박 → 회신 필요 → 일정·요청 → 알림·결제(높음) 순으로 번호를 매겨 보여 주고,
    # 나머지(참고·공유, 알림·결제 낮음·보통, 광고·SNS)는 건수만. 번호 붙은 메일은 아래 고르기 메뉴로 기존 카드(버튼)를 엽니다
    notify = [m for m in mails if should_notify(m)]
    urgent_sent = [m for m in notify if m.get("notify_status") == "sent" and worktime.is_urgent(m)]  # 밤사이 바로 알린 급한 메일
    listed = sorted((m for m in notify if m.get("notify_status") != "sent"), key=_sort_key)
    others = [m for m in mails if not should_notify(m)]
    imminent = [m for m in listed if is_imminent(m, day)]
    sections = [("⏰ 기한 임박", imminent)]
    for title, category in (("✉️ 회신 필요", "회신 필요"), ("📅 일정·요청", "일정·요청"), ("🔔 알림·결제", "알림·결제")):
        sections.append((title, [m for m in listed if m.get("category") == category and m not in imminent]))

    lines = [f"{worktime.day_text(start.date())} {start:%H:%M} ~ {worktime.day_text(end.date())} {end:%H:%M} · 받은 메일 {len(mails)}통"]
    ordered = []
    for title, items in sections:
        if not items:
            continue
        lines += ["", f"**{title} ({len(items)})**"]
        for mail in items:
            ordered.append(mail)
            parts = [discord.utils.escape_markdown(sender_name(mail))]
            if title == "⏰ 기한 임박":
                parts.append(mail.get("category") or "")
            if mail.get("deadline"):
                parts.append(deadline_text(mail["deadline"]))
            if assistant.current_draft(mail):
                parts.append("초안 있음")
            subject = discord.utils.escape_markdown(cut(mail.get("subject") or "(제목 없음)", 80))
            lines.append(f"{len(ordered)}. {PRIORITY_MARK.get(mail.get('priority'), '')} {subject} · {' · '.join(parts)}")
    if not ordered:
        lines += ["", "답하거나 챙길 메일이 없습니다."]

    count = lambda names: sum(m.get("category") in names for m in others)  # noqa: E731
    rest = [f"📄 참고·공유 {count({'참고·공유'})}통", f"🔔 알림·결제 {count({'알림·결제'})}통",
            f"📢 광고·SNS {count({'광고·프로모션', 'SNS·커뮤니티'})}통"]
    lines += ["", " · ".join(rest)]
    if urgent_sent:
        lines.append(f"🚨 밤사이 바로 알린 급한 메일 {len(urgent_sent)}통")

    priorities = {m.get("priority") for m in ordered}
    color = next((PRIORITY_COLOR[p] for p in ("높음", "보통") if p in priorities), PRIORITY_COLOR["낮음"])
    embed = discord.Embed(title=f"🌅 아침 정리 · {worktime.day_text(day)}", description=cut("\n".join(lines), 4000), color=color)
    view = None
    if ordered:
        footer = "아래 메뉴에서 메일을 고르면 초안 보기·브리핑·분류 고치기 버튼이 있는 카드가 옵니다."
        if len(ordered) > DIGEST_MENU_LIMIT:
            footer += f" 메뉴에는 앞 {DIGEST_MENU_LIMIT}통만 있습니다."
        embed.set_footer(text=footer)
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Select(
            custom_id="ip:pick:0", placeholder="📬 메일 골라 보기",
            options=[discord.SelectOption(
                label=cut(f"{n}. {PRIORITY_MARK.get(m.get('priority'), '')} {m.get('subject') or '(제목 없음)'}", 100),
                description=cut(f"{m.get('category')} · {sender_name(m)}", 100), value=str(m["id"]))
                for n, m in enumerate(ordered[:DIGEST_MENU_LIMIT], 1)],
        ))

    head = [f"{title.split(' ', 1)[1]} {len(items)}" for title, items in sections if items]
    text = "🌅 아침 정리 · " + (" · ".join(head) if head else "챙길 메일 없음")
    return {"text": text, "embed": embed, "view": view,
            "notify_ids": [m["id"] for m in listed], "other_ids": [m["id"] for m in others]}


def cut(text, limit=DISCORD_LIMIT):
    return text if len(text) <= limit else text[: limit - 5] + "…(잘림)"


def save_to_drafts(mail, user_text=""):
    # 지금 초안을 받은 계정의 임시보관함에 저장합니다(보내지 않음). (폴더 이름, 메일함에서 여는 링크)를 돌려줍니다
    body = assistant.current_draft(mail)
    if not body:
        raise ValueError("저장할 초안이 없습니다")
    folder, link = mailer.save_draft_info(mailer.item_from_row(mail), body)
    try:
        assistant.remember_reply(mail, mail.get("auto_draft_direction") or "Discord 에서 고친 답장", body)
    except Exception as error:  # noqa: BLE001 - 예시 기록 실패가 저장을 막지 않게 합니다
        log(f"보낸 답장 기록 실패: {type(error).__name__}")
    db.log_discord(mail["id"], "save", user_text, "", body)
    return folder, link


def saved_message(mail, folder, link):
    # 저장 완료 안내와 "메일함에서 열기" 링크 버튼(누르면 브라우저로 메일함 웹이 열립니다. 자동으로 옮겨 가지는 않음)
    account = account_name(mail)
    text = f"✅ {account} 임시보관함({folder})에 저장했습니다. 메일함에서 확인하고 직접 보내 주세요."
    if not link:
        return text, None
    view = discord.ui.View(timeout=None)
    label = "Gmail 에서 이 초안 열기" if mail["provider"] == "gmail" else f"{account} 임시보관함 열기"
    view.add_item(discord.ui.Button(label=label, emoji="📬", url=link))
    return text, view


def make_draft(mail):
    # 초안이 없던 메일에 자동 초안을 만듭니다(참고 자료와 예전 답장을 찾아 씀)
    result = assistant.auto_draft(mail)
    if not result["초안"]:
        raise ValueError("초안을 만들지 못했습니다")
    db.set_working_draft(mail["id"], result["초안"])
    db.log_discord(mail["id"], "draft_edit", "(답장 초안 만들기 버튼)", "", result["초안"])
    return db.get_mail(mail["id"])


def change_category(mail, category, user_text=""):
    # 분류를 고치고, 우선순위를 다시 계산하고, 새 분류에 맞춰 브리핑·초안을 다시 만듭니다
    level, why = classifier.priority(category, classifier.signals(mail), mail.get("received_at"), mail.get("deadline"))
    db.correct_category(mail["id"], category, level, [f"Discord 에서 사용자가 {mail['category']} → {category} 로 고침"] + why)
    db.log_discord(mail["id"], "reclassify", user_text, mail["category"], category)
    fresh = db.get_mail(mail["id"])
    try:
        db.save_generated(mail["id"], assistant.generate(fresh))
    except Exception as error:  # noqa: BLE001 - 실패하면 감시 프로그램이 다시 만듭니다
        log(f"분류 변경 후 다시 만들기 실패: {type(error).__name__}")
        db.reset_generated(mail["id"])
    return db.get_mail(mail["id"])


class InboxPilotBot(discord.Client):
    def __init__(self, owner_id):
        super().__init__(intents=discord.Intents.default())  # DM 의 글은 메시지 내용 권한 없이도 읽힙니다
        self.owner_id = owner_id
        self.owner = None

    async def setup_hook(self):
        self.notify_loop.start()
        self.digest_loop.start()

    async def on_ready(self):
        self.owner = await self.fetch_user(self.owner_id)
        log(f"접속했습니다: {self.user} → 알림 받을 사람 {self.owner.name}")

    async def send_about(self, target, mail, text=None, view=None, embed=None):
        # 메일 이야기를 보내고, 그 메시지가 어느 메일인지 기록합니다(답장으로 대화할 때 씁니다)
        extra = {"view": view} if view else {}
        if embed is not None:
            extra["embed"] = embed
        message = await target.send(cut(text) if text else None, **extra)
        await asyncio.to_thread(db.remember_discord_message, message.id, mail["id"])
        return message

    @tasks.loop(seconds=NOTIFY_SECONDS)
    async def notify_loop(self):
        if self.owner is None:
            return
        try:
            mails = await asyncio.to_thread(db.pending_notifications)
        except Exception as error:  # noqa: BLE001 - DB 가 잠깐 끊겨도 다음에 다시 봅니다
            log(f"알림 확인 실패: {type(error).__name__}")
            return
        work_time = await asyncio.to_thread(worktime.is_work_time) and not await asyncio.to_thread(digest_pending)
        for mail in mails:
            notify, rule = await asyncio.to_thread(notify_decision, mail)
            if not notify:
                await asyncio.to_thread(db.set_notify, mail["id"], "none", rule)
                if rule:
                    log(f"{rule} → 알리지 않음: {mail['subject']}")
                continue
            if not work_time and not worktime.is_urgent(mail):
                # 업무 시간 밖: 알림을 미뤄 아침 정리에 넣습니다(보안 알림·결제 실패만 바로 보냄)
                await asyncio.to_thread(db.set_notify, mail["id"], "later", rule)
                log(f"업무 시간 밖이라 아침 정리로 미룸: {mail['category']} / {mail['subject']}")
                continue
            try:
                await self.send_about(self.owner, mail, notify_text(mail), mail_view(mail), notify_embed(mail))
            except discord.HTTPException as error:
                log(f"알림 보내기 실패(다음에 다시 시도): {error}")
                return
            await asyncio.to_thread(db.set_notify, mail["id"], "sent", rule)
            log(f"알림 보냄{' (' + rule + ')' if rule else ''}: {mail['category']} / {mail['priority']} / {mail['subject']}")

    @notify_loop.before_loop
    async def before_notify(self):
        await self.wait_until_ready()

    @tasks.loop(seconds=DIGEST_CHECK_SECONDS)
    async def digest_loop(self):
        # 업무일 digest_at(기본 08:00)이 지났고 오늘 아침 정리를 아직 안 보냈으면 보냅니다
        if self.owner is None:
            return
        try:
            day = await asyncio.to_thread(worktime.digest_due)
            if day is None or await asyncio.to_thread(db.digest_sent, day):
                return
            start, end = await asyncio.to_thread(worktime.digest_window, day)
            mails = await asyncio.to_thread(db.digest_mails, start, end)
            digest = await asyncio.to_thread(build_digest, mails, day, start, end)  # 내 규칙을 DB 에서 읽음
            extra = {"view": digest["view"]} if digest["view"] else {}
            await self.owner.send(digest["text"], embed=digest["embed"], **extra)
        except Exception as error:  # noqa: BLE001 - DB·Discord 가 잠깐 끊겨도 다음 확인 때 다시 보냅니다
            log(f"아침 정리 실패(다시 시도): {type(error).__name__}: {error}")
            return
        await asyncio.to_thread(db.record_digest, day, digest["notify_ids"], digest["other_ids"])
        log(f"아침 정리 보냄: {day} / 메일 {len(mails)}통(알림 대상 {len(digest['notify_ids'])})")

    @digest_loop.before_loop
    async def before_digest(self):
        await self.wait_until_ready()

    async def on_interaction(self, interaction):
        custom_id = (interaction.data or {}).get("custom_id", "")
        if not custom_id.startswith("ip:"):
            return
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("이 버튼은 메일함 주인만 쓸 수 있습니다.", ephemeral=True)
            return
        _, action, mail_id = custom_id.split(":")
        if action == "pick":  # 아침 정리의 고르기 메뉴: 고른 값이 메일 id 입니다
            mail_id = interaction.data["values"][0]
        await interaction.response.defer()  # 3초 안에 답해야 하므로 먼저 "처리 중"으로 둡니다
        channel = interaction.channel
        try:
            mail = await asyncio.to_thread(db.get_mail, int(mail_id))
            if mail is None:
                await channel.send("이 메일을 DB 에서 찾지 못했습니다.")
            elif action == "pick":
                await self.send_about(channel, mail, view=mail_view(mail), embed=notify_embed(mail))
            elif action == "brief":
                await self.send_about(channel, mail, view=mail_view(mail), embed=brief_embed(mail))
            elif action == "draft":
                await self.send_draft(channel, mail)
            elif action == "mkdraft":
                fresh = await asyncio.to_thread(make_draft, mail)
                await self.send_draft(channel, fresh)
            elif action == "save":
                saved = await asyncio.to_thread(save_to_drafts, mail, "(버튼)")
                await self.send_about(channel, mail, *saved_message(mail, *saved))
            elif action == "cat":
                category = interaction.data["values"][0]
                if category == mail["category"]:
                    await channel.send(f"이미 {category} 로 분류된 메일입니다.")
                else:
                    await self.reclassified(channel, mail, category, "(분류 고치기 메뉴)")
        except Exception as error:  # noqa: BLE001 - 무엇이 실패했는지 Discord 에 알립니다(원문은 로그에만)
            log(f"버튼 처리 실패 {custom_id}: {type(error).__name__}: {error}")
            await channel.send("처리하지 못했습니다. 잠시 뒤 다시 눌러 주세요.")

    async def send_draft(self, channel, mail, note=""):
        # 초안 메시지. note(고친 점 안내)는 Embed 위에 한 줄로 보입니다
        text = f"✏️ {note}" if note else None
        await self.send_about(channel, mail, text, mail_view(mail, on_draft=True), draft_embed(mail))

    async def reclassified(self, channel, mail, category, user_text):
        old = mail["category"]
        fresh = await asyncio.to_thread(change_category, mail, category, user_text)
        text = f"🏷️ 분류를 **{old} → {category}** 로 고쳤습니다(우선순위 {fresh['priority']})."
        embed = brief_embed(fresh) if fresh.get("briefing") else None
        await self.send_about(channel, fresh, text, mail_view(fresh), embed)

    async def on_message(self, message):
        if message.author.bot or message.author.id != self.owner_id or message.guild is not None:
            return  # 나에게서 온 DM 만 받습니다
        text = message.content.strip()
        if not text:
            return
        mail_id = None
        if message.reference and message.reference.message_id:
            mail_id = await asyncio.to_thread(db.mail_for_discord_message, message.reference.message_id)
        if mail_id is None:
            mail_id = await asyncio.to_thread(db.last_discord_mail)
        mail = await asyncio.to_thread(db.get_mail, mail_id) if mail_id else None
        if mail is None:
            await message.channel.send("어느 메일 이야기인지 모르겠습니다. 알림 메시지에 답장(Reply)으로 적어 주세요.")
            return
        async with message.channel.typing():
            try:
                result = await asyncio.to_thread(assistant.chat_about_mail, mail, text)
                await self.handle_chat(message.channel, mail, text, result)
            except Exception as error:  # noqa: BLE001
                log(f"대화 처리 실패: {type(error).__name__}: {error}")
                await message.channel.send("처리하지 못했습니다. 잠시 뒤 다시 말씀해 주세요.")

    async def handle_chat(self, channel, mail, text, result):
        action = result["행동"]
        if action == "초안 수정":
            before = assistant.current_draft(mail)
            await asyncio.to_thread(db.set_working_draft, mail["id"], result["초안"])
            await asyncio.to_thread(db.log_discord, mail["id"], "draft_edit", text, before, result["초안"])
            fresh = await asyncio.to_thread(db.get_mail, mail["id"])
            await self.send_draft(channel, fresh, result["답"])
        elif action == "저장":
            if not assistant.current_draft(mail):
                await self.send_about(channel, mail, "이 메일에는 아직 답장 초안이 없습니다. 어떤 답장을 쓸지 말씀해 주세요.")
                return
            saved = await asyncio.to_thread(save_to_drafts, mail, text)
            await self.send_about(channel, mail, *saved_message(mail, *saved))
        elif action == "분류 변경":
            if result["분류"] == mail["category"]:
                await self.send_about(channel, mail, f"이미 {mail['category']} 로 분류된 메일입니다.")
            else:
                await self.reclassified(channel, mail, result["분류"], text)
        else:
            await asyncio.to_thread(db.log_discord, mail["id"], "answer", text, "", result["답"])
            await self.send_about(channel, mail, result["답"] or "무엇을 도와드릴지 다시 말씀해 주세요.")


def settings():
    # (토큰, 내 Discord 사용자 번호). 없으면 (None, None)
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    owner = os.getenv("DISCORD_USER_ID", "").strip()
    if not token or not owner.isdigit():
        return None, None
    return token, int(owner)


def run():
    token, owner = settings()
    if not token:
        print("DISCORD_BOT_TOKEN, DISCORD_USER_ID 가 없어 Discord 봇을 띄우지 않습니다.", flush=True)
        return
    InboxPilotBot(owner).run(token, log_handler=None)


if __name__ == "__main__":
    db.init_db()
    run()
