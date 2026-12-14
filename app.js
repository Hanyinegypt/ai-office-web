/* AI 비서실 웹 클라이언트
 * - Google Identity Services 로그인 → 릴레이 세션 토큰(localStorage에 보관, 탭·브라우저를 닫아도 유지)
 * - 비서실 지시: 피클·메타 뮤즈·클로드 코드·제미나이 중 하나에게 1회 질문, 25초 폴링,
 *   화면에 띄우면 즉시 ack
 * - 에이전트 채팅방: 28초 피드 동기화, 5인 말풍선, 정리·되돌리기(화면에서만)
 */
(function () {
  "use strict";

  var CFG = window.AI_OFFICE_CONFIG || {};
  var BASE = String(CFG.RELAY_BASE_URL || "").trim().replace(/\/+$/, "");
  var CLIENT_ID = String(CFG.GOOGLE_CLIENT_ID || "").trim();

  var SESSION_KEY = "aioffice.session";
  var TURNS_KEY = "aioffice.meetingTurns";
  var PARTICIPANTS_KEY = "aioffice.meetingParticipants";
  var ACKED_KEY = "aioffice.acked";

  // 세션·상태는 localStorage에 둔다. 탭이나 브라우저를 닫았다 열어도 로그인이 유지된다.
  function storeGet(key) {
    try {
      return localStorage.getItem(key);
    } catch (error) {
      return null;
    }
  }

  function storeSet(key, value) {
    try {
      localStorage.setItem(key, value);
    } catch (error) {
      /* 저장 공간이 막혀도 현재 탭에서는 계속 동작한다. */
    }
  }

  function storeRemove(key) {
    try {
      localStorage.removeItem(key);
    } catch (error) {
      /* noop */
    }
    try {
      // 이전 버전이 sessionStorage에 남긴 값도 함께 지운다.
      sessionStorage.removeItem(key);
    } catch (error) {
      /* noop */
    }
  }

  // 예전 버전(sessionStorage)에 남은 세션·설정을 한 번만 옮겨 와서 다시 로그인하지 않게 한다.
  function migrateLegacyStorage() {
    [SESSION_KEY, TURNS_KEY, PARTICIPANTS_KEY, ACKED_KEY].forEach(function (key) {
      var legacy = null;
      try {
        legacy = sessionStorage.getItem(key);
      } catch (error) {
        return;
      }
      if (legacy === null) return;
      if (storeGet(key) === null) storeSet(key, legacy);
      try {
        sessionStorage.removeItem(key);
      } catch (error) {
        /* noop */
      }
    });
  }

  migrateLegacyStorage();

  var OFFICE_POLL_MS = 25000;
  var CHAT_POLL_MS = 28000;
  var MAX_CHAT_ITEMS = 100;

  var HEADER_RE = /^\[자동 회의\s+(\d+)\/(\d+)\]\s*주제:\s*/;

  // 에이전트 5인: 나(web) · 피클 · 메타 뮤즈(agent-room) · 클로드 코드 · 제미나이
  var AGENTS = {
    pickle: { name: "피클", mark: "피" },
    muse: { name: "메타 뮤즈", mark: "뮤" },
    claude: { name: "클로드 코드", mark: "클" },
    gemini: { name: "제미나이", mark: "제" },
  };

  // 비서실 지시 대상 → 릴레이 source
  var TARGET_SOURCES = {
    pickle: "pickle",
    muse: "web",
    claude: "claude",
    gemini: "gemini",
  };

  // 자동 회의 참가자 구성(서버 /api/muse-chat/send의 participants 배열)
  var PARTICIPANT_SETS = {
    three: ["agent-room", "claude", "gemini"],
    two: ["agent-room", "gemini"],
  };

  var PARTICIPANT_LABELS = {
    three: "메타 뮤즈 → 클로드 코드 → 제미나이",
    two: "메타 뮤즈 ↔ 제미나이",
  };

  var state = {
    token: "",
    email: "",
    tab: "office",
    officeTarget: "pickle",
    meetingMode: false,
    meetingTurns: 4,
    meetingParticipants: "three",
    feed: [],
    officeItems: [],
    hiddenIds: new Set(),
    tidyStack: [],
    acked: loadAcked(),
    sending: false,
    pollTimer: null,
    googleReady: false,
    toastTimer: null,
  };

  // ---------------------------------------------------------------------------
  // 유틸
  // ---------------------------------------------------------------------------
  function $(selector, root) {
    return (root || document).querySelector(selector);
  }

  function $$(selector, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(selector));
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function show(node) {
    if (node) node.classList.remove("hidden");
  }

  function hide(node) {
    if (node) node.classList.add("hidden");
  }

  function ApiError(status, detail) {
    this.status = status;
    this.detail = detail || "error";
  }

  function readSession() {
    try {
      var raw = storeGet(SESSION_KEY);
      if (!raw) return null;
      var parsed = JSON.parse(raw);
      if (!parsed || !parsed.token) return null;
      if (parsed.expires_at && parsed.expires_at * 1000 < Date.now()) {
        storeRemove(SESSION_KEY);
        return null;
      }
      return parsed;
    } catch (error) {
      return null;
    }
  }

  function saveSession(data) {
    storeSet(
      SESSION_KEY,
      JSON.stringify({ token: data.token, email: data.email, expires_at: data.expires_at })
    );
  }

  function clearSession() {
    state.token = "";
    state.email = "";
    storeRemove(SESSION_KEY);
  }

  function loadAcked() {
    try {
      var parsed = JSON.parse(storeGet(ACKED_KEY) || "[]");
      return new Set(Array.isArray(parsed) ? parsed.slice(-200) : []);
    } catch (error) {
      return new Set();
    }
  }

  function persistAcked() {
    try {
      storeSet(ACKED_KEY, JSON.stringify(Array.from(state.acked).slice(-200)));
    } catch (error) {
      /* noop */
    }
  }

  function fmtTime(iso) {
    if (!iso) return "";
    var date = new Date(iso);
    if (isNaN(date.getTime())) return "";
    return date.toLocaleTimeString("ko-KR", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }

  function fmtClock(date) {
    return date.toLocaleTimeString("ko-KR", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  }

  function isConfigured() {
    if (!BASE || !CLIENT_ID) return false;
    if (/YOUR_GOOGLE_CLIENT_ID/i.test(CLIENT_ID)) return false;
    if (/YOUR-RELAY/i.test(BASE)) return false;
    return true;
  }

  function messageFor(error) {
    if (!error) return "문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.";
    if (error.status === 403) return "허용되지 않은 계정이에요.";
    if (error.status === 429) return "요청이 너무 잦아요. 잠시 뒤 다시 시도해 주세요.";
    if (error.status === 401) return "세션이 만료되었어요.";
    if (error.status === 422) return "내용을 확인해 주세요.";
    if (error.status === 0) return "릴레이에 연결하지 못했어요.";
    return "문제가 생겼어요(" + error.status + "). 잠시 뒤 다시 시도해 주세요.";
  }

  function toast(message, duration) {
    var node = $("#toast");
    if (!node) return;
    node.textContent = message;
    node.classList.add("is-visible");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(function () {
      node.classList.remove("is-visible");
    }, duration || 2400);
  }

  // ---------------------------------------------------------------------------
  // API
  // ---------------------------------------------------------------------------
  function api(path, options) {
    var opts = options || {};
    var headers = {};
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    if (state.token) headers["Authorization"] = "Bearer " + state.token;

    return fetch(BASE + path, {
      method: opts.method || "GET",
      headers: headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      cache: "no-store",
    }).then(
      function (response) {
        if (response.status === 401) {
          handleUnauthorized();
          throw new ApiError(401, "unauthorized");
        }
        return response
          .json()
          .catch(function () {
            return null;
          })
          .then(function (data) {
            if (!response.ok) {
              var detail = data && data.detail;
              throw new ApiError(
                response.status,
                typeof detail === "string" ? detail : "request_failed"
              );
            }
            return data || {};
          });
      },
      function () {
        throw new ApiError(0, "network");
      }
    );
  }

  function handleUnauthorized() {
    if (!state.token) return;
    clearSession();
    stopPolling();
    showLogin("세션이 만료되었어요. 다시 로그인해 주세요.");
  }

  // ---------------------------------------------------------------------------
  // 화면 전환
  // ---------------------------------------------------------------------------
  function showSetup() {
    hide($("#login-view"));
    hide($("#app-view"));
    show($("#setup-view"));
  }

  function showLogin(message) {
    hide($("#app-view"));
    hide($("#setup-view"));
    show($("#login-view"));
    var note = $("#login-note");
    if (note) note.textContent = message || "허용된 Google 계정으로만 들어올 수 있어요.";
    window.setTimeout(renderGoogleButton, 0);
  }

  function updateEmail() {
    var node = $("#user-email");
    if (!node) return;
    node.textContent = state.email || "로그인됨";
    node.title = state.email || "";
  }

  function showApp() {
    hide($("#login-view"));
    hide($("#setup-view"));
    show($("#app-view"));
    updateEmail();
    switchTab(state.tab || "office");
  }

  function switchTab(tab) {
    state.tab = tab === "chat" ? "chat" : "office";
    $$(".tab").forEach(function (button) {
      var active = button.getAttribute("data-tab") === state.tab;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
    $("#tab-office").classList.toggle("hidden", state.tab !== "office");
    $("#tab-chat").classList.toggle("hidden", state.tab !== "chat");
    startPolling();
    if (state.tab === "office") {
      syncOffice();
    } else {
      syncChat(true);
    }
  }

  // ---------------------------------------------------------------------------
  // 폴링
  // ---------------------------------------------------------------------------
  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function startPolling() {
    stopPolling();
    if (!state.token) return;
    var interval = state.tab === "office" ? OFFICE_POLL_MS : CHAT_POLL_MS;
    state.pollTimer = setInterval(function () {
      if (document.visibilityState !== "visible") return;
      if (state.tab === "office") syncOffice();
      else syncChat(false);
    }, interval);
  }

  function resetPollingTimer() {
    if (state.pollTimer) startPolling();
  }

  function setSync(id, text, isError) {
    var node = $("#" + id);
    if (!node) return;
    node.textContent = text;
    node.classList.toggle("is-error", !!isError);
  }

  // ---------------------------------------------------------------------------
  // 비서실 지시
  // ---------------------------------------------------------------------------
  function syncOffice() {
    if (!state.token) return Promise.resolve();
    return api("/api/agent-chat/feed?limit=100")
      .then(function (data) {
        state.feed = Array.isArray(data.items) ? data.items : [];
        state.officeItems = state.feed.filter(function (item) {
          return !item.meeting_id;
        }).slice(-10);
        renderOffice();
        setSync("office-sync", "동기화 " + fmtClock(new Date()));
        ackVisibleItems();
      })
      .catch(function (error) {
        if (error.status === 401) return;
        setSync("office-sync", "연결 끊김 " + fmtClock(new Date()), true);
      });
  }

  function agentKey(source) {
    return AGENTS[source] ? source : "muse";
  }

  function agentName(source) {
    return AGENTS[agentKey(source)].name;
  }

  function agentMark(source) {
    return AGENTS[agentKey(source)].mark;
  }

  function miniAvatar(source) {
    var key = agentKey(source);
    return el("span", "mini-avatar " + key, agentMark(key));
  }

  function renderOffice() {
    var list = $("#office-list");
    if (!list) return;
    var nearEnd = true;
    list.innerHTML = "";
    if (!state.officeItems.length) {
      var empty = el("p", "empty");
      empty.innerHTML = "아직 지시가 없어요.<br />아래에 한 가지만 적어 보세요.";
      list.appendChild(empty);
      return;
    }
    state.officeItems.forEach(function (item) {
      list.appendChild(officeCard(item));
    });
    if (nearEnd) list.scrollTop = list.scrollHeight;
  }

  function officeCard(item) {
    var card = el("article", "office-card");
    var top = el("div", "office-card-top");
    var chip = el("span", "who-chip");
    chip.appendChild(miniAvatar(item.source));
    chip.appendChild(el("span", null, agentName(item.source)));
    top.appendChild(chip);
    top.appendChild(el("span", "time", fmtTime(item.created_at)));
    card.appendChild(top);
    card.appendChild(el("p", "office-question", item.message));

    if (item.reply) {
      var answer = el("div", "office-answer");
      var label = el("div", "answer-label");
      label.appendChild(el("span", null, "↳ " + agentName(item.source) + "의 답변"));
      answer.appendChild(label);
      answer.appendChild(el("p", null, item.reply));
      card.appendChild(answer);
    } else {
      var waiting = el("div", "waiting-line");
      waiting.appendChild(el("span", null, "답변을 기다려요"));
      waiting.appendChild(dots());
      card.appendChild(waiting);
    }
    return card;
  }

  function dots() {
    var wrap = el("span", "dots");
    wrap.appendChild(el("i"));
    wrap.appendChild(el("i"));
    wrap.appendChild(el("i"));
    return wrap;
  }

  function ackVisibleItems() {
    var ids = state.officeItems
      .filter(function (item) {
        return item.status === "done" && !item.acked && !state.acked.has(item.id);
      })
      .map(function (item) {
        return item.id;
      });
    if (!ids.length) return;
    ids.forEach(function (id) {
      state.acked.add(id);
    });
    persistAcked();
    api("/api/muse-chat/ack", { method: "POST", body: { ids: ids } }).catch(function () {
      ids.forEach(function (id) {
        state.acked.delete(id);
      });
      persistAcked();
    });
  }

  function sendOffice(event) {
    event.preventDefault();
    var input = $("#office-input");
    var text = input.value.trim();
    if (!text || state.sending) return;
    state.sending = true;
    setSendBusy(true);
    api("/api/muse-chat/send", {
      method: "POST",
      body: {
        message: text,
        source: TARGET_SOURCES[state.officeTarget] || "pickle",
        meeting_turns: 1,
      },
    })
      .then(function () {
        input.value = "";
        autoGrow(input);
        return syncOffice();
      })
      .then(function () {
        resetPollingTimer();
      })
      .catch(function (error) {
        if (error.status !== 401) toast(messageFor(error));
      })
      .then(function () {
        state.sending = false;
        setSendBusy(false);
      });
  }

  function setSendBusy(busy) {
    ["#office-send", "#chat-send"].forEach(function (selector) {
      var button = $(selector);
      if (button) button.disabled = busy;
    });
  }

  // ---------------------------------------------------------------------------
  // 에이전트 채팅방
  // ---------------------------------------------------------------------------
  function syncChat(forceScroll) {
    if (!state.token) return Promise.resolve();
    var feed = $("#chat-feed");
    var stick = feed ? feed.scrollHeight - feed.scrollTop - feed.clientHeight < 90 : true;
    return api("/api/agent-chat/feed?limit=" + MAX_CHAT_ITEMS)
      .then(function (data) {
        state.feed = Array.isArray(data.items) ? data.items : [];
        renderChat(forceScroll || stick);
        setSync("chat-sync", "동기화 " + fmtClock(new Date()));
      })
      .catch(function (error) {
        if (error.status === 401) return;
        setSync("chat-sync", "연결 끊김 " + fmtClock(new Date()), true);
      });
  }

  function displayMessage(item) {
    var text = item.message || "";
    if (item.meeting_id && Number(item.turn_index) === 1) {
      text = text.replace(HEADER_RE, "");
    }
    return text;
  }

  function turnLabel(item) {
    if (!item.meeting_id || !item.max_turns || item.max_turns < 2) return "";
    return "회의 " + item.turn_index + "/" + item.max_turns;
  }

  function messageNode(role, name, time, text, label) {
    var row = el("div", "msg " + role);
    var avatar = el("div", "avatar " + role, role === "me" ? "나" : agentMark(role));
    var stack = el("div", "msg-stack");
    var meta = el("div", "msg-meta");
    meta.appendChild(el("span", "msg-name", name));
    if (label) meta.appendChild(el("span", "turn-chip", label));
    meta.appendChild(el("span", "msg-time", time));
    stack.appendChild(meta);
    stack.appendChild(el("div", "bubble", text));
    row.appendChild(avatar);
    row.appendChild(stack);
    return row;
  }

  function waitingNode(text, role) {
    var row = el("div", "chat-waiting" + (role === "me" ? " align-right" : ""));
    row.appendChild(el("span", null, text));
    row.appendChild(dots());
    return row;
  }

  function renderChat(forceScroll) {
    var feed = $("#chat-feed");
    if (!feed) return;
    feed.innerHTML = "";

    if (state.hiddenIds.size) {
      feed.appendChild(el("div", "divider", "이전 대화 " + state.hiddenIds.size + "개 접힘"));
    }

    if (!state.feed.length) {
      var empty = el("p", "empty");
      empty.innerHTML = "첫 대화를 시작해 보세요.<br />왼쪽은 피클·뮤즈·클로드·제미나이, 오른쪽은 나예요.";
      feed.appendChild(empty);
      return;
    }

    var rendered = 0;
    state.feed.forEach(function (item) {
      if (state.hiddenIds.has(item.id)) return;
      rendered += 1;
      var meeting = !!item.meeting_id && Number(item.max_turns) > 1;
      var relay = meeting && Number(item.turn_index) > 1;
      var label = turnLabel(item);

      if (relay) {
        var target = agentName(item.source) + (item.source === "pickle" ? " AI" : "");
        var text =
          "🤝 회의 " +
          item.turn_index +
          "/" +
          item.max_turns +
          " · " +
          target +
          (item.status === "done" ? " 답변 도착" : "에게 전달 중");
        feed.appendChild(el("div", "relay", text));
      } else {
        feed.appendChild(
          messageNode("me", "나", fmtTime(item.created_at), displayMessage(item), label)
        );
      }

      if (item.reply) {
        feed.appendChild(
          messageNode(
            agentKey(item.source),
            agentName(item.source),
            fmtTime(item.replied_at),
            item.reply,
            label
          )
        );
      } else {
        var waitingText = meeting ? "다음 답변을 기다려요" : "답변을 기다려요";
        // 3자 회의의 클로드 턴은 PC 클로드 코드가 답해야 넘어간다.
        if (meeting && item.source === "claude") {
          waitingText = "PC 클로드 코드 답변을 기다려요";
        }
        feed.appendChild(
          waitingNode(
            waitingText,
            relay ? "muse" : agentKey(item.source)
          )
        );
      }
    });

    if (!rendered) {
      var allHidden = el("p", "empty", "모든 대화를 접었어요. 되돌리기를 누르면 다시 보여요.");
      feed.appendChild(allHidden);
    }

    if (forceScroll) feed.scrollTop = feed.scrollHeight;
  }

  function sendChat(event) {
    event.preventDefault();
    var input = $("#chat-input");
    var text = input.value.trim();
    if (!text || state.sending) return;
    state.sending = true;
    setSendBusy(true);
    var body = state.meetingMode
      ? { message: text, meeting_turns: state.meetingTurns }
      : { message: text, source: "web", meeting_turns: 1 };
    if (state.meetingMode) {
      body.participants = PARTICIPANT_SETS[state.meetingParticipants] || PARTICIPANT_SETS.three;
    }
    api("/api/muse-chat/send", { method: "POST", body: body })
      .then(function () {
        input.value = "";
        autoGrow(input);
        return syncChat(true);
      })
      .then(function () {
        resetPollingTimer();
      })
      .catch(function (error) {
        if (error.status !== 401) toast(messageFor(error));
      })
      .then(function () {
        state.sending = false;
        setSendBusy(false);
      });
  }

  // ---------------------------------------------------------------------------
  // 정리 · 되돌리기 (화면에서만)
  // ---------------------------------------------------------------------------
  function tidy() {
    if (!state.feed.length) {
      toast("접을 대화가 없어요.");
      return;
    }
    var ids = state.feed.map(function (item) {
      return item.id;
    });
    if (!ids.some(function (id) { return !state.hiddenIds.has(id); })) {
      toast("이미 모두 접혀 있어요.");
      return;
    }
    state.tidyStack.push(ids);
    ids.forEach(function (id) {
      state.hiddenIds.add(id);
    });
    renderChat(true);
    updateUndoButton();
    toast(ids.length + "개 대화를 접었어요 (화면에서만)");
  }

  function undoTidy() {
    var last = state.tidyStack.pop();
    if (!last) return;
    last.forEach(function (id) {
      state.hiddenIds.delete(id);
    });
    renderChat(true);
    updateUndoButton();
    toast("대화를 되돌렸어요");
  }

  function updateUndoButton() {
    var button = $("#undo-button");
    if (button) button.disabled = state.tidyStack.length === 0;
  }

  // ---------------------------------------------------------------------------
  // 작성 모드
  // ---------------------------------------------------------------------------
  function setMeetingMode(on) {
    state.meetingMode = !!on;
    $("#mode-single").classList.toggle("is-active", !on);
    $("#mode-single").setAttribute("aria-pressed", String(!on));
    $("#mode-meeting").classList.toggle("is-active", !!on);
    $("#mode-meeting").setAttribute("aria-pressed", String(!!on));
    $("#turn-pills").classList.toggle("hidden", !on);
    $("#participant-pills").classList.toggle("hidden", !on);
    updateComposerCopy();
  }

  function setTurns(turns) {
    state.meetingTurns = turns;
    try {
      storeSet(TURNS_KEY, String(turns));
    } catch (error) {
      /* noop */
    }
    $$(".turn-pill").forEach(function (pill) {
      var active = Number(pill.getAttribute("data-turns")) === turns;
      pill.classList.toggle("is-active", active);
      pill.setAttribute("aria-pressed", String(active));
    });
    updateComposerCopy();
  }

  function updateComposerCopy() {
    var input = $("#chat-input");
    var guidance = $("#chat-guidance");
    if (!input || !guidance) return;
    if (state.meetingMode) {
      var three = state.meetingParticipants === "three";
      input.placeholder =
        state.meetingTurns +
        "턴 " +
        (three ? "3자 회의" : "회의") +
        " 주제를 적어 주세요";
      guidance.textContent =
        state.meetingTurns +
        "턴 회의 · " +
        (PARTICIPANT_LABELS[state.meetingParticipants] || PARTICIPANT_LABELS.three) +
        " 순서로 답해요";
    } else {
      input.placeholder = "메타 뮤즈에게 한 가지만 물어보세요";
      guidance.textContent = "한 번 묻고 한 번 답해요 · 답은 메타 뮤즈가 드려요";
    }
  }

  function setParticipants(choice) {
    state.meetingParticipants = PARTICIPANT_SETS[choice] ? choice : "three";
    try {
      storeSet(PARTICIPANTS_KEY, state.meetingParticipants);
    } catch (error) {
      /* noop */
    }
    $$(".participant-pill").forEach(function (pill) {
      var active = pill.getAttribute("data-participants") === state.meetingParticipants;
      pill.classList.toggle("is-active", active);
      pill.setAttribute("aria-pressed", String(active));
    });
    updateComposerCopy();
  }

  function setOfficeTarget(target) {
    state.officeTarget = TARGET_SOURCES[target] ? target : "pickle";
    $$(".target-pill").forEach(function (pill) {
      var active = pill.getAttribute("data-target") === state.officeTarget;
      pill.classList.toggle("is-active", active);
      pill.setAttribute("aria-pressed", String(active));
    });
    var input = $("#office-input");
    if (input) {
      input.placeholder = agentName(TARGET_SOURCES[state.officeTarget]) + "에게 한 가지만 물어보세요";
      input.setAttribute("aria-label", input.placeholder);
    }
  }

  function autoGrow(element) {
    if (!element) return;
    element.style.height = "auto";
    element.style.height = Math.min(element.scrollHeight, 120) + "px";
  }

  function composerKeydown(event, form) {
    autoGrow(event.target);
    if (event.key !== "Enter" || event.shiftKey) return;
    if (event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (typeof form.requestSubmit === "function") form.requestSubmit();
  }

  // ---------------------------------------------------------------------------
  // Google 로그인
  // ---------------------------------------------------------------------------
  function initGoogle(attempt) {
    if (state.googleReady) return;
    if (!(window.google && window.google.accounts && window.google.accounts.id)) {
      if (attempt < 40) {
        window.setTimeout(function () {
          initGoogle(attempt + 1);
        }, 250);
      } else {
        var note = $("#login-note");
        if (note && !$("#login-view").classList.contains("hidden")) {
          note.textContent = "Google 로그인 스크립트를 불러오지 못했어요. 네트워크를 확인해 주세요.";
        }
      }
      return;
    }
    window.google.accounts.id.initialize({
      client_id: CLIENT_ID,
      callback: onGoogleCredential,
      auto_select: false,
      cancel_on_tap_outside: true,
      ux_mode: "popup",
      locale: "ko",
    });
    state.googleReady = true;
    renderGoogleButton();
  }

  function renderGoogleButton() {
    var slot = $("#google-button");
    if (!slot || !state.googleReady || !window.google) return;
    if ($("#login-view").classList.contains("hidden")) return;
    slot.innerHTML = "";
    var width = Math.min(320, Math.max(200, Math.floor(slot.clientWidth || 300)));
    window.google.accounts.id.renderButton(slot, {
      type: "standard",
      theme: "filled_black",
      size: "large",
      shape: "pill",
      text: "signin_with",
      logo_alignment: "left",
      locale: "ko",
      width: width,
    });
  }

  function onGoogleCredential(response) {
    if (!response || !response.credential) return;
    api("/api/auth/google", {
      method: "POST",
      body: { id_token: response.credential },
    })
      .then(function (data) {
        state.token = data.session_token;
        state.email = data.email || "";
        saveSession({
          token: data.session_token,
          email: data.email,
          expires_at: data.expires_at,
        });
        showApp();
        toast("로그인했어요");
      })
      .catch(function (error) {
        var note = $("#login-note");
        if (note) note.textContent = messageFor(error);
      });
  }

  function logout() {
    clearSession();
    stopPolling();
    state.feed = [];
    state.officeItems = [];
    state.hiddenIds = new Set();
    state.tidyStack = [];
    updateUndoButton();
    if (state.googleReady && window.google && window.google.accounts) {
      window.google.accounts.id.disableAutoSelect();
    }
    showLogin("로그아웃했어요.");
  }

  function verifySession() {
    api("/api/session")
      .then(function (data) {
        if (data && data.principal && data.principal !== "shared-key") {
          state.email = data.principal;
          updateEmail();
        }
      })
      .catch(function (error) {
        if (error.status !== 401) {
          setSync(state.tab === "office" ? "office-sync" : "chat-sync", "연결 끊김 " + fmtClock(new Date()), true);
        }
      });
  }

  // ---------------------------------------------------------------------------
  // 시작
  // ---------------------------------------------------------------------------
  function bindEvents() {
    $$(".tab").forEach(function (button) {
      button.addEventListener("click", function () {
        switchTab(button.getAttribute("data-tab"));
      });
    });

    $$(".target-pill").forEach(function (pill) {
      pill.addEventListener("click", function () {
        setOfficeTarget(pill.getAttribute("data-target"));
      });
    });

    $$(".turn-pill").forEach(function (pill) {
      pill.addEventListener("click", function () {
        setTurns(Number(pill.getAttribute("data-turns")));
      });
    });

    $$(".participant-pill").forEach(function (pill) {
      pill.addEventListener("click", function () {
        setParticipants(pill.getAttribute("data-participants"));
      });
    });

    $("#mode-single").addEventListener("click", function () {
      setMeetingMode(false);
    });
    $("#mode-meeting").addEventListener("click", function () {
      setMeetingMode(true);
    });

    $("#office-form").addEventListener("submit", sendOffice);
    $("#chat-form").addEventListener("submit", sendChat);
    $("#office-input").addEventListener("keydown", function (event) {
      composerKeydown(event, $("#office-form"));
    });
    $("#chat-input").addEventListener("keydown", function (event) {
      composerKeydown(event, $("#chat-form"));
    });
    $("#office-input").addEventListener("input", function (event) {
      autoGrow(event.target);
    });
    $("#chat-input").addEventListener("input", function (event) {
      autoGrow(event.target);
    });

    $("#tidy-button").addEventListener("click", tidy);
    $("#undo-button").addEventListener("click", undoTidy);
    $("#logout-button").addEventListener("click", logout);

    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState !== "visible" || !state.token) return;
      if (state.tab === "office") syncOffice();
      else syncChat(false);
    });

    var resizeTimer = null;
    window.addEventListener("resize", function () {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function () {
        if (!$("#login-view").classList.contains("hidden")) renderGoogleButton();
      }, 250);
    });
  }

  function restorePreferences() {
    try {
      var turns = Number(storeGet(TURNS_KEY));
      if ([4, 6, 8].indexOf(turns) !== -1) state.meetingTurns = turns;
      var participants = storeGet(PARTICIPANTS_KEY);
      if (PARTICIPANT_SETS[participants]) state.meetingParticipants = participants;
    } catch (error) {
      /* noop */
    }
    setTurns(state.meetingTurns);
    setParticipants(state.meetingParticipants);
    setMeetingMode(false);
    setOfficeTarget("pickle");
  }

  function boot() {
    bindEvents();
    restorePreferences();
    if (!isConfigured()) {
      showSetup();
      return;
    }
    var saved = readSession();
    if (saved) {
      state.token = saved.token;
      state.email = saved.email || "";
    }
    updateUndoButton();
    if (state.token) {
      showApp();
      verifySession();
    } else {
      showLogin();
    }
    initGoogle(0);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  // 테스트·디버깅용 최소 노출(비밀값 없음)
  window.AIOffice = {
    state: state,
    refresh: function () {
      return state.tab === "office" ? syncOffice() : syncChat(true);
    },
  };
})();
