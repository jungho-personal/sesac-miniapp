# Railway PostgreSQL(pgvector)에 메일, 분류 결과, 참고 자료, 보낸 답장을 저장하고 읽는 함수입니다.
# 접속 주소는 .env(배포에서는 Railway 변수)의 DATABASE_URL 에서 읽습니다.
# 다른 프로젝트와 같은 DB 를 쓰므로 모든 표는 inboxpilot 스키마 안에만 만듭니다.
import json
import os

import psycopg
from psycopg.rows import dict_row

from solar import EMBED_DIM

SCHEMA = "inboxpilot"

SCHEMA_SQL = f"""
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS {SCHEMA};

-- 계정마다 마지막으로 처리한 메일 번호(UID). 다음에는 이 번호 뒤의 새 메일만 내려받습니다
CREATE TABLE IF NOT EXISTS {SCHEMA}.mail_sync (
    provider    text PRIMARY KEY,
    uidvalidity bigint NOT NULL,
    last_uid    bigint NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- 받은 메일과 Solar 분류 결과
CREATE TABLE IF NOT EXISTS {SCHEMA}.mails (
    id             bigserial PRIMARY KEY,
    provider       text NOT NULL,
    uidvalidity    bigint NOT NULL,
    uid            bigint NOT NULL,
    message_id     text NOT NULL DEFAULT '',
    references_    text NOT NULL DEFAULT '',
    sender         text NOT NULL DEFAULT '',
    sender_address text NOT NULL DEFAULT '',
    subject        text NOT NULL DEFAULT '',
    received_at    timestamptz,
    body           text NOT NULL DEFAULT '',
    category       text,
    priority       text,
    reason         text,
    summary        jsonb,
    analyzed_at    timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider, uidvalidity, uid)
);
CREATE INDEX IF NOT EXISTS mails_received_idx ON {SCHEMA}.mails (received_at DESC);

-- 참고 자료 조각과 임베딩(knowledge/ 폴더의 .md 파일)
CREATE TABLE IF NOT EXISTS {SCHEMA}.knowledge (
    id          bigserial PRIMARY KEY,
    source      text NOT NULL,
    file_hash   text NOT NULL,
    chunk_index int NOT NULL,
    content     text NOT NULL,
    embedding   vector({EMBED_DIM}) NOT NULL,
    UNIQUE (source, chunk_index)
);

-- 내가 쓴 답장(임시보관함에 저장한 초안 포함). 비슷한 메일에 답할 때 예시로 씁니다
CREATE TABLE IF NOT EXISTS {SCHEMA}.sent_replies (
    id         bigserial PRIMARY KEY,
    mail_id    bigint REFERENCES {SCHEMA}.mails (id) ON DELETE SET NULL,
    provider   text NOT NULL,
    to_address text NOT NULL,
    subject    text NOT NULL,
    direction  text NOT NULL,
    body       text NOT NULL,
    embedding  vector({EMBED_DIM}),
    sent_at    timestamptz NOT NULL DEFAULT now()
);
-- saved_as: draft(임시보관함에 저장) 또는 sent(앱에서 바로 보냄, 예전 방식)
ALTER TABLE {SCHEMA}.sent_replies ADD COLUMN IF NOT EXISTS saved_as text NOT NULL DEFAULT 'sent';

-- 2차: 여러 폴더 수집. 폴더마다 마지막으로 처리한 메일 번호를 따로 둡니다(UID 는 폴더 안에서만 유일)
CREATE TABLE IF NOT EXISTS {SCHEMA}.folder_sync (
    provider    text NOT NULL,
    folder      text NOT NULL,
    uidvalidity bigint NOT NULL,
    last_uid    bigint NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (provider, folder)
);
-- 1차의 계정별 기록(mail_sync)은 받은편지함 기록으로 옮겨 이어서 받습니다
INSERT INTO {SCHEMA}.folder_sync (provider, folder, uidvalidity, last_uid)
    SELECT provider, 'INBOX', uidvalidity, last_uid FROM {SCHEMA}.mail_sync
    ON CONFLICT (provider, folder) DO NOTHING;

-- 메일이 있는 폴더, 받은/보낸 구분, 같은 메일을 가리는 값, 분류 규칙에 쓸 정보
ALTER TABLE {SCHEMA}.mails
    ADD COLUMN IF NOT EXISTS folder         text NOT NULL DEFAULT 'INBOX',
    ADD COLUMN IF NOT EXISTS direction      text NOT NULL DEFAULT 'received',  -- received / sent / both
    ADD COLUMN IF NOT EXISTS dedup_key      text,
    ADD COLUMN IF NOT EXISTS to_addresses   jsonb,
    ADD COLUMN IF NOT EXISTS cc_addresses   jsonb,
    ADD COLUMN IF NOT EXISTS headers        jsonb,
    ADD COLUMN IF NOT EXISTS attachments    jsonb,
    ADD COLUMN IF NOT EXISTS mailbox_labels jsonb;  -- 메일함이 붙인 분류(네이버 폴더 이름, Gmail 프로모션·소셜 등)
UPDATE {SCHEMA}.mails SET dedup_key = lower(btrim(message_id, '<> ')) WHERE dedup_key IS NULL AND message_id <> '';
-- 같은 메일은 계정마다 한 줄만. 폴더 안 번호(UID)는 폴더를 옮기면 바뀌므로 더 이상 고유 기준으로 쓰지 않습니다
ALTER TABLE {SCHEMA}.mails DROP CONSTRAINT IF EXISTS mails_provider_uidvalidity_uid_key;
CREATE UNIQUE INDEX IF NOT EXISTS mails_dedup_idx ON {SCHEMA}.mails (provider, dedup_key);

-- 2차 분류 엔진: 규칙으로 정했는지(rule) LLM 으로 정했는지(llm), 적용한 규칙과 우선순위 근거, LLM 이 뽑은 사실
ALTER TABLE {SCHEMA}.mails
    ADD COLUMN IF NOT EXISTS classified_by    text,
    ADD COLUMN IF NOT EXISTS rule_hits        jsonb,
    ADD COLUMN IF NOT EXISTS deadline         date,
    ADD COLUMN IF NOT EXISTS requested_action text,
    ADD COLUMN IF NOT EXISTS needs_detail     boolean;

-- 3단계 자동 생성물: 브리핑(형식 briefing_kind), 답장 초안과 그때 쓴 방향·참고 자료.
-- generated_at 이 비어 있으면 아직 만들지 않은 메일입니다. 실패하면 generate_tries 를 올리고 3번까지 다시 시도합니다
ALTER TABLE {SCHEMA}.mails
    ADD COLUMN IF NOT EXISTS briefing_kind        text,  -- detail(네 칸) / normal(5~10줄) / summary(3줄) / oneline(한 줄) / none
    ADD COLUMN IF NOT EXISTS briefing             text,
    ADD COLUMN IF NOT EXISTS auto_draft           text,
    ADD COLUMN IF NOT EXISTS auto_draft_direction text,
    ADD COLUMN IF NOT EXISTS auto_draft_sources   jsonb,
    ADD COLUMN IF NOT EXISTS generated_at         timestamptz,
    ADD COLUMN IF NOT EXISTS generate_tries       int NOT NULL DEFAULT 0;

-- 4단계 Discord: 알림 상태(sent 보냄 / none 알림 대상 아님 / old 봇을 켜기 전 메일), 대화로 고친 지금 초안
-- notify_status 칸을 처음 만들 때 이미 있던 메일은 old 로 표시해 예전 메일 알림이 한꺼번에 오지 않게 합니다
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = '{SCHEMA}'
                   AND table_name = 'mails' AND column_name = 'notify_status') THEN
        ALTER TABLE {SCHEMA}.mails ADD COLUMN notify_status text;
        UPDATE {SCHEMA}.mails SET notify_status = 'old';
    END IF;
END $$;
ALTER TABLE {SCHEMA}.mails
    ADD COLUMN IF NOT EXISTS notified_at   timestamptz,
    ADD COLUMN IF NOT EXISTS working_draft text;  -- Discord 대화로 고친 초안. 없으면 auto_draft 가 지금 초안

-- 봇이 보낸 Discord 메시지가 어느 메일 이야기인지(그 메시지에 답장하면 그 메일로 대화합니다)
CREATE TABLE IF NOT EXISTS {SCHEMA}.discord_messages (
    message_id bigint PRIMARY KEY,
    mail_id    bigint NOT NULL REFERENCES {SCHEMA}.mails (id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now()
);
-- Discord 에서 한 일(초안 수정, 임시보관함 저장, 분류 정정, 질문). 이력 화면에 보여 줍니다
CREATE TABLE IF NOT EXISTS {SCHEMA}.discord_log (
    id          bigserial PRIMARY KEY,
    mail_id     bigint REFERENCES {SCHEMA}.mails (id) ON DELETE CASCADE,
    action      text NOT NULL,  -- draft_edit / save / reclassify / answer
    user_text   text NOT NULL DEFAULT '',
    before_text text NOT NULL DEFAULT '',
    after_text  text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- 아침 정리를 보낸 날(한국 날짜). 하루에 한 번만 보내고, 봇이 다시 켜져도 두 번 보내지 않습니다.
-- notify_status 에 later(업무 시간 밖이라 미룸) / digest(아침 정리에 넣음)가 더해집니다
-- 표를 처음 만드는 날은 이미 보낸 것으로 적어 둡니다(그날 메일은 이미 하나씩 알렸으므로)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = '{SCHEMA}'
                   AND table_name = 'digest_log') THEN
        CREATE TABLE {SCHEMA}.digest_log (
            day        date PRIMARY KEY,
            mail_count int NOT NULL DEFAULT 0,
            sent_at    timestamptz NOT NULL DEFAULT now()
        );
        INSERT INTO {SCHEMA}.digest_log (day) VALUES ((now() AT TIME ZONE 'Asia/Seoul')::date);
    END IF;
END $$;

-- 내 알림 규칙: 보낸 사람(주소·이름에 포함)과 제목 낱말(포함)이 맞으면 알림 받기(notify) / 끄기(mute).
-- 분류·우선순위는 바꾸지 않고 Discord 알림 여부만 바꿉니다. 알림 규칙 화면에서 추가·삭제합니다(주소가 들어가 DB 에만 둠)
CREATE TABLE IF NOT EXISTS {SCHEMA}.notify_rules (
    id         bigserial PRIMARY KEY,
    sender     text NOT NULL DEFAULT '',
    subject    text NOT NULL DEFAULT '',
    action     text NOT NULL,  -- notify / mute
    memo       text NOT NULL DEFAULT '',  -- 자연어로 적었을 때 그 문장
    enabled    boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);
-- 알림을 보내거나 끈 까닭이 내 규칙이면 그 규칙 설명(이력 화면에 보여 줌)
ALTER TABLE {SCHEMA}.mails ADD COLUMN IF NOT EXISTS notify_rule text;

-- 중요 발신자(주소 또는 @도메인). 대시보드에서 추가·삭제합니다. 저장소에는 올리지 않고 DB 에만 둡니다
CREATE TABLE IF NOT EXISTS {SCHEMA}.important_senders (
    pattern    text PRIMARY KEY,
    memo       text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);
"""


