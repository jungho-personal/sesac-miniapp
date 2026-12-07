# Discord 봇: 알림 대상 메일이 오면 내 Discord 로 한 줄 정보를 DM 으로 보내고, 버튼과 대화로 브리핑·초안을 다룹니다.
# 실행: 감시 프로그램(watcher.py)이 DISCORD_BOT_TOKEN 이 있으면 함께 띄웁니다(Railway worker).
#       uv run python discord_bot.py  (봇만 따로 띄웁니다. 시험용)
# - 알림 대상: 회신 필요, 일정·요청, 알림·결제 중 우선순위 높음. 나머지는 보내지 않습니다
# - 버튼: 브리핑 / 답장 초안 / 임시보관함에 저장 / 분류 고치기
# - 대화: 봇 메시지에 답장(Reply)으로 말하면 그 메일, 그냥 말하면 가장 최근에 이야기한 메일을 두고
#   초안 수정, 임시보관함 저장, 분류 변경, 질문 답변을 합니다. 앱은 메일을 보내지 않습니다(임시보관함 저장까지)
# - DISCORD_USER_ID 로 정한 나에게만 DM 을 보내고, 나 말고 다른 사람의 버튼·말에는 답하지 않습니다
import asyncio
import os

import discord
from discord.ext import tasks
from dotenv import load_dotenv

load_dotenv(".env")

import assistant  # noqa: E402
import classifier  # noqa: E402
import db  # noqa: E402
import mailer  # noqa: E402

NOTIFY_SECONDS = 15  # 알림 보낼 메일을 DB 에서 확인하는 간격
DISCORD_LIMIT = 1900  # Discord 메시지 한 통 글자 수 상한(2000)보다 조금 작게
PRIORITY_MARK = {"높음": "🔴", "보통": "🟡", "낮음": "⚪"}
# 바꿀 자리: 알림 대상
NOTIFY_CATEGORIES = {"회신 필요", "일정·요청"}
NOTIFY_HIGH_ONLY = {"알림·결제"}


def log(message):
    print(f"[Discord] {message}", flush=True)


def should_notify(mail):
    category = mail.get("category")
    return category in NOTIFY_CATEGORIES or (category in NOTIFY_HIGH_ONLY and mail.get("priority") == "높음")


def head_line(mail):
    # 알림 한 줄: 우선순위 · 분류 · 계정 / 보낸 사람 / 제목 / 기한·첨부
    account = mailer.PROVIDER_NAMES.get(mail["provider"], mail["provider"])
    lines = [
        f"{PRIORITY_MARK.get(mail['priority'], '')} **{mail['priority']}** · {mail['category']} · {account}",
        f"**보낸 사람** {mail['sender'] or mail['sender_address']}",
        f"**제목** {mail['subject']}",
    ]
    extra = []
    if mail.get("deadline"):
        extra.append(f"기한 {mail['deadline']:%m/%d}")
    if mail.get("attachments"):
        extra.append(f"첨부 {len(mail['attachments'])}개")
    if extra:
        lines.append(" · ".join(extra))
    if mail.get("briefing_kind") == "oneline" and mail.get("briefing"):
        lines.append(f"> {mail['briefing']}")  # 한 줄 브리핑은 알림에 바로 붙입니다
    return "\n".join(lines)


def mail_view(mail, with_brief=True):
    # 메일 하나에 붙는 버튼. custom_id 에 메일 번호를 넣어 봇을 다시 켜도 버튼이 동작합니다
    view = discord.ui.View(timeout=None)
    mail_id = mail["id"]
    if with_brief and mail.get("briefing") and mail.get("briefing_kind") != "oneline":
        view.add_item(discord.ui.Button(label="브리핑", custom_id=f"ip:brief:{mail_id}", style=discord.ButtonStyle.primary))
    if assistant.current_draft(mail):
        view.add_item(discord.ui.Button(label="답장 초안", custom_id=f"ip:draft:{mail_id}"))
        view.add_item(discord.ui.Button(label="임시보관함에 저장", custom_id=f"ip:save:{mail_id}",
                                        style=discord.ButtonStyle.success))
    elif mail.get("category") in classifier.PERSON_CATEGORIES:
        view.add_item(discord.ui.Button(label="답장 초안 만들기", custom_id=f"ip:mkdraft:{mail_id}"))
    view.add_item(discord.ui.Select(
        custom_id=f"ip:cat:{mail_id}", placeholder="분류 고치기",
        options=[discord.SelectOption(label=name, default=name == mail.get("category")) for name in classifier.CATEGORIES],
    ))
    return view


def draft_text(mail, note=""):
    account = mailer.PROVIDER_NAMES.get(mail["provider"], mail["provider"])
    draft = assistant.current_draft(mail)
    room = DISCORD_LIMIT - 200 - len(note)
    body = draft if len(draft) <= room else draft[:room] + "…(잘림)"
    return (f"✉️ **답장 초안** · {account} 임시보관함에 저장 · 받는 사람 {mail['sender_address']}\n"
            f"```\n{body}\n```\n{note}이 메시지에 답장(Reply)으로 고칠 점을 적으면 고쳐 드립니다.")


