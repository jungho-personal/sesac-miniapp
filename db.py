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


# ---------- 메일 동기화 상태 ----------


def get_sync(provider):
    with connect() as conn:
        return conn.execute(f"SELECT uidvalidity, last_uid FROM {SCHEMA}.mail_sync WHERE provider = %s", (provider,)).fetchone()


def set_sync(provider, uidvalidity, last_uid):
    with connect() as conn:
        conn.execute(
            f"""INSERT INTO {SCHEMA}.mail_sync (provider, uidvalidity, last_uid) VALUES (%s, %s, %s)
                ON CONFLICT (provider) DO UPDATE SET uidvalidity = EXCLUDED.uidvalidity,
                last_uid = EXCLUDED.last_uid, updated_at = now()""",
            (provider, uidvalidity, last_uid),
        )


# ---------- 메일 ----------


def save_mail(item, uidvalidity, received_at):
    # 새 메일을 저장하고 id 를 돌려줍니다. 이미 있으면 None
    with connect() as conn:
        row = conn.execute(
            f"""INSERT INTO {SCHEMA}.mails (provider, uidvalidity, uid, message_id, references_, sender,
                sender_address, subject, received_at, body)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (provider, uidvalidity, uid) DO NOTHING RETURNING id""",
            (item.provider, uidvalidity, int(item.uid), item.message_id, item.references, item.sender,
             item.sender_address, item.subject, received_at, item.body),
        ).fetchone()
    return row["id"] if row else None


def save_analysis(mail_id, result):
    with connect() as conn:
        conn.execute(
            f"""UPDATE {SCHEMA}.mails SET category = %s, priority = %s, reason = %s, summary = %s,
                analyzed_at = now() WHERE id = %s""",
            (result["분류"], result["우선순위"], result["근거"], json.dumps(result["요약"], ensure_ascii=False), mail_id),
        )


def unanalyzed_mails(limit=20):
    # 분류가 아직 안 된 메일(분류 중 실패한 메일 포함)
    with connect() as conn:
        return conn.execute(
            f"SELECT * FROM {SCHEMA}.mails WHERE analyzed_at IS NULL ORDER BY received_at DESC LIMIT %s", (limit,)
        ).fetchall()


def list_mails(limit=50, providers=None):
    sql = f"SELECT * FROM {SCHEMA}.mails"
    params = []
    if providers:
        sql += " WHERE provider = ANY(%s)"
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