def connect():
    url = os.getenv("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL 이 없습니다. .env(배포에서는 Railway 변수)에 넣습니다.")
    return psycopg.connect(url, connect_timeout=10, row_factory=dict_row, autocommit=True)


def init_db():
    # 표가 없으면 만듭니다. 여러 번 불러도 괜찮습니다
    with connect() as conn:
        conn.execute(SCHEMA_SQL)


def _vector(values):
    return "[" + ",".join(f"{v:.7f}" for v in values) + "]"


# ---------- 폴더별 동기화 상태 ----------


def get_folder_sync(provider, folder):
    with connect() as conn:
        return conn.execute(
            f"SELECT uidvalidity, last_uid FROM {SCHEMA}.folder_sync WHERE provider = %s AND folder = %s",
            (provider, folder),
        ).fetchone()


def set_folder_sync(provider, folder, uidvalidity, last_uid):
    with connect() as conn:
        conn.execute(
            f"""INSERT INTO {SCHEMA}.folder_sync (provider, folder, uidvalidity, last_uid) VALUES (%s, %s, %s, %s)
                ON CONFLICT (provider, folder) DO UPDATE SET uidvalidity = EXCLUDED.uidvalidity,
                last_uid = EXCLUDED.last_uid, updated_at = now()""",
            (provider, folder, uidvalidity, last_uid),
        )