def cut(text):
    return text if len(text) <= DISCORD_LIMIT else text[:DISCORD_LIMIT] + "…(잘림)"


def save_to_drafts(mail, user_text=""):
    # 지금 초안을 받은 계정의 임시보관함에 저장합니다(보내지 않음). 저장한 폴더 이름을 돌려줍니다
    body = assistant.current_draft(mail)
    if not body:
        raise ValueError("저장할 초안이 없습니다")
    folder = mailer.save_draft_for(mailer.item_from_row(mail), body)
    try:
        assistant.remember_reply(mail, mail.get("auto_draft_direction") or "Discord 에서 고친 답장", body)
    except Exception as error:  # noqa: BLE001 - 예시 기록 실패가 저장을 막지 않게 합니다
        log(f"보낸 답장 기록 실패: {type(error).__name__}")
    db.log_discord(mail["id"], "save", user_text, "", body)
    return folder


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

    async def on_ready(self):
        self.owner = await self.fetch_user(self.owner_id)
        log(f"접속했습니다: {self.user} → 알림 받을 사람 {self.owner.name}")

    async def send_about(self, target, mail, text, view=None):
        # 메일 이야기를 보내고, 그 메시지가 어느 메일인지 기록합니다(답장으로 대화할 때 씁니다)
        message = await target.send(cut(text), view=view) if view else await target.send(cut(text))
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
        for mail in mails:
            if not should_notify(mail):
                await asyncio.to_thread(db.set_notify, mail["id"], "none")
                continue
            try:
                await self.send_about(self.owner, mail, "📬 새 메일\n" + head_line(mail), mail_view(mail))
            except discord.HTTPException as error:
                log(f"알림 보내기 실패(다음에 다시 시도): {error}")
                return
            await asyncio.to_thread(db.set_notify, mail["id"], "sent")
            log(f"알림 보냄: {mail['category']} / {mail['priority']} / {mail['subject']}")

    @notify_loop.before_loop
    async def before_notify(self):
        await self.wait_until_ready()

    async def on_interaction(self, interaction):
        custom_id = (interaction.data or {}).get("custom_id", "")
        if not custom_id.startswith("ip:"):
            return
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("이 버튼은 메일함 주인만 쓸 수 있습니다.", ephemeral=True)
            return
        _, action, mail_id = custom_id.split(":")
        await interaction.response.defer()  # 3초 안에 답해야 하므로 먼저 "처리 중"으로 둡니다
        channel = interaction.channel
        try:
            mail = await asyncio.to_thread(db.get_mail, int(mail_id))
            if mail is None:
                await channel.send("이 메일을 DB 에서 찾지 못했습니다.")
            elif action == "brief":
                await self.send_about(channel, mail, f"📝 **브리핑** · {mail['subject']}\n{mail['briefing']}",
                                      mail_view(mail, with_brief=False))
            elif action == "draft":
                await self.send_about(channel, mail, draft_text(mail), mail_view(mail, with_brief=False))
            elif action == "mkdraft":
                fresh = await asyncio.to_thread(make_draft, mail)
                await self.send_about(channel, fresh, draft_text(fresh), mail_view(fresh, with_brief=False))
            elif action == "save":
                folder = await asyncio.to_thread(save_to_drafts, mail, "(버튼)")
                await self.send_about(channel, mail, f"✅ 임시보관함({folder})에 저장했습니다. 메일함에서 확인하고 직접 보내 주세요.")
            elif action == "cat":
                category = interaction.data["values"][0]
                if category == mail["category"]:
                    await channel.send(f"이미 {category} 로 분류된 메일입니다.")
                else:
                    await self.reclassified(channel, mail, category, "(분류 고치기 메뉴)")
        except Exception as error:  # noqa: BLE001 - 무엇이 실패했는지 Discord 에 알립니다(원문은 로그에만)
            log(f"버튼 처리 실패 {custom_id}: {type(error).__name__}: {error}")
            await channel.send("처리하지 못했습니다. 잠시 뒤 다시 눌러 주세요.")

    async def reclassified(self, channel, mail, category, user_text):
        old = mail["category"]
        fresh = await asyncio.to_thread(change_category, mail, category, user_text)
        text = f"🏷️ 분류를 **{old} → {category}** 로 고쳤습니다(우선순위 {fresh['priority']})."
        if fresh.get("briefing"):
            text += f"\n📝 새 브리핑\n{fresh['briefing']}"
        await self.send_about(channel, fresh, text, mail_view(fresh, with_brief=False))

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
            note = f"{result['답']}\n" if result["답"] else ""
            await self.send_about(channel, fresh, draft_text(fresh, note), mail_view(fresh, with_brief=False))
        elif action == "저장":
            if not assistant.current_draft(mail):
                await self.send_about(channel, mail, "이 메일에는 아직 답장 초안이 없습니다. 어떤 답장을 쓸지 말씀해 주세요.")
                return
            folder = await asyncio.to_thread(save_to_drafts, mail, text)
            await self.send_about(channel, mail, f"✅ 임시보관함({folder})에 저장했습니다. 메일함에서 확인하고 직접 보내 주세요.")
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
