# 발표 자료(presentation/index.html)에서 소개 영상만 뺀 웹 게시용 사본을 만듭니다.
# 로컬 발표는 영상이 들어간 index.html 을 그대로 씁니다.
#
# 쓰는 법:
#   uv run python presentation/make_web_version.py <내보낼 파일 경로>
#   예) uv run python presentation/make_web_version.py ../kjh-web-prj/frontend/public/playground/inboxpilot/index.html
#
# index.html 이 바뀌어 아래 찾을 글이 없으면 멈추고 알려 줍니다(조용히 틀린 파일을 만들지 않음).
import re
import sys
from pathlib import Path

SRC = Path(__file__).parent / "index.html"


def cut(html: str, pattern: str, repl: str = "") -> str:
    """pattern 이 정확히 한 번 나와야 바꿉니다."""
    found = re.findall(pattern, html, flags=re.S)
    if len(found) != 1:
        sys.exit(f"[중단] 찾을 글이 {len(found)}번 나옵니다: {pattern[:60]}")
    return re.sub(pattern, repl, html, flags=re.S)


def main():
    if len(sys.argv) != 2:
        sys.exit("쓰는 법: uv run python presentation/make_web_version.py <내보낼 파일 경로>")
    out = Path(sys.argv[1])
    html = SRC.read_text(encoding="utf-8")

    # 1) 영상 스타일
    html = cut(html, r"/\* ===== 소개 영상 ===== \*/\n.*?\.vlayer\.ended \.vhint \{[^}]*\}\n")
    # 2) 영상 슬라이드(2번째 장)
    html = cut(html, r"\n *<!-- ===== 1-2\. 소개 영상[^\n]*-->\n *<article [^>]*data-video>.*?</article>\n")
    # 3) 화면을 덮는 영상 층
    html = cut(html, r"<!-- 소개 영상: 화면 전체를 덮는 층 -->\n<div class=\"vlayer\".*?</div>\n</div>\n\n")
    # 4) 영상 재생 스크립트
    html = cut(html, r"\n *playIntro\('video' in s\.dataset\);")
    html = cut(html, r"\n */\* ---- 소개 영상: .*?playIntro\(true\); \}\);\n")
    # 5) 표지 폴더가 가리키는 장 번호: 영상 장이 빠진 만큼 하나씩 당김
    html = cut(html, r"(\['1장 문제', '[^']*', )2\]", r"\g<1>1]")
    html = cut(html, r"(\['2장 해결', '[^']*', )3\]", r"\g<1>2]")
    html = cut(html, r"(\['3장 구현', '[^']*', )4\]", r"\g<1>3]")
    html = cut(html, r"(\['4장 검증', '[^']*', )6\]", r"\g<1>5]")
    html = cut(html, r"(\['5장 시연', '[^']*', )7\]", r"\g<1>6]")

    for word in ("introVideo", "vlayer", "data-video", "inboxpilot-intro.mp4"):
        if word in html:
            sys.exit(f"[중단] 영상 흔적이 남았습니다: {word}")

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"[완료] 영상 없는 발표 자료 → {out}")


if __name__ == "__main__":
    main()