# ---------- 메일 ----------


def save_mail(item, folder, direction, uidvalidity, received_at, labels=()):
    # 메일을 저장하고 무엇을 했는지 돌려줍니다: ("new", id) / ("moved", id) / ("same", id)
    # 같은 메일(계정 + dedup_key)이 이미 있으면 새로 저장하지 않습니다
    #   - 다른 폴더로 옮겨졌으면 폴더 정보만 고칩니다(다시 분류하지 않음)
    #   - 받은편지함과 보낸편지함에 모두 있으면(나에게 보낸 메일) direction 을 both 로 바꿉니다
    with connect() as conn:
        old = conn.execute(
            f"SELECT id, folder, direction FROM {SCHEMA}.mails WHERE provider = %s AND dedup_key = %s",
            (item.provider, item.dedup_key),
        ).fetchone()
        if old is None:
            row = conn.execute(
                f"""INSERT INTO {SCHEMA}.mails (provider, folder, direction, uidvalidity, uid, dedup_key, message_id,
                    references_, sender, sender_address, subject, received_at, body, to_addresses, cc_addresses,
                    headers, attachments, mailbox_labels)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (provider, dedup_key) DO NOTHING RETURNING id""",
                (item.provider, folder, direction, uidvalidity, int(item.uid), item.dedup_key, item.message_id,
                 item.references, item.sender, item.sender_address, item.subject, received_at, item.body,
                 json.dumps(item.to), json.dumps(item.cc), json.dumps(item.headers, ensure_ascii=False),
                 json.dumps(item.attachments, ensure_ascii=False), json.dumps(list(labels), ensure_ascii=False)),
            ).fetchone()
            return ("new", row["id"]) if row else ("same", None)  # 다른 감시가 먼저 넣었으면 same
        new_direction = old["direction"] if old["direction"] == direction else "both"
        # 폴더는 받은 쪽 정보를 우선합니다(보낸편지함 사본이 받은 폴더를 덮지 않게)
        moved = direction == "received" and old["folder"] != folder
        if moved or new_direction != old["direction"]:
            conn.execute(
                f"""UPDATE {SCHEMA}.mails SET direction = %s,
                    folder = CASE WHEN %s THEN %s ELSE folder END,
                    uidvalidity = CASE WHEN %s THEN %s ELSE uidvalidity END,
                    uid = CASE WHEN %s THEN %s ELSE uid END,
                    mailbox_labels = CASE WHEN %s THEN %s::jsonb ELSE mailbox_labels END
                    WHERE id = %s""",
                (new_direction, moved, folder, moved, uidvalidity, moved, int(item.uid),
                 moved, json.dumps(list(labels), ensure_ascii=False), old["id"]),
            )
        return ("moved" if moved else "same", old["id"])


