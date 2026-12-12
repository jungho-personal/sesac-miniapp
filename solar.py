# Solar 를 부르는 LangChain 모델(ChatUpstage)을 만드는 llm 함수와 Upstage 임베딩 embed 함수입니다.
# 6일차에 배운 ChatUpstage 를 씁니다(2일차 requests 로 부르던 chat 함수를 바꿈).
# 키는 모델을 만들 때마다 환경 변수 UPSTAGE_API_KEY 에서 읽습니다.
# 내 컴퓨터에서는 app.py 가 .env 를 읽어 두고, 배포한 앱에서는 Railway 변수의 값이 들어옵니다.
# 그래서 모델을 import 할 때 한 번 만들어 두지 않고, 부를 때마다 llm() 으로 새로 만듭니다(.env 를 읽기 전에 만들면 키가 없음).
import os

import requests
from langchain_upstage import ChatUpstage

TIMEOUT = 120  # 한 번 호출을 기다리는 최대 초. 응답이 없으면 감시 프로그램이 멈추지 않게 끊습니다
MAX_RETRIES = 1  # 429·5xx·연결 끊김일 때 ChatUpstage 가 다시 보내는 횟수(답 모양이 틀린 경우는 assistant.ask 가 다시 묻습니다)


def llm(model="solar-mini-4-5", **settings):
    # ChatUpstage 모델을 돌려줍니다. settings 에는 temperature, max_tokens 같은 파라미터가 들어갑니다
    return ChatUpstage(model=model, timeout=TIMEOUT, max_retries=MAX_RETRIES, **settings)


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
