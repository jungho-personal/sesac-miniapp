# 참고 자료 넣기: knowledge/ 폴더의 .md 파일을 문단 단위로 나눠 임베딩하고 DB 에 넣습니다.
# 실행: uv run python ingest.py
# - 바뀐 파일만 다시 넣고, 폴더에서 지운 파일은 DB 에서도 지웁니다
# - 답장 초안을 만들 때 이 자료 중 메일과 비슷한 조각을 찾아 Solar 에 함께 넘깁니다
import hashlib
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(".env")

import db  # noqa: E402
from solar import embed  # noqa: E402

KNOWLEDGE_DIR = Path(__file__).parent / "knowledge"
CHUNK_CHARS = 600  # 조각 하나의 대략적인 최대 글자 수


def split_chunks(text, title):
    # 빈 줄로 나눈 문단을 CHUNK_CHARS 안에서 이어 붙입니다. 조각마다 파일 제목을 앞에 붙여 뜻이 통하게 합니다
    paragraphs = [p.strip() for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
    chunks, current = [], ""
    for paragraph in paragraphs:
        if current and len(current) + len(paragraph) > CHUNK_CHARS:
            chunks.append(current)
            current = ""
        current = f"{current}\n\n{paragraph}".strip()
    if current:
        chunks.append(current)
    return [f"[{title}]\n{chunk}" for chunk in chunks]


def main():
    db.init_db()
    stored = db.knowledge_hashes()
    files = sorted(KNOWLEDGE_DIR.glob("*.md"))
    names = {path.name for path in files}

    for path in files:
        text = path.read_text(encoding="utf-8")
        file_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if stored.get(path.name) == file_hash:
            print(f"그대로: {path.name}")
            continue
        chunks = split_chunks(text, path.stem)
        if not chunks:
            db.delete_knowledge(path.name)
            print(f"빈 파일이라 지움: {path.name}")
            continue
        vectors = embed(chunks, kind="passage")
        db.replace_knowledge(path.name, file_hash, chunks, vectors)
        print(f"넣음: {path.name} ({len(chunks)}조각)")

    for name in sorted(set(stored) - names):
        db.delete_knowledge(name)
        print(f"폴더에 없어 지움: {name}")
    print("참고 자료 넣기를 마쳤습니다.")


if __name__ == "__main__":
    main()