def mails_missing_details(provider):
    # 1차에 저장해 받는 사람·머리글·첨부 정보가 없는 메일(한 번만 채웁니다)
    with connect() as conn:
        return conn.execute(
            f"SELECT id, folder, uidvalidity, uid FROM {SCHEMA}.mails WHERE provider = %s AND headers IS NULL",
            (provider,),
        ).fetchall()


def fill_details(mail_id, item, labels=()):
    with connect() as conn:
        conn.execute(
            f"""UPDATE {SCHEMA}.mails SET to_addresses = %s, cc_addresses = %s, headers = %s, attachments = %s,
                mailbox_labels = %s, dedup_key = coalesce(dedup_key, %s) WHERE id = %s""",
            (json.dumps(item.to), json.dumps(item.cc), json.dumps(item.headers, ensure_ascii=False),
             json.dumps(item.attachments, ensure_ascii=False), json.dumps(list(labels), ensure_ascii=False),
             item.dedup_key, mail_id),
        )


def save_analysis(mail_id, result):
    # classifier.classify 결과를 저장합니다
    with connect() as conn:
        conn.execute(
            f"""UPDATE {SCHEMA}.mails SET category = %s, priority = %s, reason = %s, summary = %s,
                classified_by = %s, rule_hits = %s, deadline = %s, requested_action = %s, needs_detail = %s,
                analyzed_at = now(), generated_at = NULL, generate_tries = 0 WHERE id = %s""",
            (result["분류"], result["우선순위"], result["근거"], json.dumps(result["요약"], ensure_ascii=False),
             result.get("판단"), json.dumps(result.get("규칙", []), ensure_ascii=False), result.get("기한"),
             result.get("요구 행동", ""), result.get("설명 필요", False), mail_id),
        )  # 분류가 바뀌면 브리핑·초안도 새 분류에 맞춰 다시 만듭니다(generated_at 을 비움)


GENERATE_MAX_TRIES = 3


def ungenerated_mails(limit=10):
    # 분류는 끝났지만 브리핑·초안을 아직 만들지 않은 받은 메일(실패는 3번까지 다시 시도)
    with connect() as conn:
        return conn.execute(
            f"""SELECT * FROM {SCHEMA}.mails WHERE analyzed_at IS NOT NULL AND generated_at IS NULL
                AND direction <> 'sent' AND generate_tries < %s ORDER BY received_at DESC LIMIT %s""",
            (GENERATE_MAX_TRIES, limit),
        ).fetchall()


