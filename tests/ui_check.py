#!/usr/bin/env python3
"""AI 비서실 웹 UI 검증 (Playwright, 로컬 전용).

- 정적 파일을 로컬 HTTP로 서빙하고 /api/* 는 가짜 릴레이로 응답합니다.
- 390×844 모바일에서 가로 넘침이 없는지, 5인(나·피클·메타 뮤즈·클로드 코드·제미나이)
  말풍선 색·아바타·이름표, 비서실 지시 대상 4인 선택, 중계 배지·정리/되돌리기·
  회의 토글/턴 알약·ack 호출까지 확인하고 스크린샷을 남깁니다.

실행:
    PLAYWRIGHT_BROWSERS_PATH=/workspace/.cache/ms-playwright \
        python3 ai-office-web/tests/ui_check.py
"""

from __future__ import annotations

import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "screenshots"
PORT = 8899

ITEMS: list[dict] = []
REQUESTS: list[dict] = []
ACKS: list[list[str]] = []


def item(
    item_id: str,
    message: str,
    *,
    source: str = "web",
    created_at: str = "2026-12-13T05:10:00.000Z",
    reply: str | None = None,
    replied_at: str | None = None,
    meeting_id: str | None = None,
    topic: str | None = None,
    turn_index: int = 1,
    max_turns: int = 1,
    status: str | None = None,
    participants: list[str] | None = None,
) -> dict:
    entry = {
        "id": item_id,
        "message": message,
        "source": source,
        "status": status or ("done" if reply else "pending"),
        "reply": reply,
        "created_at": created_at,
        "replied_at": replied_at,
        "acked": False,
        "meeting_id": meeting_id,
        "topic": topic,
        "turn_index": turn_index,
        "max_turns": max_turns,
        "turns_left": max(0, max_turns - turn_index),
    }
    if participants is not None:
        entry["participants"] = participants
    return entry


def seed() -> None:
    ITEMS.clear()
    REQUESTS.clear()
    ACKS.clear()
    ITEMS.extend(
        [
            item(
                "single1",
                "이번 주 체험단 마감 정리해줘",
                source="web",
                created_at="2026-12-13T05:00:00.000Z",
                reply="마감 임박 3건은 오늘 오후에 알려 드릴게요.",
                replied_at="2026-12-13T05:01:00.000Z",
            ),
            item(
                "m1t1",
                "[자동 회의 1/4] 주제: 이번 주 체험단 자동화 점검",
                source="agent-room",
                created_at="2026-12-13T05:02:00.000Z",
                reply="기획 관점: 주 1회 키워드 점검과 마감 임박 알림을 넣습니다.",
                replied_at="2026-12-13T05:03:00.000Z",
                meeting_id="m1",
                topic="이번 주 체험단 자동화 점검",
                turn_index=1,
                max_turns=4,
            ),
            item(
                "m1t2",
                "[자동 회의 2/4] 주제: 이번 주 체험단 자동화 점검\n\n"
                '직전 답변 · 메타 뮤즈:\n"기획 관점: 주 1회 키워드 점검과 마감 임박 알림을 넣습니다."\n\n'
                "피클 AI, 위 내용을 이어서 답해 주세요. (남은 턴 2)",
                source="pickle",
                created_at="2026-12-13T05:03:00.000Z",
                meeting_id="m1",
                topic="이번 주 체험단 자동화 점검",
                turn_index=2,
                max_turns=4,
            ),
            item(
                "claude1",
                "클로드 코드에게: README 초안 봐줘",
                source="claude",
                created_at="2026-12-13T05:06:00.000Z",
                reply="세 문단만 고치면 바로 올릴 수 있어요.",
                replied_at="2026-12-13T05:07:00.000Z",
            ),
            item(
                "gemini1",
                "제미나이에게: 이번 주 일정 요약해줘",
                source="gemini",
                created_at="2026-12-13T05:08:00.000Z",
                reply="화·목에 마감이 몰려 있어요.",
                replied_at="2026-12-13T05:09:00.000Z",
            ),
        ]
    )


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, directory=None, **kwargs):
        super().__init__(*args, directory=directory, **kwargs)

    def log_message(self, *args):  # 조용히
        pass

    def _json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/api/session":
            self._json({"ok": True, "principal": "owner@example.com"})
            return
        if path == "/api/agent-chat/feed":
            self._json({"ok": True, "count": len(ITEMS), "items": ITEMS})
            return
        super().do_GET()

    def do_POST(self):  # noqa: N802
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        REQUESTS.append({"path": path, "body": body})
        if path == "/api/muse-chat/send":
            turns = int(body.get("meeting_turns") or 1)
            if turns >= 2:
                topic = body.get("topic") or body.get("message", "")
                parts = list(body.get("participants") or ["agent-room", "gemini"])
                new = item(
                    f"meet{len(ITEMS)}",
                    f"[자동 회의 1/{turns}] 주제: {topic}",
                    source=parts[0],
                    created_at=f"2026-12-13T05:{20 + len(ITEMS):02d}:00.000Z",
                    meeting_id=f"mm{len(ITEMS)}",
                    topic=topic,
                    turn_index=1,
                    max_turns=turns,
                    participants=parts,
                )
            else:
                new = item(
                    f"q{len(ITEMS)}",
                    body.get("message", ""),
                    source=body.get("source", "web"),
                    created_at=f"2026-12-13T05:{20 + len(ITEMS):02d}:00.000Z",
                )
            ITEMS.append(new)
            self._json({"ok": True, "item": new, "meeting": None}, status=201)
            return
        if path == "/api/muse-chat/ack":
            ids = list(body.get("ids") or [])
            if body.get("id"):
                ids.append(body["id"])
            ACKS.append(ids)
            for existing in ITEMS:
                if existing["id"] in ids:
                    existing["acked"] = True
            self._json({"ok": True, "acked": len(ids), "ignored": []})
            return
        self._json({"ok": True})


