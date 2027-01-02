// Matchday fan page: catch-up over HTTPS, then live updates over an AppSync Events WebSocket.
// Vanilla JS, no build step, no libraries. Every message has the same shapes as the catch-up
// response (services/common/live_event.py): a state object and a list of key events.
"use strict";

(function () {
  const params = new URLSearchParams(location.search);
  const matchId = (params.get("match") || "3895232").replace(/\D/g, "") || "3895232";
  const demo = params.has("demo");
  const api = params.get("api") || ""; // e.g. https://dxxxx.cloudfront.net for a local page

  // commentary: eventId -> the goal's one-line AI commentary (Phase 6, ADR 0008).
  const model = { state: null, events: new Map(), latencies: [], commentary: new Map() };
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";

  // --- merging: events by eventId, state by lastSeq -----------------------------------------

  function accept(state, events, { live = false } = {}) {
    if (state) {
      const current = model.state;
      // Fewer stored key events than we hold means the state was reset for a new replay.
      if (current && state.keyEvents < current.keyEvents && state.lastSeq < current.lastSeq) {
        model.events.clear();
        model.commentary.clear();
        model.state = null;
      }
      if (!model.state || state.lastSeq >= model.state.lastSeq) model.state = state;
    }
    const fresh = [];
    for (const event of events || []) {
      if (!model.events.has(event.eventId)) fresh.push(event.eventId);
      model.events.set(event.eventId, event);
      // A repeated goal without its commentary must not erase the one we already show.
      if (event.commentary) model.commentary.set(event.eventId, event.commentary);
    }
    if (live) measure(events);
    render(new Set(fresh));
    // A message we never got (or a page that slept) shows as a gap: fetch the full picture.
    if (model.state && model.state.keyEvents > model.events.size) scheduleCatchUp();
  }

  function acceptCommentary(message) {
    if (!message.eventId || typeof message.text !== "string") return;
    model.commentary.set(message.eventId, message.text);
    render(new Set([message.eventId]));
  }

  function measure(events) {
    const stamped = (events || []).filter((e) => e.emittedAt);
    if (!stamped.length) return;
    const newest = stamped[stamped.length - 1];
    const ms = Date.now() - Date.parse(newest.emittedAt);
    if (!(ms >= 0 && ms < 60000)) return; // clocks too far apart to say anything
    model.latencies.push(ms);
    const sorted = [...model.latencies].sort((a, b) => a - b);
    const median = sorted[Math.floor(sorted.length / 2)];
    const el = $("latency");
    el.hidden = false;
    el.replaceChildren(
      "Pitch → this screen: ",
      strong(`${(ms / 1000).toFixed(2)} s`),
      ` (median ${(median / 1000).toFixed(2)} s over ${sorted.length} updates; approximate, uses your device clock)`
    );
  }

  function strong(text) {
    const el = document.createElement("strong");
    el.textContent = text;
    return el;
  }

  // --- catch-up --------------------------------------------------------------------------

  let catchUpTimer = null;
  function scheduleCatchUp() {
    if (catchUpTimer || demo) return;
    catchUpTimer = setTimeout(() => {
      catchUpTimer = null;
      catchUp().catch(() => {});
    }, 2500); // past the 2 s edge cache, so the answer is newer than the gap
  }

  async function catchUp() {
    const response = await fetch(`${api}/api/matches/${matchId}`, { cache: "no-store" });
    const body = await response.json();
    if (response.ok) accept(body.state, body.events);
    return body.realtime;
  }

  // --- AppSync Events WebSocket -----------------------------------------------------------

  function base64Url(text) {
    const bytes = new TextEncoder().encode(text);
    let binary = "";
    bytes.forEach((b) => (binary += String.fromCharCode(b)));
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function connect(realtime, attempt = 0) {
    const auth = { host: realtime.httpHost, "x-api-key": realtime.apiKey };
    const socket = new WebSocket(`wss://${realtime.realtimeHost}/event/realtime`, [
      "aws-appsync-event-ws",
      `header-${base64Url(JSON.stringify(auth))}`,
    ]);
    let timeoutMs = 300000;
    let alive = null;
    const keepAlive = () => {
      clearTimeout(alive);
      alive = setTimeout(() => socket.close(), timeoutMs);
    };

    socket.onopen = () => socket.send(JSON.stringify({ type: "connection_init" }));
    socket.onmessage = (message) => {
      const data = JSON.parse(message.data);
      keepAlive();
      if (data.type === "connection_ack") {
        timeoutMs = data.connectionTimeoutMs || timeoutMs;
        socket.send(
          JSON.stringify({
            type: "subscribe",
            id: crypto.randomUUID ? crypto.randomUUID() : String(Date.now()),
            channel: realtime.channel,
            authorization: auth,
          })
        );
      } else if (data.type === "subscribe_success") {
        attempt = 0;
        setConnection("Live", "live");
        catchUp().catch(() => {}); // closes the gap between the first catch-up and now
      } else if (data.type === "data") {
        const update = JSON.parse(data.event);
        if (update.type === "update") accept(update.state, update.events, { live: true });
        else if (update.type === "commentary") acceptCommentary(update);
      } else if (data.type === "subscribe_error" || data.type === "error") {
        setConnection("Live updates unavailable", "down");
      }
    };
    socket.onclose = () => {
      clearTimeout(alive);
      setConnection("Reconnecting…", "down");
      const wait = Math.min(30000, 1000 * 2 ** attempt) + Math.random() * 500;
      setTimeout(() => connect(realtime, attempt + 1), wait);
    };
  }

  function setConnection(text, kind) {
    const el = $("connection");
    el.textContent = text;
    el.className = `connection ${kind || ""}`;
  }

  // --- rendering ---------------------------------------------------------------------------

  function teamName(side) {
    const state = model.state;
    if (!state) return side === "home" ? "Home" : "Away";
    return side === "home" ? state.homeTeam : state.awayTeam;
  }

  function sortedEvents() {
    return [...model.events.values()].sort((a, b) => a.seq - b.seq);
  }

  function render(fresh = new Set()) {
    const s = model.state;
    if (s) {
      $("home-name").textContent = $("legend-home").textContent = s.homeTeam;
      $("away-name").textContent = $("legend-away").textContent = s.awayTeam;
      $("home-goals").textContent = s.home.goals;
      $("away-goals").textContent = s.away.goals;
      $("home-xg").textContent = s.home.xg.toFixed(2);
      $("away-xg").textContent = s.away.xg.toFixed(2);
      $("home-shots").textContent = `${s.home.shots} (${s.home.shotsOnTarget})`;
      $("away-shots").textContent = `${s.away.shots} (${s.away.shotsOnTarget})`;
      $("home-cards").textContent = cards(s.home);
      $("away-cards").textContent = cards(s.away);
      const clock = s.matchClock ? `${parseInt(s.matchClock, 10)}'` : "";
      $("status").textContent =
        s.status === "Live" ? `Live · ${clock}` : s.status === "Full time" ? "Full time" : s.status;
      document.title = `${s.homeTeam} ${s.home.goals}:${s.away.goals} ${s.awayTeam} – Matchday`;
    }
    const events = sortedEvents();
    renderFeed(events, fresh);
    renderRace(events);
    renderTable(events);
  }

  function cards(side) {
    const yellow = side.yellowCards || 0;
    const red = side.redCards || 0;
    return red ? `${yellow} yellow, ${red} red` : `${yellow}`;
  }

  // Own Goal Against mirrors Own Goal For; Starting XI is not news.
  const HIDDEN = new Set(["Starting XI", "Own Goal Against"]);

  function describe(event) {
    const who = event.player || event.team;
    if (event.type === "Own Goal For") return { title: `GOAL – own goal`, detail: `for ${event.team}` };
    if (event.type === "Shot") {
      if (event.isGoal) return { title: `GOAL – ${who}`, detail: penalty(event) };
      const outcome = OUTCOMES[event.outcome] || (event.outcome || "shot").toLowerCase();
      return { title: `Shot – ${who}`, detail: `${outcome}${penalty(event) ? ", " + penalty(event) : ""}` };
    }
    if (event.type === "Substitution") {
      return { title: `Substitution – ${event.team}`, detail: `${event.replacement || "?"} for ${who}` };
    }
    if (event.card) return { title: `${event.card} – ${who}`, detail: event.team };
    if (event.type === "Half Start") return { title: periodName(event.period, "starts"), detail: "" };
    if (event.type === "Half End") return { title: periodName(event.period, "ends"), detail: "" };
    return { title: `${event.type} – ${who}`, detail: "" };
  }

  // StatsBomb shot outcomes in plain words.
  const OUTCOMES = {
    "Off T": "off target",
    Wayward: "well wide",
    Post: "hit the post",
    Saved: "saved",
    "Saved to Post": "saved onto the post",
    "Saved Off Target": "saved",
    Blocked: "blocked",
  };

  function penalty(event) {
    return event.shotType === "Penalty" ? "penalty" : "";
  }

  function periodName(period, verb) {
    const names = { 1: "First half", 2: "Second half", 3: "Extra time, first half", 4: "Extra time, second half", 5: "Penalty shoot-out" };
    return `${names[period] || "Period " + period} ${verb}`;
  }

  function renderFeed(events, fresh) {
    const items = [];
    const seenHalf = new Set();
    for (const event of [...events].reverse()) {
      if (HIDDEN.has(event.type)) continue;
      // Both teams log Half Start/End: show it once.
      if (event.type === "Half Start" || event.type === "Half End") {
        const key = `${event.type}-${event.period}`;
        if (seenHalf.has(key)) continue;
        seenHalf.add(key);
      }
      const { title, detail } = describe(event);
      const li = document.createElement("li");
      if (event.isGoal) li.classList.add("goal");
      if (fresh.has(event.eventId)) li.classList.add("fresh");
      const clock = document.createElement("span");
      clock.className = "clock";
      clock.textContent = `${parseInt(event.matchClock, 10)}'`;
      const swatch = document.createElement("span");
      const side = event.type === "Own Goal For" ? event.scoringSide : event.side;
      if (side && !event.type.startsWith("Half")) swatch.className = `swatch swatch-${side}`;
      const what = document.createElement("span");
      what.className = "what";
      what.textContent = title;
      if (detail) {
        const small = document.createElement("small");
        small.textContent = detail;
        what.append(small);
      }
      const line = model.commentary.get(event.eventId);
      if (line) {
        const note = document.createElement("small");
        note.className = "commentary";
        const label = document.createElement("span");
        label.className = "ai-label";
        label.textContent = "AI commentary";
        note.append(label, " ", line);
        what.append(note);
      }
      const xg = document.createElement("span");
      xg.className = "xg";
      if (typeof event.xg === "number") xg.textContent = `xG ${event.xg.toFixed(2)}`;
      li.append(clock, swatch, what, xg);
      items.push(li);
    }
    $("feed").replaceChildren(...items);
  }

  function renderTable(events) {
    const rows = events
      .filter((e) => e.type === "Shot" && e.period < 5)
      .map((e) => {
        const tr = document.createElement("tr");
        for (const [value, cls] of [
          [e.matchClock, ""],
          [e.team, ""],
          [e.player || "", ""],
          [e.isGoal ? "Goal" : e.outcome || "", ""],
          [typeof e.xg === "number" ? e.xg.toFixed(2) : "–", "num"],
        ]) {
          const td = document.createElement("td");
          td.textContent = value;
          if (cls) td.className = cls;
          tr.append(td);
        }
        return tr;
      });
    $("shot-rows").replaceChildren(...rows);
  }

  // --- xG race chart -------------------------------------------------------------------------

  // A chart minute that keeps running through stoppage time: StatsBomb's second-half clock
  // restarts at 45:00, so each period is shifted by how long the periods before it overran.
  const PERIOD_START = { 1: 0, 2: 45, 3: 90, 4: 105, 5: 120 };

  function timeline(events) {
    const ends = {};
    for (const e of events) if (e.type === "Half End") ends[e.period] = Math.max(ends[e.period] || 0, minutes(e));
    const shift = {};
    let carried = 0;
    for (const p of [1, 2, 3, 4, 5]) {
      shift[p] = carried;
      const nominalEnd = PERIOD_START[p + 1] ?? PERIOD_START[p];
      if (ends[p] !== undefined) carried += Math.max(0, ends[p] - nominalEnd);
    }
    return (e) => minutes(e) + (shift[e.period] || 0);
  }

  function minutes(event) {
    const [m, s] = event.matchClock.split(":").map(Number);
    return m + s / 60;
  }

  function renderRace(events) {
    const svg = $("race");
    const width = svg.clientWidth || 640;
    const height = svg.clientHeight || 260;
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    const narrow = width < 480;
    const pad = { top: 12, right: narrow ? 76 : 112, bottom: 24, left: 32 };
    const x = timeline(events);
    const shots = events.filter((e) => e.type === "Shot" && e.period < 5 && typeof e.xg === "number");
    const ownGoals = events.filter((e) => e.type === "Own Goal For");
    const last = events.length ? Math.max(...events.map(x)) : 0;
    const xMax = Math.max(90, Math.ceil(last));
    const now = model.state && model.state.status === "Full time" ? last : Math.max(last, 0);

    const series = {};
    for (const side of ["home", "away"]) {
      let total = 0;
      const points = [[0, 0]];
      const goals = [];
      for (const shot of shots.filter((s) => s.side === side)) {
        points.push([x(shot), total]);
        total += shot.xg;
        points.push([x(shot), total]);
        if (shot.isGoal) goals.push([x(shot), total, shot]);
      }
      for (const og of ownGoals.filter((o) => o.scoringSide === side)) {
        const at = x(og);
        const before = points.filter((p) => p[0] <= at).pop();
        goals.push([at, before ? before[1] : 0, og]);
      }
      points.push([now, total]);
      series[side] = { points, goals, total };
    }
    const yMax = Math.max(1, Math.ceil(Math.max(series.home.total, series.away.total) * 2) / 2);
    const sx = (m) => pad.left + (m / xMax) * (width - pad.left - pad.right);
    const sy = (v) => height - pad.bottom - (v / yMax) * (height - pad.top - pad.bottom);

    const nodes = [];
    const el = (name, attrs, text) => {
      const node = document.createElementNS(SVG, name);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      if (text !== undefined) node.textContent = text;
      nodes.push(node);
      return node;
    };

    const yStep = yMax <= 1.5 ? 0.5 : 1;
    for (let v = 0; v <= yMax + 1e-9; v += yStep) {
      el("line", { class: v === 0 ? "axis" : "grid", x1: sx(0), x2: sx(xMax), y1: sy(v), y2: sy(v) });
      el("text", { class: "tick", x: pad.left - 6, y: sy(v) + 4, "text-anchor": "end" }, v.toFixed(1));
    }
    for (const m of narrow ? [0, 45, 90] : [0, 15, 30, 45, 60, 75, 90]) {
      el("text", { class: "tick", x: sx(m), y: height - 6, "text-anchor": "middle" }, m === 0 ? "0'" : `${m}'`);
    }
    el("line", { class: "half", x1: sx(45), x2: sx(45), y1: sy(yMax), y2: sy(0) });

    for (const side of ["home", "away"]) {
      const d = series[side].points.map((p, i) => `${i ? "L" : "M"}${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join("");
      el("path", { class: `line line-${side}`, d });
    }
    for (const side of ["home", "away"]) {
      for (const [m, v] of series[side].goals) el("circle", { class: `goal goal-${side}`, cx: sx(m), cy: sy(v), r: 5 });
    }
    // Direct labels at the line ends, nudged apart when the totals are close.
    let yHome = sy(series.home.total);
    let yAway = sy(series.away.total);
    if (Math.abs(yHome - yAway) < 16) {
      const mid = (yHome + yAway) / 2;
      const up = series.home.total >= series.away.total;
      yHome = mid + (up ? -8 : 8);
      yAway = mid + (up ? 8 : -8);
    }
    const labelX = sx(now) + 8;
    el("text", { class: "end-label", x: labelX, y: yHome + 4 }, `${short(teamName("home"), narrow)} ${series.home.total.toFixed(2)}`);
    el("text", { class: "end-label", x: labelX, y: yAway + 4 }, `${short(teamName("away"), narrow)} ${series.away.total.toFixed(2)}`);

    const cross = el("line", { class: "crosshair", x1: 0, x2: 0, y1: sy(yMax), y2: sy(0), visibility: "hidden" });
    svg.replaceChildren(...nodes);

    const tooltip = $("tooltip");
    const valueAt = (side, m) => {
      let value = 0;
      for (const [pm, pv] of series[side].points) if (pm <= m) value = pv;
      return value;
    };
    svg.onpointermove = (e) => {
      const box = svg.getBoundingClientRect();
      const px = ((e.clientX - box.left) / box.width) * width;
      const m = Math.max(0, Math.min(now, ((px - pad.left) / (width - pad.left - pad.right)) * xMax));
      cross.setAttribute("x1", sx(m));
      cross.setAttribute("x2", sx(m));
      cross.setAttribute("visibility", "visible");
      const rows = ["home", "away"].map((side) => {
        const row = document.createElement("div");
        row.className = "row";
        const sw = document.createElement("span");
        sw.className = `swatch swatch-${side}`;
        const text = document.createElement("span");
        text.textContent = `${teamName(side)} ${valueAt(side, m).toFixed(2)}`;
        row.append(sw, text);
        return row;
      });
      const head = document.createElement("div");
      head.textContent = `${Math.floor(m)}' (chart minute)`;
      tooltip.replaceChildren(head, ...rows);
      tooltip.hidden = false;
      const left = (sx(m) / width) * box.width;
      tooltip.style.left = `${Math.min(left + 12, box.width - tooltip.offsetWidth)}px`;
    };
    svg.onpointerleave = () => {
      cross.setAttribute("visibility", "hidden");
      tooltip.hidden = true;
    };
  }

  // End labels: the last word of a long team name ("Bayer Leverkusen" -> "Leverkusen").
  function short(name, narrow) {
    return name.length > (narrow ? 8 : 14) ? name.split(" ").slice(-1)[0] : name;
  }

  window.addEventListener("resize", () => render());

  // --- start -------------------------------------------------------------------------------

  async function startDemo() {
    // web/demo.json: the messages the processor sent for the test fixture (make web-demo).
    setConnection("Demo, recorded messages", "live");
    const demoData = await (await fetch("demo.json")).json();
    const speed = Number(params.get("speed") || "8"); // messages per second
    for (const update of demoData.updates) {
      if (update.type === "commentary") acceptCommentary(update);
      else accept(update.state, update.events);
      await new Promise((r) => setTimeout(r, 1000 / speed));
    }
  }

  async function start() {
    if (demo) return startDemo();
    try {
      const realtime = await catchUp();
      if (realtime && realtime.realtimeHost && realtime.apiKey) connect(realtime);
      else setConnection("Live updates not configured", "down");
    } catch (err) {
      setConnection("Could not reach the match server", "down");
      setTimeout(start, 5000);
    }
  }

  render();
  start();
})();