def save_generated(mail_id, result):
    # assistant.generate 결과를 저장합니다
    with connect() as conn:
        conn.execute(
            f"""UPDATE {SCHEMA}.mails SET briefing_kind = %s, briefing = %s, auto_draft = %s,
                auto_draft_direction = %s, auto_draft_sources = %s, generated_at = now() WHERE id = %s""",
            (result["형식"], result["브리핑"], result["초안"], result["초안 방향"],
             json.dumps(result["자료"], ensure_ascii=False), mail_id),
        )


def mark_generate_failed(mail_id):
    with connect() as conn:
        conn.execute(f"UPDATE {SCHEMA}.mails SET generate_tries = generate_tries + 1 WHERE id = %s", (mail_id,))


# ---------- 중요 발신자 ----------


def list_important_senders():
    with connect() as conn:
        return conn.execute(f"SELECT pattern, memo, created_at FROM {SCHEMA}.important_senders ORDER BY pattern").fetchall()


def add_important_sender(pattern, memo=""):
    # pattern 은 메일 주소(a@b.com) 또는 도메인(@b.com)
    pattern = pattern.strip().lower()
    if not pattern or "@" not in pattern:
        raise ValueError("메일 주소(a@b.com) 또는 @도메인(@b.com) 형식이어야 합니다")
    with connect() as conn:
        conn.execute(
            f"""INSERT INTO {SCHEMA}.important_senders (pattern, memo) VALUES (%s, %s)
                ON CONFLICT (pattern) DO UPDATE SET memo = EXCLUDED.memo""",
            (pattern, memo.strip()),
        )


def remove_important_sender(pattern):
    with connect() as conn:
        conn.execute(f"DELETE FROM {SCHEMA}.important_senders WHERE pattern = %s", (pattern.strip().lower(),))


def match_important_sender(address):
    # 보낸 사람 주소가 중요 발신자 목록에 맞으면 맞은 항목을, 아니면 None 을 돌려줍니다
    address = (address or "").lower()
    if not address:
        return None
    domain = "@" + address.split("@")[-1]
    with connect() as conn:
        row = conn.execute(
            f"SELECT pattern FROM {SCHEMA}.important_senders WHERE pattern = %s OR pattern = %s LIMIT 1",
            (address, domain),
        ).fetchone()
    return row["pattern"] if row else None


def unanalyzed_mails(limit=20):
    # 분류가 아직 안 된 받은 메일(분류 중 실패한 메일 포함). 보낸 메일은 분류하지 않습니다
    with connect() as conn:
        return conn.execute(
            f"""SELECT * FROM {SCHEMA}.mails WHERE analyzed_at IS NULL AND direction <> 'sent'
                ORDER BY received_at DESC LIMIT %s""", (limit,)
        ).fetchall()


def list_mails(limit=50, providers=None):
    sql = f"SELECT * FROM {SCHEMA}.mails WHERE direction <> 'sent'"
    params = []
    if providers:
        sql += " AND provider = ANY(%s)"
        params.append(list(providers))
    sql += " ORDER BY received_at DESC NULLS LAST, id DESC LIMIT %s"
    params.append(limit)
    with connect() as conn:
        return conn.execute(sql, params).fetchall()


def latest_mail_id():
    # 화면이 새 메일이 왔는지 가볍게 확인할 때 씁니다
    with connect() as conn:
        return conn.execute(f"SELECT max(id) AS id FROM {SCHEMA}.mails").fetchone()["id"]


# ---------- 참고 자료 ----------


def knowledge_hashes():
    with connect() as conn:
        rows = conn.execute(f"SELECT DISTINCT source, file_hash FROM {SCHEMA}.knowledge").fetchall()
    return {row["source"]: row["file_hash"] for row in rows}


def replace_knowledge(source, file_hash, chunks, vectors):
    # 한 파일의 조각을 모두 지우고 새로 넣습니다
    with connect() as conn, conn.transaction():
        conn.execute(f"DELETE FROM {SCHEMA}.knowledge WHERE source = %s", (source,))
        for index, (content, vector) in enumerate(zip(chunks, vectors)):
            conn.execute(
                f"""INSERT INTO {SCHEMA}.knowledge (source, file_hash, chunk_index, content, embedding)
                    VALUES (%s, %s, %s, %s, %s::vector)""",
                (source, file_hash, index, content, _vector(vector)),
            )


