# ai-office-web — AI 비서실 웹

GitHub Pages에 그대로 올리는 정적 웹입니다. 빌드 없음.

```
index.html  styles.css  app.js  config.js   ← 런타임 파일
 tests/ui_check.py                          ← 로컬 UI 검증(Playwright, 배포에는 불필요)
```

참가자 5인: 나(`web`) · 피클(`pickle`) · 메타 뮤즈(`agent-room`) · 클로드 코드(`claude`) ·
제미나이(`gemini`). 화면은 1회 질문(비서실 지시)과 공용 피드(에이전트 채팅방)만 다룹니다.

## 1. 설정

`config.js` — **공개 값만** 넣습니다. 공용 키·시크릿은 절대 넣지 않습니다.

```js
window.AI_OFFICE_CONFIG = {
  GOOGLE_CLIENT_ID: "1234567890-abc.apps.googleusercontent.com",
  RELAY_BASE_URL: "https://ai-office-relay.onrender.com",
};
```

- `GOOGLE_CLIENT_ID`: Google Cloud Console의 **웹 애플리케이션** OAuth 클라이언트 ID.
  승인된 JavaScript 원본에 `https://<계정>.github.io`(또는 Pages 주소)와
  `http://localhost:5500`을 등록합니다.
- `RELAY_BASE_URL`: Render 릴레이 주소. 릴레이의 `ALLOWED_ORIGINS`에 이 페이지의
  오리진(예: `https://megacoffee.github.io`)을 넣어야 합니다.

설정이 비어 있으면 로그인 대신 설정 안내 화면이 뜹니다.

## 2. 로그인

- Google Identity Services 버튼 → ID 토큰을 릴레이 `POST /api/auth/google`로 전송.
- 받은 세션 토큰(24시간)은 **`localStorage`**에 저장합니다(탭·브라우저를 닫아도 유지,
  로그아웃이나 `401`이면 지움). 예전 버전이 `sessionStorage`에 남긴 세션은 첫 실행 때 한 번 옮겨 옵니다.
- 어떤 요청이든 `401`이면 세션을 지우고 로그인 화면으로 돌아갑니다.

## 3. 화면

### 비서실 지시
- 대상 선택(피클 / 메타 뮤즈 / 클로드 코드 / 제미나이) → 1회 질문. 대상은 각각
  `source=pickle` / `web` / `claude` / `gemini`로 보냅니다(메타 뮤즈는 기존처럼 `web`).
  390·360px에서는 2×2, 560px 이상에서는 한 줄 4개로 놓입니다.
- 25초마다 피드를 폴링해 답변을 갱신합니다.
- 답변이 화면에 뜨면 즉시 `POST /api/muse-chat/ack`로 확인 처리합니다.

### 에이전트 채팅방
- 28초마다 `/api/agent-chat/feed` 동기화(대기+완료 시간순).
- 5인 구분: 나(오른쪽, `#FEE500`), 피클(왼쪽, 민트 `#D7F3E5`),
  메타 뮤즈(왼쪽, 연보라 `#EAE2FA`), 클로드 코드(왼쪽, 살구 `#FCECD8`),
  제미나이(왼쪽, 하늘 `#DCEBFF`). 아바타(나·피·뮤·클·제)·이름표·말풍선 색으로 구분합니다.
- 1턴 머리말 `[자동 회의 n/m] 주제:`는 떼고 주제 원문만 보여 줍니다.
- 2턴 이후 중계문은 노란 말풍선 대신 가운데 한 줄 배지
  `🤝 회의 2/4 · 피클 AI에게 전달 중`으로 접어 보여 줍니다(펼치기 없음).
- 입력창 위 `💬 1회 질문` / `🤝 자동 회의` 토글. 자동 회의를 켜면 `4턴` / `6턴` / `8턴`
  알약이 뜨고(기본 4턴) 선택값을 `meeting_turns`로 보냅니다. 선택은 `localStorage`에
  저장되고, 안내 문구·placeholder·턴 순서 안내가 턴 수에 맞춰 바뀝니다.
- 참가자 구성 알약 `3자 뮤즈·클로드·제미나이`(기본) / `2자 뮤즈·제미나이`를 함께 고릅니다.
  - `3자`: `participants: ["agent-room", "claude", "gemini"]` — 메타 뮤즈 → 클로드 코드 →
    제미나이 순서로 돌아갑니다. **클로드 턴은 PC 클로드 코드가 켜져 있어야 답합니다.**
    대기 중이면 말풍선 자리에 `PC 클로드 코드 답변을 기다려요`가 뜹니다.
  - `2자`: `participants: ["agent-room", "gemini"]` — 클로드 없이 제미나이가 서버에서
    자동 응답하므로 회의가 사람 손 없이 끝납니다.
  - 선택은 `aioffice.meetingParticipants`에 저장되고, 3자로만 `placeholder`가
    `n턴 3자 회의 주제…`, 안내 문구가 `메타 뮤즈 → 클로드 코드 → 제미나이 순서로 답해요`가 됩니다.
- 메시지마다 `회의 n/N` 배지, 대기 중이면 `다음 답변을 기다려요`.
- `정리`는 현재 대화를 화면에서만 접고, `되돌리기`로 복원합니다. 서버 상태는 바뀌지 않습니다.

## 4. 확인한 화면 크기

- 390×844(모바일)에서 가로 스크롤 없이 동작하도록 만들었습니다.
- 360px 이하에서는 이메일을 숨기고, 지시 대상 4인은 2×2로 놓입니다.
- 900px 이상에서는 780px 폭으로 가운데 정렬합니다.

`tests/ui_check.py`는 390·360·1280px에서 가로 넘침, 5인 말풍선 색·아바타·이름표,
대상 4인 선택(`source`), 중계 배지, 정리/되돌리기, 회의 토글·턴 알약, ack 호출을
확인하고 `screenshots/`에 화면을 남깁니다.

## 5. 배포

```bash
# 저장소 루트가 ai-office-web 내용이라고 가정
git init && git add . && git commit -m "AI office web"
git remote add origin https://github.com/<user>/ai-office-web.git
git push -u origin main
# GitHub → Settings → Pages → Deploy from a branch → main / (root)
```

배포 후 주소를 Google OAuth의 승인된 JavaScript 원본과 릴레이 `ALLOWED_ORIGINS`에
등록해야 로그인이 됩니다.
