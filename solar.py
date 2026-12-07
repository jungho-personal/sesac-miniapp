# Solar 를 호출하는 chat 함수입니다. 2일차 노트북의 chat 함수와 같습니다.
# 키는 호출할 때마다 환경 변수 UPSTAGE_API_KEY 에서 읽습니다.
# 내 컴퓨터에서는 app.py 가 .env 를 읽어 두고, 배포한 앱에서는 Streamlit Secrets 의 값이 들어옵니다.
import os

import requests

URL = "https://api.upstage.ai/v1/chat/completions"


def chat(messages, model="solar-mini-4-5", **settings):
    # messages 를 보내고 응답 JSON 전체(result)를 돌려줍니다. settings 에는 temperature 같은 파라미터가 들어갑니다
    headers = {"Authorization": "Bearer " + os.getenv("UPSTAGE_API_KEY", "")}
    body = {"model": model, "messages": messages, **settings}
    response = requests.post(URL, headers=headers, json=body)
    response.raise_for_status()
    result = response.json()
    return result


EMBED_URL = "https://api.upstage.ai/v1/embeddings"
EMBED_DIM = 4096  # Upstage 임베딩 벡터 길이


def embed(texts, kind="passage"):
    # 글 목록을 벡터 목록으로 바꿉니다. 저장할 자료는 kind="passage", 검색할 질문은 kind="query"
    headers = {"Authorization": "Bearer " + os.getenv("UPSTAGE_API_KEY", "")}
    body = {"model": f"embedding-{kind}", "input": list(texts)}
    response = requests.post(EMBED_URL, headers=headers, json=body, timeout=60)
    response.raise_for_status()
    data = sorted(response.json()["data"], key=lambda item: item["index"])
    return [item["embedding"] for item in data]