def delete_knowledge(source):
    with connect() as conn:
        conn.execute(f"DELETE FROM {SCHEMA}.knowledge WHERE source = %s", (source,))


def search_knowledge(query_vector, limit=4, max_distance=0.75):
    # 질문 벡터와 가까운 자료 조각. 거리(코사인)가 max_distance 보다 멀면 버립니다
    with connect() as conn:
        rows = conn.execute(
            f"""SELECT source, content, embedding <=> %s::vector AS distance FROM {SCHEMA}.knowledge
                ORDER BY distance LIMIT %s""",
            (_vector(query_vector), limit),
        ).fetchall()
    return [row for row in rows if row["distance"] <= max_distance]


# ---------- 보낸 답장 ----------


def save_sent_reply(mail_id, provider, to_address, subject, direction, body, vector, saved_as="draft"):
    with connect() as conn:
        conn.execute(
            f"""INSERT INTO {SCHEMA}.sent_replies (mail_id, provider, to_address, subject, direction, body, embedding, saved_as)
                VALUES (%s, %s, %s, %s, %s, %s, %s::vector, %s)""",
            (mail_id, provider, to_address, subject, direction, body, _vector(vector) if vector else None, saved_as),
        )


def search_sent_replies(query_vector, limit=2, max_distance=0.6):
    with connect() as conn:
        rows = conn.execute(
            f"""SELECT subject, direction, body, embedding <=> %s::vector AS distance FROM {SCHEMA}.sent_replies
                WHERE embedding IS NOT NULL ORDER BY distance LIMIT %s""",
            (_vector(query_vector), limit),
        ).fetchall()
    return [row for row in rows if row["distance"] <= max_distance]


# ---------- Discord ----------


def get_mail(mail_id):
    with connect() as conn:
        return conn.execute(f"SELECT * FROM {SCHEMA}.mails WHERE id = %s", (mail_id,)).fetchone()


def pending_notifications(limit=10):
    # 알림을 보낼지 아직 정하지 않은 받은 메일. 브리핑·초안을 만든 뒤(또는 3번 실패한 뒤)에만 보냅니다
    with connect() as conn:
        return conn.execute(
            f"""SELECT * FROM {SCHEMA}.mails WHERE notify_status IS NULL AND direction <> 'sent'
                AND analyzed_at IS NOT NULL AND (generated_at IS NOT NULL OR generate_tries >= %s)
                ORDER BY received_at LIMIT %s""",
            (GENERATE_MAX_TRIES, limit),
        ).fetchall()


def set_notify(mail_id, status, rule=None):
    # rule: 알림 여부를 정한 내 규칙 설명(없으면 그대로 둠)
    with connect() as conn:
        conn.execute(
            f"""UPDATE {SCHEMA}.mails SET notify_status = %s, notified_at = CASE WHEN %s = 'sent' THEN now() END,
                notify_rule = COALESCE(%s, notify_rule) WHERE id = %s""",
            (status, status, rule, mail_id),
        )


# ---------- 내 알림 규칙 ----------


def list_notify_rules(enabled_only=False):
    with connect() as conn:
        where = "WHERE enabled" if enabled_only else ""
        return conn.execute(f"SELECT * FROM {SCHEMA}.notify_rules {where} ORDER BY id").fetchall()


def add_notify_rule(sender, subject, action, memo=""):
    sender, subject = sender.strip(), subject.strip()
    if not sender and not subject:
        raise ValueError("보낸 사람이나 제목 낱말 중 하나는 적어야 합니다")
    if action not in ("notify", "mute"):
        raise ValueError("행동은 notify 또는 mute 입니다")
    with connect() as conn:
        return conn.execute(
            f"""INSERT INTO {SCHEMA}.notify_rules (sender, subject, action, memo) VALUES (%s, %s, %s, %s)
                RETURNING id""",
            (sender, subject, action, memo.strip()),
        ).fetchone()["id"]


def set_notify_rule_enabled(rule_id, enabled):
    with connect() as conn:
        conn.execute(f"UPDATE {SCHEMA}.notify_rules SET enabled = %s WHERE id = %s", (enabled, rule_id))


def delete_notify_rule(rule_id):
    with connect() as conn:
        conn.execute(f"DELETE FROM {SCHEMA}.notify_rules WHERE id = %s", (rule_id,))


