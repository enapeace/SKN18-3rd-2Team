# pip install playwright beautifulsoup4 lxml
# 최초 1회: playwright install chromium

import csv
from pathlib import Path
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright  # sync 사용 예시 참고  :contentReference[oaicite:1]{index=1}

# URL = "https://github.com/hongdosan/Tech-Interview/blob/main/03-JPA.md"
# URL = "https://github.com/hongdosan/Tech-Interview/blob/main/02-SPRING.md"
# URL = "https://github.com/hongdosan/Tech-Interview/blob/main/05-NETWORK.md"
URL = "https://github.com/hongdosan/Tech-Interview/blob/main/06-OS.md"

# OUT = Path("jpa_qna.csv")
# OUT = Path("spring_qna.csv")
# OUT = Path("network_qna.csv")
OUT = Path("os_qna.csv")

def get_text_preserve_lists(node) -> str:
    """
    summary를 제외한 details 내부의 본문을 '\n' 기준으로 정리해 가독성을 확보합니다.
    - 리스트(<li>)는 줄바꿈으로 구분
    - 코드블록도 텍스트로 추출
    """
    # BeautifulSoup get_text 사용 패턴 참고  :contentReference[oaicite:2]{index=2}
    texts = []
    for el in node.descendants:
        # 요소의 텍스트만 추출
        if getattr(el, "name", None) == "li":
            t = el.get_text(" ", strip=True)
            if t:
                texts.append(f"• {t}")
        elif getattr(el, "name", None) in {"p", "h1", "h2", "h3", "h4"}:
            t = el.get_text(" ", strip=True)
            if t:
                texts.append(t)
    # 리스트 외의 잔여 텍스트도 보강
    body_fallback = node.get_text("\n", strip=True)
    if not texts and body_fallback:
        return body_fallback
    return "\n".join(texts).strip()

def crawl_qna(url: str):
    data = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)                    # 브라우저 실행  :contentReference[oaicite:3]{index=3}
        page = browser.new_page()
        page.goto(url, wait_until="networkidle")                      # 페이지 이동/대기  :contentReference[oaicite:4]{index=4}
        html = page.content()                                         # 렌더링된 HTML  :contentReference[oaicite:5]{index=5}
        browser.close()

    soup = BeautifulSoup(html, "lxml")

    # 1) 드롭다운(details) 기반 Q&A 추출
    for det in soup.select("details"):
        # 질문 = summary 텍스트
        summary = det.find("summary")
        if not summary:
            continue
        question = summary.get_text(" ", strip=True)

        # 답변 = details 안에서 summary를 제외한 나머지
        # (naver 예제에서 page.content() 후 soup 파싱 패턴 참고)  :contentReference[oaicite:6]{index=6}
        # summary 제거한 후 본문 텍스트 정리
        summary.extract()
        answer = get_text_preserve_lists(det)
        if question and answer:
            data.append((question, answer))

    # 2) 보조: 드롭다운이 아닌 “질문형 제목 + 바로 아래 단락/목록” 패턴 보완 수집
    # (예: "JDBC(Java Database Connectivity)란 무엇인가요?" 같은 h* 제목 뒤 내용)
    headings = soup.select("h1, h2, h3, h4, h5, h6")
    for h in headings:
        q = h.get_text(" ", strip=True)
        if "?" not in q:
            continue  # 질문형만 보조 수집
        # 다음 형제들 중 단락/리스트 몇 개만 묶어 답으로 취합
        parts, sib = [], h.find_next_sibling()
        while sib and sib.name in {"p", "ul", "ol"} and len(parts) < 5:
            parts.append(sib.get_text("\n", strip=True))
            sib = sib.find_next_sibling()
        ans = "\n".join([p for p in parts if p]).strip()
        if ans:
            data.append((q, ans))

    return data

def save_csv(rows, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["question", "answer"])
        for q, a in rows:
            w.writerow([q, a])

if __name__ == "__main__":
    rows = crawl_qna(URL)
    save_csv(rows, OUT)
    print(f"크롤링 완료: {len(rows)}개 Q&A 저장 -> {OUT.resolve()}")
