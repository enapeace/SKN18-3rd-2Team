# -*- coding: utf-8 -*-
# maeil-mail 질문 리스트 (페이지네이션 완전 대응) → 상세 답변 크롤링 → CSV 저장
# 사용:
#   python crawl_maeil_mail.py --email "cofls981231@gmail.com" [--tab 전체|백엔드|프론트엔드] [--headful]

import re
import csv
import time
import argparse
from pathlib import Path
from urllib.parse import urljoin, urlencode

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout

BASE = "https://www.maeil-mail.kr"
OUT_CSV = Path("maeil_mail_qna.csv")

# ---------- 유틸 ----------
def normalize_ws(s: str) -> str:
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"[ \t]*\n[ \t]*", "\n", s)
    return s.strip()

def collapse_blank_lines(text: str) -> str:
    lines = [ln.rstrip() for ln in text.splitlines()]
    out = []
    blank = False
    for ln in lines:
        if ln.strip() == "":
            if not blank:
                out.append("")
            blank = True
        else:
            out.append(ln)
            blank = False
    return "\n".join(out).strip()

# ---------- 본문 추출 ----------
def extract_answer_text(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    candidates = []
    for sel in ["article", "main article", "main", '[class*="prose"]', "section"]:
        node = soup.select_one(sel)
        if node:
            candidates.append(node)

    def collect(node):
        parts = []
        for h in node.select("h2, h3, h4"):
            t = h.get_text(" ", strip=True)
            if t:
                parts.append(t)
        for li in node.select("li"):
            t = li.get_text(" ", strip=True)
            if t:
                parts.append("• " + t)
        for p in node.select("p"):
            t = p.get_text(" ", strip=True)
            if t:
                parts.append(t)
        if not parts:
            t = node.get_text("\n", strip=True)
            if t:
                parts = [t]
        txt = "\n".join(parts).strip()
        txt = normalize_ws(txt)
        return txt

    for node in candidates:
        text = collect(node)
        if text and len(text) > 10:
            return text

    return remove_footer_noise(normalize_ws(soup.get_text("\n", strip=True)))

# ---------- 리스트 스크롤 ----------
def scroll_to_bottom(page, pause=0.4, max_loops=20):
    last_height = 0
    for _ in range(max_loops):
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        time.sleep(pause)
        height = page.evaluate("document.body.scrollHeight")
        if height == last_height:
            break
        last_height = height

# ---------- 링크 수집 ----------
def collect_links_on_current(page) -> list:
    scroll_to_bottom(page)
    links = page.locator('a[href^="/question/"]').all()
    hrefs = []
    for a in links:
        href = a.get_attribute("href")
        if href and re.match(r"^/question/\d+$", href):
            hrefs.append(urljoin(BASE, href))
    hrefs = sorted(set(hrefs), key=lambda u: int(u.rstrip("/").split("/")[-1]))
    return hrefs

def detect_total_pages(page) -> int:
    # 페이지네이션 컨테이너들을 넓게 커버
    containers = page.locator('nav, div, ul')
    max_page = 1
    try:
        for i in range(min(containers.count(), 10)):
            cont = containers.nth(i)
            items = cont.locator("a, button, span")
            for j in range(items.count()):
                t = items.nth(j).inner_text().strip()
                if re.fullmatch(r"\d+", t):
                    max_page = max(max_page, int(t))
    except Exception:
        pass
    return max_page

def click_page_number(page, n: int) -> bool:
    sel_text = str(n)
    # 1) role 기반
    for role in ("link", "button"):
        try:
            el = page.get_by_role(role, name=sel_text, exact=True)
            if el.count():
                el.first.click()
                return True
        except Exception:
            pass
    # 2) 텍스트 기반
    containers = page.locator('nav, div, ul').filter(has_text=re.compile(rf'\b{sel_text}\b'))
    for i in range(min(containers.count(), 8)):
        cont = containers.nth(i)
        for tag in ("a", "button"):
            el = cont.locator(f'{tag}:has-text("{sel_text}")')
            if el.count():
                el.first.click()
                return True
        el = cont.locator(f':text("{sel_text}")')
        if el.count():
            node = el.first
            for _ in range(3):
                parent = node.locator("..")
                if parent.count() == 0:
                    break
                try:
                    parent.first.click(timeout=800)
                    return True
                except Exception:
                    node = parent
    return False

def try_click_next(page) -> bool:
    for name in ["다음", "Next", ">", "›", "»"]:
        try:
            el = page.get_by_role("link", name=name)
            if el.count():
                el.first.click()
                return True
        except Exception:
            pass
        try:
            el = page.get_by_text(name, exact=True)
            if el.count():
                el.first.click()
                return True
        except Exception:
            pass
    return False

def collect_all_pages_links(page, base_list_url: str) -> list:
    """
    모든 페이지에서 링크를 모읍니다.
    전략 순서:
      A) 숫자 버튼 클릭 (1→2→3 …)
      B) '다음/Next/›' 버튼 클릭 반복
      C) 마지막으로 쿼리스트링 ?page=2..N 직접 방문 (SPA 대비)
    """
    all_hrefs = []
    # 1페이지 수집
    all_hrefs.extend(collect_links_on_current(page))

    total = max(1, detect_total_pages(page))

    # A) 숫자 버튼 시도
    number_click_worked = False
    for pn in range(2, total + 1):
        ok = click_page_number(page, pn)
        if not ok:
            break
        number_click_worked = True
        page.wait_for_load_state("networkidle")
        time.sleep(0.4)
        all_hrefs.extend(collect_links_on_current(page))

    # B) Next 버튼 시도 (숫자 클릭 실패했거나 더 있을 수 있음)
    if not number_click_worked:
        visited_signatures = {page.url}
        while True:
            ok = try_click_next(page)
            if not ok:
                break
            page.wait_for_load_state("networkidle")
            time.sleep(0.4)
            if page.url in visited_signatures:
                break
            visited_signatures.add(page.url)
            all_hrefs.extend(collect_links_on_current(page))

    # C) 쿼리스트링 ?page=2..N 강제 탐색 (라우팅 방식 대비)
    #   현재 URL이 /question/mine/<email> 형태라면 ?page=2 추가
    if total >= 2:
        for pn in range(2, total + 1):
            q = f"{base_list_url}?{urlencode({'page': pn})}"
            # 이미 숫자/Next에서 다녀온 URL이면 넘어감
            if q in all_hrefs or q == page.url:
                pass
            try:
                page.goto(q, wait_until="networkidle", timeout=30_000)
                time.sleep(0.3)
                all_hrefs.extend(collect_links_on_current(page))
            except Exception:
                # 일부 페이지에서 허용 안 할 수 있음 → 무시
                pass

    # 중복 제거
    all_hrefs = list(dict.fromkeys(all_hrefs))
    return all_hrefs

# ---------- 메인 크롤 ----------
def crawl(email: str, tab: str = "전체", headful: bool = False):
    list_url = f"{BASE}/question/mine/{email}"
    rows = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headful)
        page = browser.new_page()
        page.goto(list_url, wait_until="networkidle", timeout=60_000)

        # 탭 전환
        if tab and tab != "전체":
            page.get_by_text(tab, exact=True).click()
            page.wait_for_load_state("networkidle")
            time.sleep(0.2)

        # 모든 페이지에서 상세 링크 수집
        hrefs = collect_all_pages_links(page, list_url)
        print(f"[INFO] 수집된 질문 링크: {len(hrefs)}개")

        # 상세 크롤링
        detail = browser.new_page()
        for i, url in enumerate(hrefs, 1):
            detail.goto(url, wait_until="networkidle", timeout=60_000)

            # 질문(제목)
            title = ""
            for sel in ["h1", ".title", "header h1", "main h1", "article h1"]:
                if detail.locator(sel).count() > 0:
                    title = detail.locator(sel).first.inner_text().strip()
                    break
            if not title:
                title = detail.title().strip()

            # 접두어 제거
            title = re.sub(r"^\s*(매일메일|메일메일)\s*-\s*", "", title).strip()

            # 답변(본문)
            html = detail.content()
            answer = extract_answer_text(html)

            # 답변이 질문 문장으로 시작하면 제거
            if answer.startswith(title):
                answer = answer[len(title):].lstrip(" .:-\n")

            rows.append((title, answer, url))
            print(f"[{i}/{len(hrefs)}] OK - {title[:40]}...")

        browser.close()

    return rows

def save_csv(rows):
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["question", "answer", "url"])
        for q, a, u in rows:
            w.writerow([q, a, u])
    print(f"[DONE] {len(rows)}개 문항 저장 → {OUT_CSV.resolve()}")

def main():
    ap = argparse.ArgumentParser(description="maeil-mail 질문/답변 크롤러 (페이지네이션 + 노이즈 필터)")
    ap.add_argument("--email", required=True, help="질문 모아보기 주소의 이메일 부분")
    ap.add_argument("--tab", default="전체", choices=["전체", "백엔드", "프론트엔드"], help="탭 선택")
    ap.add_argument("--headful", action="store_true", help="브라우저 창 보이기")
    args = ap.parse_args()

    rows = crawl(email=args.email, tab=args.tab, headful=args.headful)
    save_csv(rows)

if __name__ == "__main__":
    main()