def recent_received(days=30):
    # 규칙을 저장하기 전에 "어떤 메일이 걸리는지" 보여 줄 최근 받은 메일
    with connect() as conn:
        return conn.execute(
            f"""SELECT id, sender, sender_address, subject, category, priority, received_at FROM {SCHEMA}.mails
                WHERE direction <> 'sent' AND received_at >= now() - make_interval(days => %s)
                ORDER BY received_at DESC""",
            (days,),
        ).fetchall()


def digest_mails(start, end):
    # 아침 정리에 담을 받은 메일: 받은 시각이 [start, end) 이거나, 업무 시간 밖이라 알림을 미룬(later) 메일.
    # 분류와 브리핑·초안이 끝난 것만(아직이면 업무 시간에 하나씩 알림)
    with connect() as conn:
        return conn.execute(
            f"""SELECT * FROM {SCHEMA}.mails WHERE direction <> 'sent'
                AND analyzed_at IS NOT NULL AND (generated_at IS NOT NULL OR generate_tries >= %s)
                AND ((received_at >= %s AND received_at < %s) OR notify_status = 'later')
                ORDER BY received_at""",
            (GENERATE_MAX_TRIES, start, end),
        ).fetchall()


def digest_sent(day):
    with connect() as conn:
        return conn.execute(f"SELECT 1 FROM {SCHEMA}.digest_log WHERE day = %s", (day,)).fetchone() is not None


def record_digest(day, notify_ids, other_ids):
    # 아침 정리를 보냈다고 적고, 담은 메일 중 아직 알리지 않은 것을 digest(알림 대상) / none 으로 표시합니다
    with connect() as conn:
        conn.execute(
            f"INSERT INTO {SCHEMA}.digest_log (day, mail_count) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (day, len(notify_ids) + len(other_ids)),
        )
        for status, ids in (("digest", notify_ids), ("none", other_ids)):
            if ids:
                conn.execute(
                    f"""UPDATE {SCHEMA}.mails SET notify_status = %s
                        WHERE id = ANY(%s) AND (notify_status IS NULL OR notify_status = 'later')""",
                    (status, list(ids)),
                )


def remember_discord_message(message_id, mail_id):
    with connect() as conn:
        conn.execute(
            f"INSERT INTO {SCHEMA}.discord_messages (message_id, mail_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (message_id, mail_id),
        )


def mail_for_discord_message(message_id):
    with connect() as conn:
        row = conn.execute(
            f"SELECT mail_id FROM {SCHEMA}.discord_messages WHERE message_id = %s", (message_id,)
        ).fetchone()
    return row["mail_id"] if row else None