def serve() -> ThreadingHTTPServer:
    handler = partial(Handler, directory=str(ROOT))
    server = ThreadingHTTPServer(("127.0.0.1", PORT), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def overflow_report(page) -> list[str]:
    return page.evaluate(
        """() => {
            const vw = window.innerWidth;
            const bad = [];
            document.querySelectorAll('body *').forEach((node) => {
                const style = getComputedStyle(node);
                if (style.display === 'none' || style.visibility === 'hidden') return;
                const rect = node.getBoundingClientRect();
                if (rect.width === 0 && rect.height === 0) return;
                if (rect.right > vw + 1 || rect.left < -1) {
                    bad.push(`${node.tagName}.${node.className} left=${rect.left.toFixed(1)} right=${rect.right.toFixed(1)}`);
                }
            });
            return bad;
        }"""
    )


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  ✓ {message}")


def main() -> int:
    seed()
    server = serve()
    SHOTS.mkdir(exist_ok=True)
    failures: list[str] = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 390, "height": 844},
                device_scale_factor=2,
                locale="ko-KR",
            )
            context.add_init_script(
                """
                try {
                  localStorage.setItem('aioffice.session', JSON.stringify({
                    token: 'ui-test-token',
                    email: 'owner@example.com',
                    expires_at: Math.floor(Date.now() / 1000) + 3600
                  }));
                  localStorage.removeItem('aioffice.meetingTurns');
                  localStorage.removeItem('aioffice.acked');
                } catch (e) {}
                """
            )
            page = context.new_page()
            page.route("https://accounts.google.com/**", lambda route: route.abort())
            test_config = (
                "window.AI_OFFICE_CONFIG = {"
                "GOOGLE_CLIENT_ID: '1234-test.apps.googleusercontent.com',"
                f"RELAY_BASE_URL: 'http://127.0.0.1:{PORT}'"
                "};"
            )
            page.route(
                f"http://127.0.0.1:{PORT}/config.js",
                lambda route: route.fulfill(
                    status=200, content_type="application/javascript", body=test_config
                ),
            )
            page.goto(f"http://127.0.0.1:{PORT}/index.html", wait_until="domcontentloaded")
            page.wait_for_selector("#app-view:not(.hidden)", timeout=8000)
            page.wait_for_timeout(300)

            print("[1] 레이아웃 · 기본 화면 (390×844)")
            check(page.locator("#tab-office").is_visible(), "비서실 지시 탭이 기본으로 보인다")
            check(
                page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
                "390px에서 문서 가로 스크롤이 없다",
            )
            bad = overflow_report(page)
            check(not bad, f"390px에서 화면 밖으로 넘친 요소가 없다 ({len(bad)})")
            page.screenshot(path=str(SHOTS / "mobile-office-empty.png"), full_page=False)

            print("[2] 비서실 지시: 전송 → 대기 → 답변 → 즉시 ack")
            page.click('#target-pill-pickle, [data-target="pickle"]')
            page.fill("#office-input", "내일 아침 일정 정리해줘")
            page.click("#office-send")
            page.wait_for_timeout(500)
            send = [r for r in REQUESTS if r["path"] == "/api/muse-chat/send"][-1]
            check(send["body"]["source"] == "pickle", "피클 대상이면 source=pickle로 보낸다")
            check(send["body"]["meeting_turns"] == 1, "비서실 지시는 meeting_turns=1")
            check(page.locator(".waiting-line").count() >= 1, "답변 대기 줄이 보인다")

            target = [i for i in ITEMS if i["id"].startswith("q")][-1]
            target["status"] = "done"
            target["reply"] = "내일 9시 클로드코드 정리, 10시 아이들과의 시간이에요."
            target["replied_at"] = "2026-12-13T05:41:00.000Z"
            page.evaluate("window.AIOffice.refresh()")
            page.wait_for_timeout(400)
            check(
                page.locator(".office-answer").count() >= 1,
                "답변이 비서실 지시 카드에 표시된다",
            )
            page.wait_for_timeout(300)
            check(any(target["id"] in ids for ids in ACKS), "화면에 뜨면 즉시 ack를 보낸다")
            page.screenshot(path=str(SHOTS / "mobile-office-answered.png"))

            print("[2b] 비서실 지시 대상 4인: 피클 · 메타 뮤즈 · 클로드 코드 · 제미나이")
            check(page.locator(".target-pill").count() == 4, "대상 선택에 4인이 모두 보인다")
            targets = page.evaluate(
                "() => Array.from(document.querySelectorAll('.target-pill')).map((n) => n.dataset.target)"
            )
            check(
                targets == ["pickle", "muse", "claude", "gemini"],
                f"대상 순서는 피클·메타 뮤즈·클로드 코드·제미나이 ({targets})",
            )
            pill_text = page.locator(".target-row").inner_text()
            for label in ("피클", "메타 뮤즈", "클로드 코드", "제미나이"):
                check(label in pill_text, f"대상 목록에 '{label}'이 보인다")

            page.click('.target-pill[data-target="claude"]')
            page.wait_for_timeout(150)
            check(
                page.get_attribute('.target-pill[data-target="claude"]', "aria-pressed") == "true",
                "클로드 코드를 누르면 선택된다",
            )
            check(
                "클로드 코드에게" in page.get_attribute("#office-input", "placeholder"),
                "placeholder가 클로드 코드로 바뀐다",
            )
            page.fill("#office-input", "README 초안 한번 봐줘")
            page.click("#office-send")
            page.wait_for_timeout(500)
            sent_claude = [r for r in REQUESTS if r["path"] == "/api/muse-chat/send"][-1]
            check(sent_claude["body"]["source"] == "claude", "클로드 대상이면 source=claude로 보낸다")
            check(
                sent_claude["body"]["meeting_turns"] == 1,
                "클로드 지시도 meeting_turns=1(1회 질문)",
            )

            page.click('.target-pill[data-target="gemini"]')
            page.wait_for_timeout(150)
            check(
                "제미나이에게" in page.get_attribute("#office-input", "placeholder"),
                "placeholder가 제미나이로 바뀐다",
            )
            page.fill("#office-input", "이번 주 일정만 요약해줘")
            page.click("#office-send")
            page.wait_for_timeout(500)
            sent_gemini = [r for r in REQUESTS if r["path"] == "/api/muse-chat/send"][-1]
            check(sent_gemini["body"]["source"] == "gemini", "제미나이 대상이면 source=gemini로 보낸다")

            page.click('.target-pill[data-target="muse"]')
            page.wait_for_timeout(150)
            page.fill("#office-input", "메타 뮤즈에게 한 가지")
            page.click("#office-send")
            page.wait_for_timeout(500)
            sent_muse = [r for r in REQUESTS if r["path"] == "/api/muse-chat/send"][-1]
            check(sent_muse["body"]["source"] == "web", "메타 뮤즈 대상은 기존처럼 source=web")

            claude_card = page.locator(".who-chip", has_text="클로드 코드")
            check(claude_card.count() >= 1, "비서실 지시 카드에 클로드 코드 이름표가 보인다")
            check(
                page.locator(".office-answer", has_text="세 문단만 고치면").count() >= 1,
                "클로드 코드 답변이 카드에 표시된다",
            )
            page.screenshot(path=str(SHOTS / "mobile-office-targets.png"))

            print("[3] 에이전트 채팅방: 5인 구분 · 중계 배지 · 회의 배지")
            page.click('[data-tab="chat"]')
            page.wait_for_timeout(600)
            feed_text = page.locator("#chat-feed").inner_text()
            check("이번 주 체험단 자동화 점검" in feed_text, "1턴 머리말을 떼고 주제만 보인다")
            check("[자동 회의" not in feed_text, "화면에 [자동 회의 n/m] 머리말이 남지 않는다")
            check(
                "🤝 회의 2/4 · 피클 AI에게 전달 중" in feed_text,
                "2턴 중계문이 한 줄 배지로 접혀 보인다",
            )
            check(page.locator(".turn-chip").count() >= 2, "메시지마다 회의 n/N 배지가 붙는다")
            colors = page.evaluate(
                """() => ({
                    me: getComputedStyle(document.querySelector('.msg.me .bubble')).backgroundColor,
                    muse: getComputedStyle(document.querySelector('.msg.muse .bubble')).backgroundColor,
                    claude: getComputedStyle(document.querySelector('.msg.claude .bubble')).backgroundColor,
                    gemini: getComputedStyle(document.querySelector('.msg.gemini .bubble')).backgroundColor,
                })"""
            )
            check(colors["me"] == "rgb(254, 229, 0)", f"나 말풍선은 #FEE500 ({colors['me']})")
            check(
                colors["muse"] == "rgb(234, 226, 250)",
                f"메타 뮤즈 말풍선은 연보라 #EAE2FA ({colors['muse']})",
            )
            check(
                colors["claude"] == "rgb(252, 236, 216)",
                f"클로드 코드 말풍선은 따뜻한 살구 #FCECD8 ({colors['claude']})",
            )
            check(
                colors["gemini"] == "rgb(220, 235, 255)",
                f"제미나이 말풍선은 하늘 #DCEBFF ({colors['gemini']})",
            )
            names = page.locator("#chat-feed .msg-name").all_inner_texts()
            for label in ("메타 뮤즈", "클로드 코드", "제미나이"):
                check(label in names, f"이름표에 '{label}'이 있다")
            marks = page.evaluate(
                """() => ({
                    me: document.querySelector('.msg.me .avatar').textContent,
                    muse: document.querySelector('.msg.muse .avatar').textContent,
                    claude: document.querySelector('.msg.claude .avatar').textContent,
                    gemini: document.querySelector('.msg.gemini .avatar').textContent,
                })"""
            )
            check(
                marks == {"me": "나", "muse": "뮤", "claude": "클", "gemini": "제"},
                f"아바타 글자로 발신자가 구분된다 ({marks})",
            )
            check(
                page.evaluate("document.querySelector('.msg.gemini .bubble').closest('.msg').classList.contains('gemini')"),
                "제미나이 말풍선은 왼쪽 정렬 클래스로 렌더링된다",
            )
            check(
                page.evaluate("getComputedStyle(document.querySelector('.msg.claude')).flexDirection") == "row",
                "AI 말풍선은 아바타가 왼쪽(나와 반대)에 온다",
            )
            check(
                page.evaluate("document.querySelectorAll('.relay').length") >= 1,
                "중계 배지는 말풍선이 아니라 별도 요소다",
            )
            page.screenshot(path=str(SHOTS / "mobile-chat.png"))

            print("[4] 피클 답변 도착 → 민트 말풍선 + 다음 중계 배지")
            pickle_turn = next(i for i in ITEMS if i["id"] == "m1t2")
            pickle_turn["status"] = "done"
            pickle_turn["reply"] = "실행 관점: 25초 폴링, 실패 시 3회 재시도면 충분합니다."
            pickle_turn["replied_at"] = "2026-12-13T05:04:00.000Z"
            ITEMS.append(
                item(
                    "m1t3",
                    "[자동 회의 3/4] 주제: 이번 주 체험단 자동화 점검\n\n직전 답변 · 피클 AI:\n"
                    '"실행 관점: 25초 폴링, 실패 시 3회 재시도면 충분합니다."\n\n'
                    "메타 뮤즈, 위 내용을 이어서 답해 주세요. (남은 턴 1)",
                    source="agent-room",
                    created_at="2026-12-13T05:05:00.000Z",
                    meeting_id="m1",
                    topic="이번 주 체험단 자동화 점검",
                    turn_index=3,
                    max_turns=4,
                )
            )
            page.evaluate("window.AIOffice.refresh()")
            page.wait_for_timeout(400)
            pickle_color = page.evaluate(
                "getComputedStyle(document.querySelector('.msg.pickle .bubble')).backgroundColor"
            )
            check(pickle_color == "rgb(215, 243, 229)", f"피클 말풍선은 민트 ({pickle_color})")
            check(
                "피클" in page.locator("#chat-feed .msg-name").all_inner_texts(),
                "이름표에 '피클'이 있다",
            )
            check(
                page.evaluate("document.querySelector('.msg.pickle .avatar').textContent") == "피",
                "피클 아바타 글자는 '피'",
            )
            check(
                "🤝 회의 3/4 · 메타 뮤즈에게 전달 중" in page.locator("#chat-feed").inner_text(),
                "다음 중계 배지가 3/4로 갱신된다",
            )
            check(
                page.locator(".relay").count() == 2,
                "중계는 턴마다 한 줄 배지로 남고 답변은 별도 말풍선으로 보인다",
            )
            check(
                "전달 중" in page.locator(".relay").last.inner_text(),
                "마지막 중계 배지만 '전달 중' 상태다",
            )

            print("[5] 자동 회의 토글 · 4/6/8턴 알약 · 참가자 3자/2자")
            page.click("#mode-meeting")
            page.wait_for_timeout(150)
            check(page.locator("#turn-pills").is_visible(), "회의를 켜면 턴 알약이 보인다")
            check(
                page.get_attribute('.turn-pill[data-turns="4"]', "class").find("is-active") >= 0,
                "기본 선택은 4턴",
            )
            check(
                page.locator("#participant-pills").is_visible(),
                "회의를 켜면 참가자 구성 선택이 보인다",
            )
            check(
                page.get_attribute('.participant-pill[data-participants="three"]', "class").find(
                    "is-active"
                )
                >= 0,
                "참가자 기본 선택은 3자(뮤즈·클로드·제미나이)",
            )
            check(
                page.get_attribute('.participant-pill[data-participants="two"]', "class").find(
                    "is-active"
                )
                < 0,
                "2자 선택은 기본으로 꺼져 있다",
            )
            page.click('.turn-pill[data-turns="8"]')
            page.wait_for_timeout(120)
            check(
                page.evaluate("localStorage.getItem('aioffice.meetingTurns')") == "8",
                "고른 턴 수가 localStorage에 저장된다",
            )
            guidance = page.locator("#chat-guidance").inner_text()
            check(
                "8턴 회의" in guidance
                and "메타 뮤즈 → 클로드 코드 → 제미나이" in guidance,
                f"3자 안내 문구가 턴 수·참가자에 맞게 바뀐다 ({guidance})",
            )
            check(
                page.evaluate(
                    "document.querySelector('#chat-guidance').getBoundingClientRect().height <= 34"
                ),
                "8턴 3자에서도 안내 문구가 두 줄을 넘지 않는다",
            )
            check(
                "8턴 3자 회의 주제" in page.get_attribute("#chat-input", "placeholder"),
                "placeholder도 3자 회의로 바뀐다",
            )
            page.fill("#chat-input", "이번 주 체험단 자동화 점검")
            page.click("#chat-send")
            page.wait_for_timeout(500)
            sent = [r for r in REQUESTS if r["path"] == "/api/muse-chat/send"][-1]
            check(sent["body"]["meeting_turns"] == 8, "고른 턴 수를 meeting_turns로 보낸다")
            check(
                sent["body"].get("participants") == ["agent-room", "claude", "gemini"],
                f"3자 회의는 participants 3명을 함께 보낸다 ({sent['body'].get('participants')})",
            )
            check(
                "회의 1/8" in page.locator("#chat-feed").inner_text(),
                "새 회의 메시지에 회의 1/8 배지가 붙는다",
            )

            print("[5b] 2자 회의 선택: 뮤즈·제미나이만 보낸다(클로드 없이도 회의 가능)")
            page.click('.participant-pill[data-participants="two"]')
            page.wait_for_timeout(150)
            check(
                page.evaluate("localStorage.getItem('aioffice.meetingParticipants')") == "two",
                "고른 참가자 구성이 localStorage에 저장된다",
            )
            check(
                page.get_attribute('.participant-pill[data-participants="two"]', "class").find(
                    "is-active"
                )
                >= 0,
                "2자를 누르면 선택된다",
            )
            guidance_two = page.locator("#chat-guidance").inner_text()
            check(
                "메타 뮤즈 ↔ 제미나이" in guidance_two and "클로드" not in guidance_two,
                f"2자 안내 문구로 바뀐다 ({guidance_two})",
            )
            check(
                "3자" not in page.get_attribute("#chat-input", "placeholder"),
                "2자에서는 placeholder에 3자가 빠진다",
            )
            page.fill("#chat-input", "클로드 없이 둘만 토론")
            page.click("#chat-send")
            page.wait_for_timeout(500)
            sent_two = [r for r in REQUESTS if r["path"] == "/api/muse-chat/send"][-1]
            check(
                sent_two["body"].get("participants") == ["agent-room", "gemini"],
                f"2자 회의는 participants 2명만 보낸다 ({sent_two['body'].get('participants')})",
            )
            page.click('.participant-pill[data-participants="three"]')
            page.wait_for_timeout(150)
            check(
                page.evaluate("localStorage.getItem('aioffice.meetingParticipants')") == "three",
                "3자로 되돌리면 다시 저장된다",
            )
            check(
                "메타 뮤즈 → 클로드 코드 → 제미나이" in page.locator("#chat-guidance").inner_text(),
                "3자로 돌아오면 안내도 3자로 돌아온다",
            )

            print("[5c] 3자 회의에서 클로드 턴은 PC 클로드 코드를 기다린다")
            last_meeting = [i for i in ITEMS if i.get("meeting_id")][-1]
            last_meeting["status"] = "done"
            last_meeting["reply"] = "뮤즈 1턴: 자동화 관점에서 정리합니다."
            last_meeting["replied_at"] = "2026-12-13T05:45:00.000Z"
            ITEMS.append(
                item(
                    "third2",
                    "[자동 회의 2/8] 주제: 클로드 차례\n\n직전 답변 · 메타 뮤즈:\n"
                    '"뮤즈 1턴: 자동화 관점에서 정리합니다."\n\n'
                    "클로드 코드, 위 내용을 이어서 답해 주세요. (남은 턴 6)",
                    source="claude",
                    created_at="2026-12-13T05:46:00.000Z",
                    meeting_id=last_meeting["meeting_id"],
                    topic="클로드 차례",
                    turn_index=2,
                    max_turns=8,
                    participants=["agent-room", "claude", "gemini"],
                )
            )
            page.evaluate("window.AIOffice.refresh()")
            page.wait_for_timeout(400)
            third_text = page.locator("#chat-feed").inner_text()
            check(
                "🤝 회의 2/8 · 클로드 코드에게 전달 중" in third_text,
                "3자 회의 2턴은 클로드 코드 차례로 표시된다",
            )
            check(
                "PC 클로드 코드 답변을 기다려요" in third_text,
                "클로드 턴은 PC 클로드 코드 대기로 안내한다",
            )
            page.screenshot(path=str(SHOTS / "mobile-chat-meeting.png"))

            print("[6] 정리 · 되돌리기 (화면에서만)")
            before = page.locator("#chat-feed .bubble").count()
            requests_before_tidy = len(REQUESTS)
            page.click("#tidy-button")
            page.wait_for_timeout(250)
            check(page.locator("#chat-feed .divider").count() == 1, "정리하면 '이전 대화 접힘' 표시가 생긴다")
            check(page.locator("#chat-feed .bubble").count() == 0, "정리하면 말풍선이 화면에서 사라진다")
            page.click("#undo-button")
            page.wait_for_timeout(250)
            check(page.locator("#chat-feed .bubble").count() == before, "되돌리면 말풍선이 그대로 복원된다")
            check(len(REQUESTS) == requests_before_tidy, "정리·되돌리기는 서버를 호출하지 않는다")

            print("[7] 360px 좁은 폭 · 데스크톱")
            page.set_viewport_size({"width": 360, "height": 740})
            page.wait_for_timeout(300)
            check(
                page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
                "360px에서도 가로 스크롤이 없다",
            )
            bad360 = overflow_report(page)
            check(not bad360, f"360px에서 넘친 요소가 없다 ({len(bad360)})")
            page.screenshot(path=str(SHOTS / "mobile-360-chat.png"))

            page.click('[data-tab="office"]')
            page.wait_for_timeout(400)
            bad_office_360 = overflow_report(page)
            check(
                not bad_office_360,
                f"360px 비서실 지시에서 대상 4인이 넘치지 않는다 ({len(bad_office_360)})",
            )
            check(
                page.evaluate(
                    "getComputedStyle(document.querySelector('.target-row')).gridTemplateColumns.split(' ').length"
                )
                == 2,
                "360px에서는 대상 4인을 2×2로 놓는다",
            )
            page.screenshot(path=str(SHOTS / "mobile-360-office.png"))

            page.set_viewport_size({"width": 1280, "height": 900})
            page.wait_for_timeout(300)
            check(
                page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
                "1280px에서 가로 스크롤이 없다",
            )
            check(
                page.evaluate(
                    "getComputedStyle(document.querySelector('.target-row')).gridTemplateColumns.split(' ').length"
                )
                == 4,
                "1280px에서는 대상 4인을 한 줄로 편다",
            )
            page.screenshot(path=str(SHOTS / "desktop-office.png"))
            page.click('[data-tab="chat"]')
            page.wait_for_timeout(400)
            page.screenshot(path=str(SHOTS / "desktop-chat.png"))

            print("[8] 로그아웃 → 로그인 화면")
            page.click("#logout-button")
            page.wait_for_timeout(250)
            check(page.locator("#login-view").is_visible(), "로그아웃하면 로그인 화면으로 돌아간다")
            check(
                page.evaluate("localStorage.getItem('aioffice.session')") is None,
                "세션 토큰이 localStorage에서 지워진다",
            )
            check(
                page.evaluate("sessionStorage.getItem('aioffice.session')") is None,
                "sessionStorage에는 세션 토큰이 남지 않는다",
            )
            page.screenshot(path=str(SHOTS / "mobile-login.png"))

            print("[9] 설정이 비어 있으면 설정 안내 화면")
            setup_context = browser.new_context(
                viewport={"width": 390, "height": 844},
                device_scale_factor=2,
                locale="ko-KR",
            )
            setup_page = setup_context.new_page()
            setup_page.route("https://accounts.google.com/**", lambda route: route.abort())
            setup_page.route(
                f"http://127.0.0.1:{PORT}/config.js",
                lambda route: route.fulfill(
                    status=200,
                    content_type="application/javascript",
                    body="window.AI_OFFICE_CONFIG = {GOOGLE_CLIENT_ID: '', RELAY_BASE_URL: ''};",
                ),
            )
            setup_page.goto(f"http://127.0.0.1:{PORT}/index.html", wait_until="domcontentloaded")
            setup_page.wait_for_timeout(300)
            check(
                setup_page.locator("#setup-view").is_visible(),
                "config.js가 비면 설정 안내가 뜬다",
            )
            setup_page.screenshot(path=str(SHOTS / "mobile-setup.png"))
            setup_context.close()

            print("[10] 탭을 닫아도 로그인 유지 (localStorage)")
            keep_context = browser.new_context(
                viewport={"width": 390, "height": 844},
                locale="ko-KR",
            )
            keep_page = keep_context.new_page()
            keep_page.route("https://accounts.google.com/**", lambda route: route.abort())
            keep_page.route(
                f"http://127.0.0.1:{PORT}/config.js",
                lambda route: route.fulfill(
                    status=200, content_type="application/javascript", body=test_config
                ),
            )
            keep_page.goto(f"http://127.0.0.1:{PORT}/index.html", wait_until="domcontentloaded")
            keep_page.wait_for_timeout(300)
            check(keep_page.locator("#login-view").is_visible(), "세션이 없으면 로그인 화면이다")
            keep_page.evaluate(
                """() => localStorage.setItem('aioffice.session', JSON.stringify({
                    token: 'ui-test-token',
                    email: 'owner@example.com',
                    expires_at: Math.floor(Date.now() / 1000) + 3600
                }))"""
            )
            keep_page.close()
            reopened = keep_context.new_page()
            reopened.route("https://accounts.google.com/**", lambda route: route.abort())
            reopened.route(
                f"http://127.0.0.1:{PORT}/config.js",
                lambda route: route.fulfill(
                    status=200, content_type="application/javascript", body=test_config
                ),
            )
            reopened.goto(f"http://127.0.0.1:{PORT}/index.html", wait_until="domcontentloaded")
            reopened.wait_for_timeout(300)
            check(
                reopened.locator("#app-view").is_visible(),
                "탭을 닫고 다시 열어도 저장된 세션으로 바로 들어간다",
            )
            check(
                reopened.locator("#login-view").is_hidden(),
                "다시 열어도 로그인 화면을 거치지 않는다",
            )
            keep_context.close()

            browser.close()
    except Exception as exc:  # noqa: BLE001
        failures.append(str(exc))
        print(f"  ✗ 실패: {exc}")
        import traceback

        traceback.print_exc()
    finally:
        server.shutdown()

    print()
    if failures:
        print(f"실패 {len(failures)}건")
        return 1
    print("모든 UI 검증 통과")
    print(f"스크린샷: {SHOTS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