def last_discord_mail():
    # 봇이 가장 최근에 이야기한 메일(답장 없이 그냥 말을 걸면 이 메일로 대화합니다)
    with connect() as conn:
        row = conn.execute(
            f"SELECT mail_id FROM {SCHEMA}.discord_messages ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    return row["mail_id"] if row else None


def set_working_draft(mail_id, text):
    with connect() as conn:
        conn.execute(f"UPDATE {SCHEMA}.mails SET working_draft = %s WHERE id = %s", (text, mail_id))


def correct_category(mail_id, category, priority, why):
    # 사용자가 Discord 에서 분류를 고친 것. 판단 주체를 user 로 남깁니다. 브리핑·초안은 봇이 바로 다시 만듭니다
    with connect() as conn:
        conn.execute(
            f"""UPDATE {SCHEMA}.mails SET category = %s, priority = %s, classified_by = 'user',
                rule_hits = coalesce(rule_hits, '[]'::jsonb) || %s::jsonb, working_draft = NULL WHERE id = %s""",
            (category, priority, json.dumps(why, ensure_ascii=False), mail_id),
        )


def log_discord(mail_id, action, user_text="", before_text="", after_text=""):
    with connect() as conn:
        conn.execute(
            f"""INSERT INTO {SCHEMA}.discord_log (mail_id, action, user_text, before_text, after_text)
                VALUES (%s, %s, %s, %s, %s)""",
            (mail_id, action, user_text, before_text or "", after_text or ""),
        )


def reset_generated(mail_id):
    # 브리핑·초안을 감시 프로그램이 다시 만들게 합니다(봇이 다시 만들다 실패했을 때)
    with connect() as conn:
        conn.execute(f"UPDATE {SCHEMA}.mails SET generated_at = NULL, generate_tries = 0 WHERE id = %s", (mail_id,))


# ---------- 대시보드·이력 화면 ----------

# 보낸 메일(s)이 받은 메일(m)에 대한 답장인지: 같은 계정에서 보냈고, 답장 머리글(In-Reply-To, References)에
# 원 메일의 Message-ID 가 있거나, 머리글이 없으면 제목이 "Re: 원 제목"이고 받는 사람에 원 보낸 사람이 있을 때
REPLY_MATCH_SQL = """
    s.provider = m.provider AND s.direction IN ('sent', 'both') AND s.id <> m.id AND m.message_id <> '' AND (
        position(lower(m.message_id) in lower(coalesce(s.headers->>'In-Reply-To', '') || ' ' || s.references_)) > 0
        OR (lower(s.subject) IN (lower('re: ' || m.subject), lower('re:' || m.subject))
            AND jsonb_exists(lower(coalesce(s.to_addresses, '[]'::jsonb)::text)::jsonb, lower(m.sender_address)))
    )"""


def mails_between(start, end, providers=None):
    # 기간 안의 메일(받은·보낸 모두, 본문 제외)과 답장 여부. 대시보드 집계에 씁니다
    sql = f"""SELECT m.id, m.provider, m.direction, m.category, m.priority, m.classified_by, m.received_at,
                     m.sender, m.sender_address, m.subject, m.deadline,
                     EXISTS (SELECT 1 FROM {SCHEMA}.mails s WHERE {REPLY_MATCH_SQL}) AS replied
              FROM {SCHEMA}.mails m WHERE m.received_at >= %s AND m.received_at < %s"""
    params = [start, end]
    if providers:
        sql += " AND m.provider = ANY(%s)"
        params.append(list(providers))
    with connect() as conn:
        return conn.execute(sql + " ORDER BY m.received_at", params).fetchall()


def history_mails(start, end, providers=None, categories=None, keyword="", limit=300):
    # 이력 화면 목록: 기간 안의 받은 메일과 답장 여부, Discord 에서 한 일 수
    sql = f"""SELECT m.id, m.provider, m.received_at, m.sender, m.sender_address, m.subject, m.category, m.priority,
                     m.classified_by, m.notify_status, m.notify_rule,
                     EXISTS (SELECT 1 FROM {SCHEMA}.mails s WHERE {REPLY_MATCH_SQL}) AS replied,
                     (SELECT count(*) FROM {SCHEMA}.discord_log l WHERE l.mail_id = m.id) AS discord_actions
              FROM {SCHEMA}.mails m
              WHERE m.direction <> 'sent' AND m.received_at >= %s AND m.received_at < %s"""
    params = [start, end]
    if providers:
        sql += " AND m.provider = ANY(%s)"
        params.append(list(providers))
    if categories:
        sql += " AND m.category = ANY(%s)"
        params.append(list(categories))
    if keyword.strip():
        sql += " AND (m.subject ILIKE %s OR m.sender ILIKE %s OR m.sender_address ILIKE %s)"
        params += [f"%{keyword.strip()}%"] * 3
    sql += " ORDER BY m.received_at DESC LIMIT %s"
    params.append(limit)
    with connect() as conn:
        return conn.execute(sql, params).fetchall()


def actual_replies(mail_id):
    # 이 메일에 내가 실제로 보낸 답장(보낸편지함에서 수집한 메일)
    with connect() as conn:
        return conn.execute(
            f"""SELECT s.id, s.received_at AS sent_at, s.subject, s.to_addresses, s.body
                FROM {SCHEMA}.mails m JOIN {SCHEMA}.mails s ON {REPLY_MATCH_SQL}
                WHERE m.id = %s ORDER BY s.received_at""",
            (mail_id,),
        ).fetchall()


def discord_history(mail_id):
    with connect() as conn:
        return conn.execute(
            f"SELECT action, user_text, before_text, after_text, created_at FROM {SCHEMA}.discord_log "
            f"WHERE mail_id = %s ORDER BY created_at",
            (mail_id,),
        ).fetchall()


def saved_drafts(mail_id):
    # 앱·Discord 에서 임시보관함에 저장한 초안
    with connect() as conn:
        return conn.execute(
            f"SELECT subject, direction, body, saved_as, sent_at FROM {SCHEMA}.sent_replies WHERE mail_id = %s ORDER BY sent_at",
            (mail_id,),
        ).fetchall()
