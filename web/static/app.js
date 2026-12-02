"use strict";
const $ = (id) => document.getElementById(id);
let me,
  state,
  selected = null,
  playlistSearch = null,
  queueSearch = null,
  stream,
  dragging = null,
  deferredState = null,
  busy = 0,
  activeTab = "queue";
let sampledAt = performance.now();
let queueSignature = "",
  librarySignature = "",
  logSignature = "";
const esc = (s) =>
  String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const duration = (n) =>
  Number.isFinite(Number(n)) && n !== null
    ? `${Math.floor(n / 60)}:${String(Math.floor(n % 60)).padStart(2, "0")}`
    : "—";
function artworkURL(url) {
  try {
    const parsed = new URL(url, location.origin);
    if (url && !parsed.username && !parsed.password && (parsed.protocol === "https:" || (parsed.origin === location.origin && parsed.pathname.startsWith("/api/playlists/")))) return url;
  } catch {}
  return null;
}
function image(url, cls = "cover") {
  if (artworkURL(url)) return `<img class="${cls}" src="${esc(url)}" alt="" loading="lazy" referrerpolicy="no-referrer">`;
  return `<div class="${cls} placeholder">♫</div>`;
}
function toast(message, success = false) {
  const node = document.createElement("div");
  node.className = "toast" + (success ? " success" : "");
  node.textContent = message;
  $("toasts").append(node);
  setTimeout(() => node.remove(), 6500);
}
async function request(path, data) {
  const response = await fetch(
    path,
    data === undefined
      ? {}
      : {
          method: "POST",
          headers: {
            "Content-Type": data instanceof Blob ? data.type || "application/octet-stream" : "application/json",
            "X-CSRF-Token": me?.csrf || "",
          },
          body: data instanceof Blob ? data : JSON.stringify(data),
        },
  );
  const result = await response.json();
  if (!response.ok) {
    if ([401, 403].includes(response.status)) signedOut(result.error);
    throw new Error(result.error || "Request failed.");
  }
  return result;
}
async function action(data) {
  busy++;
  document.body.classList.add("working");
  try {
    const result = await request("/api/action", data);
    accept(result);
    return result;
  } catch (error) {
    toast(error.message);
    try {
      accept(await request("/api/state"));
    } catch {}
    throw error;
  } finally {
    if (--busy === 0) document.body.classList.remove("working");
  }
}
const loginRecord = (() => {
  const record = $("login-record"), notes = $("record-notes");
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const playbackSpeed = 360 / 10;
  const maxFlickSpeed = 1440;
  const colors = ["#f7a6d0", "#ffd48c", "#a5eadc", "#bdb2ff", "#9dd6ff"];
  let paused = reducedMotion.matches, pointer = null, shown = false, polling, pollTimer, emitter;
  let playing = false, rotation = 0, velocity = 0, frame = null;
  let lastFrame, lastMove, dragVelocity, center, previousPoint, swipeAxis;

  function updateSpin() {
    record.setAttribute("aria-pressed", String(paused));
    if (!shown || document.hidden || pointer !== null) {
      cancelAnimationFrame(frame);
      frame = null;
      velocity = 0;
    } else if (frame === null && (velocity || (playing && !paused))) {
      lastFrame = performance.now();
      frame = requestAnimationFrame(coast);
    }
  }
  function coast(now) {
    const seconds = Math.max(0, Math.min((now - lastFrame) / 1000, 0.05));
    lastFrame = now;
    const target = playing && !paused ? playbackSpeed : 0;
    const previous = velocity;
    // Exponential drag keeps the slowdown consistent across refresh rates.
    const dragTime = Math.abs(velocity - target) > 75 ? 1.1 : 0.4;
    velocity = target + (velocity - target) * Math.exp(-seconds / dragTime);
    if (Math.abs(velocity - target) < 2) velocity = target;
    turn((previous + velocity) / 2 * seconds);
    frame = velocity || target ? requestAnimationFrame(coast) : null;
  }
  function turn(degrees) {
    rotation = (rotation + degrees) % 360;
    record.style.transform = `rotate(${rotation}deg)`;
  }
  record.onpointerdown = (event) => {
    if (event.button !== 0 || pointer !== null) return;
    record.setPointerCapture(event.pointerId);
    pointer = event.pointerId;
    const rect = record.getBoundingClientRect();
    center = { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
    previousPoint = { x: event.clientX, y: event.clientY };
    swipeAxis = null;
    lastMove = event.timeStamp;
    dragVelocity = 0;
    updateSpin();
  };
  record.onpointermove = (event) => {
    if (pointer !== event.pointerId) return;
    const dx = event.clientX - previousPoint.x, dy = event.clientY - previousPoint.y;
    const distance = Math.hypot(dx, dy);
    if (!distance || (!swipeAxis && distance < 4)) return;
    const x = previousPoint.x + dx / 2 - center.x;
    const y = previousPoint.y + dy / 2 - center.y;
    const tangent = (x * dy - y * dx) / Math.max(8, Math.hypot(x, y));
    if (!swipeAxis) {
      const dominant = Math.abs(dx) > Math.abs(dy) ? dx : dy;
      const direction = Math.sign(Math.abs(tangent) > distance * 0.15 ? tangent : dominant);
      swipeAxis = { x: direction * dx / distance, y: direction * dy / distance };
    }
    // Straight swipes borrow the initial direction when movement is mostly radial.
    const tangentialWeight = Math.min(1, 2 * Math.abs(tangent) / distance);
    const swipe = dx * swipeAxis.x + dy * swipeAxis.y;
    const delta = (tangent * tangentialWeight + swipe * (1 - tangentialWeight)) * 240 / record.offsetWidth;
    const elapsed = Math.max(event.timeStamp - lastMove, 1);
    const speed = Math.max(-maxFlickSpeed, Math.min(maxFlickSpeed, 1000 * delta / elapsed));
    dragVelocity += (speed - dragVelocity) * (1 - Math.exp(-elapsed / 20));
    turn(delta);
    previousPoint = { x: event.clientX, y: event.clientY };
    lastMove = event.timeStamp;
  };
  record.onpointerup = (event) => {
    if (pointer !== event.pointerId) return;
    pointer = null;
    const sinceMove = event.timeStamp - lastMove;
    if (!reducedMotion.matches && sinceMove < 140) {
      velocity = Math.max(-maxFlickSpeed, Math.min(maxFlickSpeed, 1.25 * dragVelocity * Math.exp(-sinceMove / 110)));
    }
    updateSpin();
  };
  record.onlostpointercapture = (event) => {
    if (pointer !== event.pointerId) return;
    pointer = null;
    updateSpin();
  };
  record.onclick = (event) => {
    if (event.detail !== 0) return;
    paused = !paused;
    if (paused) velocity = 0;
    updateSpin();
  };
  record.onkeydown = (event) => {
    if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    turn(event.key === "ArrowLeft" ? -20 : 20);
  };

  function emitNote() {
    const note = document.createElement("span");
    note.className = "record-note";
    note.textContent = Math.random() < 0.5 ? "♪" : "♫";
    note.style.color = colors[Math.floor(Math.random() * colors.length)];
    const direction = Math.random() * 2 * Math.PI;
    const size = notes.clientWidth;
    const at = (radius) => `translate(-50%, -50%) translate(${Math.cos(direction) * size * radius}px, ${Math.sin(direction) * size * radius}px)`;
    notes.append(note);
    note.animate([
      { transform: at(0.25), opacity: 0 },
      { opacity: 1, offset: 0.2 },
      { transform: at(0.46), opacity: 0 },
    ], 1500).onfinish = () => note.remove();
  }
  function showNotes(playing) {
    if (playing && !reducedMotion.matches) {
      if (!emitter) {
        emitNote();
        emitter = setInterval(emitNote, 340);
      }
    } else {
      clearInterval(emitter);
      emitter = null;
      notes.replaceChildren();
    }
  }
  async function poll(signal) {
    let active = false;
    try {
      const response = await fetch("/login/playback", { credentials: "omit", signal });
      if (response.ok) active = (await response.json()).playing === true;
    } catch {}
    if (signal.aborted) return;
    playing = active;
    showNotes(playing);
    updateSpin();
    pollTimer = setTimeout(() => poll(signal), 4000);
  }
  function update() {
    if (shown && !document.hidden && !reducedMotion.matches) {
      if (!polling) {
        polling = new AbortController();
        poll(polling.signal);
      }
    } else {
      polling?.abort();
      polling = null;
      clearTimeout(pollTimer);
      playing = false;
      velocity = 0;
      showNotes(false);
    }
    updateSpin();
  }
  document.addEventListener("visibilitychange", update);
  reducedMotion.addEventListener("change", () => {
    paused = reducedMotion.matches;
    update();
  });
  updateSpin();
  return (visible) => {
    shown = visible;
    update();
  };
})();

function signedOut(error = "") {
  stream?.close();
  $("app").hidden = true;
  $("login").hidden = false;
  loginRecord(true);
  $("login-error").textContent = error;
}
function tab(name) {
  activeTab = name;
  for (const item of ["queue", "playlists", "log"]) {
    $(`${item}-page`).hidden = item !== name;
    $(`tab-${item}`).setAttribute("aria-selected", item === name);
  }
  localStorage.setItem("kirbo-tab", name);
  if (state) render();
}
document
  .querySelectorAll("[data-tab]")
  .forEach((button) => (button.onclick = () => tab(button.dataset.tab)));
document.querySelector(".brand").onclick = (event) => {
  event.preventDefault();
  tab("queue");
};
function accept(next) {
  const previous = deferredState || state;
  if (previous && next.instance === previous.instance && next.revision < previous.revision) return;
  if (dragging) {
    deferredState = next;
    return;
  }
  state = next;
  sampledAt = performance.now();
  render();
  $("subscribe-playlist").hidden = !state.spotify_playlists;
  if ($("spotify-subscriptions").open) renderSpotifySubscriptions();
}
const pauseIcon = '<svg class="pause-glyph" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14M16 5v14"/></svg>';
const playIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 5 11 7-11 7z"/></svg>';
function playingIcon() {
  if (state.loading) return '<span aria-label="Preparing audio">◌</span>';
  if (state.paused) return `<span class="paused-indicator" aria-label="Paused">${pauseIcon}</span>`;
  return '<span class="sound-bars" aria-label="Playing"><i></i><i></i><i></i><i></i></span>';
}
// Keep existing image and row elements attached when shared state changes.
function syncHTML(parent, html) {
  if (parent.innerHTML === html) return;
  const template = document.createElement("template");
  template.innerHTML = html;
  function patchChildren(target, source) {
    const key = (node) => node.nodeType === 1 && (node.dataset.id || node.dataset.playlist);
    const keyed = new Map([...target.childNodes].filter(key).map(node => [key(node), node]));
    const children = [...source.childNodes];
    children.forEach((next, i) => {
      let old = key(next) ? keyed.get(key(next)) : target.childNodes[i];
      if (!key(next) && key(old || {})) old = null;
      if (!old) {
        target.insertBefore(next, target.childNodes[i] || null);
        return;
      }
      if (old !== target.childNodes[i]) target.insertBefore(old, target.childNodes[i] || null);
      if (old.nodeType !== next.nodeType || old.nodeName !== next.nodeName) {
        old.replaceWith(next);
      } else if (old.nodeType === Node.TEXT_NODE) {
        if (old.textContent !== next.textContent) old.textContent = next.textContent;
      } else if (old.nodeType === Node.ELEMENT_NODE) {
        for (const attr of [...old.attributes]) if (!next.hasAttribute(attr.name)) old.removeAttribute(attr.name);
        for (const attr of [...next.attributes]) if (old.getAttribute(attr.name) !== attr.value) old.setAttribute(attr.name, attr.value);
        patchChildren(old, next);
      }
    });
    while (target.childNodes.length > children.length) target.lastChild.remove();
  }
  patchChildren(parent, template.content);
}
function rowHTML(row, index, playlist = false, current = false) {
  return `<div class="track-row${current ? " current" : ""}" data-id="${esc(row.id)}" ${current ? "" : 'tabindex="0"'}>
  <span class="track-number" ${current ? "" : 'title="Drag to reorder; Alt+Arrow keys also move a song"'}>${current ? playingIcon() : index + 1}</span>
  <div class="track-info">${image(row.thumbnail)}<div class="track-text"><div class="track-title" title="${esc(row.title)}">${esc(row.title)}</div><div class="track-artist">${current ? (state.loading ? "Downloading audio…" : state.paused ? "Paused" : "Playing now") : esc(row.artist || "YouTube")}</div></div></div>
  ${playlist ? '<button class="row-add" data-row-action="add">＋ Queue</button>' : `<span class="track-by">${esc(row.added_by || "Kirbo")}</span>`}
  <span class="duration">${duration(row.duration)}</span>${current ? "<span></span>" : '<button class="row-delete" data-row-action="remove" aria-label="Remove song">×</button>'}</div>`;
}
function render() {
  $("queue-count").textContent = state.queue.length;
  $("total-duration").textContent =
    `${state.queue.length} ${state.queue.length === 1 ? "song" : "songs"} · ${duration(state.queue.reduce((s, r) => s + (Number(r.duration) || 0), 0))}`;
  const qsig = JSON.stringify(state.queue);
  if (activeTab === "queue" && qsig !== queueSignature) {
    renderRows("queue-list", state.queue, false);
    queueSignature = qsig;
  }
  syncHTML($("current-row"), state.current
    ? rowHTML(state.current, 0, false, true)
    : "");
  $("now-playing").hidden = !state.current;
  $("queue-empty").hidden = Boolean(state.queue.length || state.current || queueSearch);
  const current = state.current;
  syncHTML($("player-track"), current
    ? `${image(current.thumbnail)}<div><b>${esc(current.title)}</b><small>${state.loading ? "Preparing audio…" : state.paused ? "Paused" : esc(current.artist || "Playing in Discord")}</small></div>`
    : '<div class="cover placeholder">♫</div><div><b>Nothing playing</b><small>Add a song to start playing in Discord</small></div>');
  syncHTML($("pause-button"), state.paused || !current ? playIcon : pauseIcon);
  $("pause-button").setAttribute("aria-label", state.paused ? "Resume playback" : "Pause playback");
  $("pause-button").dataset.control = state.paused ? "resume" : "pause";
  $("pause-button").disabled = !current || state.loading;
  $("skip-button").disabled = !current;
  updateProgress();
  $("voice-status").textContent = state.channel
    ? `# ${state.channel}`
    : "Not in a voice channel";
  const psig = JSON.stringify([selected, state.playlists]);
  if (activeTab === "playlists" && psig !== librarySignature) {
    renderLibrary();
    librarySignature = psig;
  }
  const lsig = JSON.stringify(state.logs);
  if (activeTab === "log" && lsig !== logSignature) {
    logSignature = lsig;
    $("activity-list").innerHTML = state.logs.length
      ? state.logs
          .map(
            (e) =>
              `<div class="activity-row"><span class="activity-icon">♫</span><div class="activity-copy"><b>${esc(e.actor)}</b> ${esc(e.message)}</div><time datetime="${new Date(e.at * 1000).toISOString()}" title="${esc(new Date(e.at * 1000).toLocaleString())}">${esc(new Date(e.at * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }))}</time></div>`,
          )
          .join("")
      : '<div class="empty"><h3>No evidence. Yet.</h3><p>Queue changes and playback activity show up here.</p></div>';
  }
}
function updateProgress() {
  if (!state) return;
  const total = Math.max(0, Number(state.current?.duration) || 0);
  const advancing = state.current && !state.loading && !state.paused;
  let elapsed = Math.max(0, Number(state.position) || 0) + (advancing ? (performance.now() - sampledAt) / 1000 : 0);
  elapsed = total ? Math.min(total, elapsed) : 0;
  $("elapsed").textContent = duration(Math.floor(elapsed));
  $("track-duration").textContent = duration(total);
  $("progress-fill").style.width = `${total ? elapsed / total * 100 : 0}%`;
  $("song-progress").setAttribute("aria-valuemax", total || 1);
  $("song-progress").setAttribute("aria-valuenow", elapsed);
  $("song-progress").setAttribute("aria-valuetext", `${duration(Math.floor(elapsed))} of ${duration(total)}`);
}
setInterval(updateProgress, 250);
function animateLayout(container, mutate) {
  const old = new Map(
    [...container.children].map((n) => [
      n.dataset.id,
      n.getBoundingClientRect(),
    ]),
  );
  mutate();
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  for (const node of container.children) {
    const prev = old.get(node.dataset.id);
    if (prev) {
      const now = node.getBoundingClientRect(),
        y = prev.top - now.top;
      if (y)
        node.animate(
          [{ transform: `translateY(${y}px)` }, { transform: "translateY(0)" }],
          { duration: 180, easing: "ease-out" },
        );
    }
  }
}
function renderRows(id, rows, playlist) {
  const container = $(id),
    active = document.activeElement?.closest(".track-row")?.dataset.id;
  animateLayout(container, () => {
    syncHTML(container, rows.map((r, i) => rowHTML(r, i, playlist)).join(""));
  });
  if (active)
    [...container.children]
      .find((n) => n.dataset.id === active)
      ?.focus({ preventScroll: true });
  container.onmousedown = (event) => beginDrag(event, container, playlist);
  container.onpointerdown = (event) => {
    if (event.pointerType !== "mouse") beginDrag(event, container, playlist);
  };
  container.ondragstart = (event) => event.preventDefault();
  container.onclick = (event) => {
    const button = event.target.closest("[data-row-action]"),
      node = event.target.closest(".track-row");
    if (!button || !node) return;
    const row = rows.find((r) => r.id === node.dataset.id);
    if (button.dataset.rowAction === "add")
      action({ action: "add", query: row.query })
        .then(() => toast("Song added to the queue.", true))
        .catch(() => {});
    else if (playlist) savePlaylist(rows.filter((r) => r.id !== row.id));
    else {
      state.queue = state.queue.filter((r) => r.id !== row.id);
      render();
      action({ action: "remove", id: row.id }).catch(() => {});
    }
  };
  container.oncontextmenu = (event) => {
    const node = event.target.closest(".track-row");
    if (!node) return;
    event.preventDefault();
    const row = rows.find((r) => r.id === node.dataset.id);
    const items = [
      [
        "Add song to queue",
        () => action({ action: "add", query: row.query }).catch(() => {}),
      ],
      [
        "Play next",
        () =>
          action({ action: "add", query: row.query, next: true }).catch(
            () => {},
          ),
      ],
    ];
    if (playlist)
      items.push(
        ["Edit song", () => editSong(row)],
        [
          "Remove from playlist",
          () => savePlaylist(rows.filter((r) => r.id !== row.id)),
        ],
      );
    context(event, items);
  };
  container.onkeydown = (event) => {
    if (!event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
    const node = event.target.closest(".track-row");
    if (!node) return;
    event.preventDefault();
    const ordered = [...rows],
      i = ordered.findIndex((r) => r.id === node.dataset.id),
      j = i + (event.key === "ArrowUp" ? -1 : 1);
    if (j < 0 || j >= ordered.length) return;
    [ordered[i], ordered[j]] = [ordered[j], ordered[i]];
    if (playlist) savePlaylist(ordered);
    else
      action({
        action: "reorder",
        ids: ordered.map((r) => r.id),
        revision: state.queue_revision,
      }).catch(() => {});
  };
}
function beginDrag(event, container, playlist) {
  if (dragging || event.button !== 0 || event.target.closest("button,input")) return;
  const node = event.target.closest(".track-row");
  if (!node) return;
  event.preventDefault();
  node.focus({ preventScroll: true });
  const moveEvent = event.type === "mousedown" ? "mousemove" : "pointermove",
    endEvent = event.type === "mousedown" ? "mouseup" : "pointerup";
  let startX = event.clientX,
    startY = event.clientY,
    original = [...container.children].map((n) => n.dataset.id),
    ghost,
    offset;
  const revision = playlist
    ? state.playlists.find((p) => p.id === selected)?.revision
    : state.queue_revision;
  function move(e) {
    if (!ghost && Math.hypot(e.clientX - startX, e.clientY - startY) < 7)
      return;
    e.preventDefault();
    if (!ghost) {
      const rect = node.getBoundingClientRect();
      offset = startY - rect.top;
      ghost = node.cloneNode(true);
      ghost.classList.add("drag-ghost");
      ghost.style.width = rect.width + "px";
      ghost.style.left = rect.left + "px";
      document.body.append(ghost);
      node.classList.add("dragging");
      dragging = { id: node.dataset.id };
    }
    ghost.style.top = e.clientY - offset + "px";
    const target = [...container.children].find((n) => {
      const rect = n.getBoundingClientRect();
      return n !== node && e.clientY >= rect.top && e.clientY < rect.bottom;
    });
    if (target)
      animateLayout(container, () => {
        const rect = target.getBoundingClientRect();
        container.insertBefore(
          node,
          e.clientY < rect.top + rect.height / 2 ? target : target.nextSibling,
        );
      });
    [...container.children].forEach((row, i) => { row.querySelector(".track-number").textContent = i + 1; });
    if (e.clientY > innerHeight - 110) window.scrollBy(0, 13);
    else if (e.clientY < 100) window.scrollBy(0, -13);
  }
  async function end() {
    document.removeEventListener(moveEvent, move);
    document.removeEventListener(endEvent, end);
    document.removeEventListener("pointercancel", cancel);
    if (!ghost) return;
    ghost.remove();
    node.classList.remove("dragging");
    const ids = [...container.children].map((n) => n.dataset.id);
    try {
      if (ids.join() !== original.join()) {
        if (playlist) {
          const p = state.playlists.find((p) => p.id === selected);
          if (p) await savePlaylist(ids.map((id) => p.tracks.find((r) => r.id === id)), revision);
        } else {
          await action({ action: "reorder", ids, revision }).catch(() => {});
        }
      }
    } finally {
      dragging = null;
      queueSignature = librarySignature = "";
      if (deferredState) {
        const next = deferredState;
        deferredState = null;
        accept(next);
      } else render();
    }
  }
  function cancel() {
    ghost?.remove();
    node.classList.remove("dragging");
    dragging = null;
    document.removeEventListener(moveEvent, move);
    document.removeEventListener(endEvent, end);
    document.removeEventListener("pointercancel", cancel);
    queueSignature = librarySignature = "";
    if (deferredState) {
      const next = deferredState;
      deferredState = null;
      accept(next);
    } else render();
  }
  document.addEventListener(moveEvent, move, { passive: false });
  document.addEventListener(endEvent, end, { once: true });
  document.addEventListener("pointercancel", cancel, { once: true });
}
function context(event, items) {
  const menu = $("context-menu");
  menu.replaceChildren();
  for (const [label, fn] of items) {
    const b = document.createElement("button");
    b.textContent = label;
    b.onclick = () => {
      menu.hidden = true;
      fn();
    };
    menu.append(b);
  }
  menu.hidden = false;
  menu.style.left = Math.min(event.clientX, innerWidth - 210) + "px";
  menu.style.top =
    Math.min(event.clientY, innerHeight - menu.offsetHeight - 15) + "px";
  menu.querySelector("button")?.focus();
}
document.addEventListener("click", (event) => {
  if (!event.target.closest("#context-menu")) $("context-menu").hidden = true;
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") $("context-menu").hidden = true;
});
function playlistArt(p) {
  const url = /^[a-f0-9]{32}\.png$/.test(p.cover)
    ? `/api/playlists/${encodeURIComponent(p.id)}/cover?v=${encodeURIComponent(p.cover)}`
    : p.cover || p.tracks[0]?.thumbnail;
  return image(url, "playlist-cover");
}
function renderPendingSearch(list, query) {
  const label = $(`${list}-pending-query`);
  if (label.textContent !== query) {
    label.textContent = query;
    label.title = query;
  }
  $(`${list}-pending`).hidden = !query;
}
function renderPlaylistSearch() {
  const query = playlistSearch?.id === selected ? playlistSearch.query : "";
  renderPendingSearch("playlist", query);
  $("playlist-add-button").disabled = Boolean(playlistSearch);
  $("playlist-add-button").textContent = query ? "Searching…" : "＋ Add to playlist";
}
function renderLibrary() {
  $("library-empty").hidden = Boolean(state.playlists.length);
  syncHTML($("playlist-grid"), state.playlists
    .map((p) => {
      return `<button class="playlist-card" data-playlist="${esc(p.id)}"><div class="art">${playlistArt(p)}</div><h3>${esc(p.name)}</h3><p>${p.tracks.length} ${p.tracks.length === 1 ? "song" : "songs"}</p></button>`;
    })
    .join(""));
  $("playlist-grid")
    .querySelectorAll("[data-playlist]")
    .forEach(
      (n) =>
        (n.onclick = () => {
          selected = n.dataset.playlist;
          renderLibrary();
        }),
    );
  const p = state.playlists.find((p) => p.id === selected);
  if (!p) selected = null;
  $("library-view").hidden = Boolean(p);
  $("playlist-detail").hidden = !p;
  renderPlaylistSearch();
  if (p) {
    $("playlist-title").textContent = p.name;
    $("playlist-meta").textContent =
      `${p.tracks.length} ${p.tracks.length === 1 ? "song" : "songs"} · ${duration(p.tracks.reduce((sum, row) => sum + (Number(row.duration) || 0), 0))}`;
    syncHTML($("playlist-art"), `${playlistArt(p)}<span class="choose-photo"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m16 3 5 5-12 12-6 1 1-6zM14 5l5 5"/></svg><span>Choose photo</span></span>`);
    renderRows("playlist-tracks", p.tracks, true);
  }
}
function showPhotoOptions() {
  $("photo-picker-title").textContent = "Choose playlist photo";
  $("photo-options").hidden = false;
  $("song-photos").hidden = true;
}
$("playlist-art").onclick = () => {
  showPhotoOptions();
  $("photo-picker").showModal();
  $("pick-song-photo").focus();
};
$("photo-picker-back").onclick = () => {
  showPhotoOptions();
  $("pick-song-photo").focus();
};
$("upload-playlist-photo").onclick = () => {
  $("photo-picker").close();
  $("playlist-photo").click();
};
$("pick-song-photo").onclick = () => {
  const p = state.playlists.find((p) => p.id === selected);
  if (!p) return;
  $("photo-picker-title").textContent = "Choose song artwork";
  $("photo-options").hidden = true;
  $("song-photos").hidden = false;
  $("song-photos-empty").hidden = Boolean(p.tracks.length);
  $("photo-picker-status").textContent = "";
  const list = $("song-photo-list");
  list.innerHTML = p.tracks.map((row, i) => {
    const url = artworkURL(row.thumbnail);
    const available = url && /^https:\/\//i.test(url);
    return `<button type="button" class="song-photo" data-index="${i}" ${available ? "" : "disabled"}>
      ${image(available ? url : null)}
      <span class="track-text"><span class="track-title">${esc(row.title)}</span>
      <span class="track-artist">${available ? esc(row.artist) : "No artwork"}</span></span>
    </button>`;
  }).join("");
  $("photo-picker-back").focus();
  list.onclick = async (event) => {
    const button = event.target.closest("button");
    if (!button || button.disabled || list.inert) return;
    list.inert = true;
    $("playlist-art").disabled = true;
    $("photo-picker-back").disabled = true;
    $("photo-picker-status").textContent = "Saving photo…";
    try {
      await action({ action: "playlist_cover", id: p.id, revision: p.revision, song_id: p.tracks[Number(button.dataset.index)].id });
      $("photo-picker").close();
      toast("Playlist photo updated.", true);
    } catch (error) {
      $("photo-picker-status").textContent = error.message;
    } finally {
      list.inert = false;
      $("playlist-art").disabled = false;
      $("photo-picker-back").disabled = false;
      if ($("photo-picker").open) button.focus();
      else if (selected === p.id && activeTab === "playlists") $("playlist-art").focus();
    }
  };
};
$("playlist-photo").onchange = async (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  const p = state.playlists.find((p) => p.id === selected);
  if (!file || !p) return;
  if (file.size > 5 * 1024 * 1024) {
    toast("Choose a photo smaller than 5 MB.");
    return;
  }
  $("playlist-art").disabled = true;
  $("playlist-art").setAttribute("aria-busy", "true");
  try {
    accept(await request(`/api/playlists/${encodeURIComponent(p.id)}/cover?revision=${p.revision}`, file));
    toast("Playlist photo updated.", true);
  } catch (error) {
    toast(error.message);
    try { accept(await request("/api/state")); } catch {}
  } finally {
    $("playlist-art").disabled = false;
    $("playlist-art").removeAttribute("aria-busy");
  }
};
async function savePlaylist(rows, revision) {
  const p = state.playlists.find((p) => p.id === selected);
  if (!p) return;
  try {
    await action({
      action: "save_playlist",
      id: p.id,
      name: p.name,
      tracks: rows,
      revision: revision ?? p.revision,
    });
  } catch {}
}
function modal(title, fields, submit, label = "Save") {
  $("editor-title").textContent = title;
  $("editor-submit").textContent = label;
  $("editor-fields").replaceChildren();
  for (const f of fields) {
    const label = document.createElement("label");
    label.className = "field";
    label.append(document.createTextNode(f.label));
    const input = document.createElement("input");
    input.name = f.name;
    input.value = f.value || "";
    input.required = f.required !== false;
    input.maxLength = f.maxLength || 500;
    if (f.type) input.type = f.type;
    label.append(input);
    if (f.hint) {
      const small = document.createElement("small");
      small.textContent = f.hint;
      label.append(small);
    }
    $("editor-fields").append(label);
  }
  $("editor-form").onsubmit = async (event) => {
    event.preventDefault();
    $("editor-submit").disabled = true;
    try {
      await submit(Object.fromEntries(new FormData(event.target)));
      $("editor").close();
    } catch (error) {
      if (!error.message) toast("Could not save.");
    } finally {
      $("editor-submit").disabled = false;
    }
  };
  $("editor").showModal();
  $("editor-fields").querySelector("input")?.focus();
}
function editSong(row) {
  modal(
    "Edit song",
    [
      { name: "title", label: "Title", value: row.title },
      { name: "query", label: "Song name, YouTube link, or Spotify track link", value: row.query },
    ],
    async (values) => {
      const p = state.playlists.find((p) => p.id === selected);
      await action({
        action: "playlist_song",
        id: p.id,
        revision: p.revision,
        song_id: row.id,
        ...values,
      });
    },
  );
}
$("close-editor").onclick = $("cancel-editor").onclick = () =>
  $("editor").close();
function renderSpotifySubscriptions() {
  const list = $("spotify-playlist-list");
  const mirrors = state.spotify_playlists || {};
  $("connect-spotify").hidden = !me.spotify_admin || state.spotify_connected;
  $("disconnect-spotify").hidden = !me.spotify_admin || !state.spotify_connected;
  const playlists = me.spotify_admin ? state.playlists : state.playlists.filter((playlist) => mirrors[playlist.id]);
  syncHTML(list, playlists.map((playlist) => {
    const mirror = mirrors[playlist.id];
    let control = "";
    if (mirror?.ready && /^[a-zA-Z0-9]{22}$/.test(mirror.id)) {
      control = `<a class="button subtle" href="https://open.spotify.com/playlist/${mirror.id}" target="_blank" rel="noopener noreferrer">Open in Spotify ↗</a>`;
    } else if (mirror && !mirror.failed) {
      control = '<span class="muted">Waiting for first sync</span>';
    } else if (!mirror && state.spotify_connected && playlist.tracks.length) {
      control = '<button class="button subtle" type="button" data-publish>Publish</button>';
    }
    const note = mirror?.failed ? "Spotify copy could not be updated" : mirror?.skipped ? `${Number(mirror.skipped)} without a Spotify match` : "";
    return `<div class="spotify-playlist-row" data-id="${esc(playlist.id)}"><div><b>${esc(playlist.name)}</b>${note ? `<div class="muted">${note}</div>` : ""}</div>${control}</div>`;
  }).join("") || '<p class="muted">No playlists have been published yet.</p>');
}
$("subscribe-playlist").onclick = () => {
  $("spotify-subscription-status").textContent = "";
  renderSpotifySubscriptions();
  $("spotify-subscriptions").showModal();
};
$("connect-spotify").onclick = async () => {
  const status = $("spotify-subscription-status");
  try {
    location.assign((await request("/api/spotify/connect", {})).url);
  } catch (error) {
    status.textContent = error.message;
  }
};
$("disconnect-spotify").onclick = async () => {
  const status = $("spotify-subscription-status");
  try {
    accept(await request("/api/spotify/disconnect", {}));
    status.textContent = "Publishing account disconnected. Existing Spotify playlists are still available.";
  } catch (error) {
    status.textContent = error.message;
  }
};
$("spotify-playlist-list").onclick = (event) => {
  const button = event.target.closest("[data-publish]");
  if (!button) return;
  const playlist = state.playlists.find((p) => p.id === button.closest("[data-id]").dataset.id);
  const prompt = `“${playlist.name}” will be public on Spotify. Kirbo will keep its Spotify copy in sync with edits made here.`;
  modal("Publish on Spotify?", [], async () => {
    try {
      await action({ action: "publish_spotify", id: playlist.id, revision: playlist.revision });
    } catch (error) {
      $("editor-fields").textContent = error.message;
      throw error;
    }
    $("spotify-subscription-status").textContent = "Published. Kirbo is matching the songs on Spotify.";
  }, "Publish publicly");
  $("editor-fields").textContent = prompt;
  $("cancel-editor").focus();
};
$("new-playlist").onclick = () =>
  modal(
    "New playlist",
    [{ name: "name", label: "Playlist name", maxLength: 100 }],
    async ({ name }) => {
      await action({ action: "save_playlist", name, tracks: [] });
      toast("Playlist created.", true);
    },
  );
$("import-playlist").onclick = () =>
  modal(
    "Import from Spotify",
    [
      { name: "name", label: "Save as", maxLength: 100 },
      {
        name: "url",
        label: "Spotify playlist link",
        type: "url",
        hint: "Use a public Spotify playlist link.",
      },
    ],
    async ({ name, url }) => {
      await action({ action: "import_spotify", name, url });
      toast("Playlist imported.", true);
    },
    "Import playlist",
  );
$("back-library").onclick = () => {
  selected = null;
  renderLibrary();
};
$("rename-playlist").onclick = () => {
  const p = state.playlists.find((p) => p.id === selected);
  modal(
    "Rename playlist",
    [{ name: "name", label: "Name", value: p.name, maxLength: 100 }],
    async ({ name }) =>
      action({
        action: "save_playlist",
        id: p.id,
        name,
        tracks: p.tracks,
        revision: p.revision,
      }),
  );
};
$("delete-playlist").onclick = () => {
  const p = state.playlists.find((p) => p.id === selected);
  modal(
    "Delete playlist",
    [
      {
        name: "confirm",
        label: `Type ${p.name} to delete this shared playlist`,
        maxLength: 100,
      },
    ],
    async ({ confirm }) => {
      if (confirm !== p.name) {
        toast("Playlist name does not match.");
        throw Error("mismatch");
      }
      await action({
        action: "delete_playlist",
        id: p.id,
        revision: p.revision,
      });
    },
  );
};
$("play-playlist").onclick = () =>
  action({ action: "queue_playlist", id: selected })
    .then(() => toast("Playlist added to the queue.", true))
    .catch(() => {});
$("shuffle-playlist").onclick = () =>
  action({ action: "queue_playlist", id: selected, shuffle: true })
    .then(() => toast("Playlist shuffled and added to the queue.", true))
    .catch(() => {});
$("playlist-add").onsubmit = async (event) => {
  event.preventDefault();
  const input = $("playlist-query"),
    p = state.playlists.find((p) => p.id === selected),
    query = input.value.trim();
  if (!query || !p || playlistSearch) return;
  playlistSearch = { id: p.id, query };
  input.value = "";
  renderPlaylistSearch();
  try {
    await action({ action: "playlist_song", id: p.id, revision: p.revision, query });
  } catch {
    if (selected === p.id && !input.value) input.value = query;
  } finally {
    playlistSearch = null;
    renderPlaylistSearch();
  }
};
$("direct-playlist").onsubmit = (event) => {
  event.preventDefault();
  action({ action: "queue_playlist", url: $("spotify-direct").value })
    .then(() => {
      toast("Added to the queue.", true);
      $("spotify-direct").value = "";
    })
    .catch(() => {});
};
$("search-form").onsubmit = async (event) => {
  event.preventDefault();
  const input = $("song-query"),
    button = event.target.querySelector("button"),
    query = input.value.trim(),
    next = $("next-up").checked;
  if (!query || queueSearch) return;
  queueSearch = query;
  input.value = "";
  const status = $("queue-search-status");
  const list = $("queue-list");
  if (next) list.before(status);
  else list.after(status);
  renderPendingSearch("queue", query);
  $("queue-empty").hidden = true;
  button.disabled = true;
  button.textContent = "Searching…";
  try {
    await action({ action: "add", query, next });
  } catch {
    if (!input.value) input.value = query;
  } finally {
    queueSearch = null;
    renderPendingSearch("queue", "");
    $("queue-empty").hidden = Boolean(state.queue.length || state.current);
    button.disabled = false;
    button.textContent = "＋ Add song";
  }
};
document
  .querySelectorAll("[data-control]")
  .forEach(
    (b) =>
      (b.onclick = () => action({ action: b.dataset.control }).catch(() => {})),
  );
$("logout").onclick = async () => {
  try {
    await request("/api/logout", {});
  } finally {
    signedOut();
  }
};
async function boot() {
  try {
    me = await request("/api/me");
    $("username").textContent = me.username;
    $("avatar").src = me.avatar;
    $("creator-avatar").onerror = () => {
      $("creator-avatar").onerror = null;
      $("creator-avatar").src = "/static/icon.svg";
    };
    $("creator-avatar").src = me.creator_avatar || "/static/icon.svg";
    $("login").hidden = true;
    loginRecord(false);
    $("app").hidden = false;
    tab(
      ["queue", "playlists", "log"].includes(localStorage.getItem("kirbo-tab"))
        ? localStorage.getItem("kirbo-tab")
        : "queue",
    );
    accept(await request("/api/state"));
    const url = new URL(location.href);
    const spotifyResult = url.searchParams.get("spotify");
    if (spotifyResult) {
      const messages = {
        connected: "Spotify publishing account connected.",
        cancelled: "Spotify connection was cancelled.",
        account: "Reconnect with the Spotify account already used to publish playlists.",
        failed: "Spotify connection failed. Check the app settings and try again.",
      };
      if (state.spotify_playlists && Object.hasOwn(messages, spotifyResult)) {
        tab("playlists");
        selected = null;
        renderLibrary();
        $("subscribe-playlist").click();
        $("spotify-subscription-status").textContent = messages[spotifyResult];
      }
      url.searchParams.delete("spotify");
      history.replaceState(null, "", url);
    }
    stream = new EventSource("/api/events");
    stream.onopen = () => {
      $("connection").textContent = "Synced with Discord";
    };
    stream.onmessage = (e) => {
      $("connection").textContent = "Synced with Discord";
      accept(JSON.parse(e.data));
    };
    stream.addEventListener("signed-out", () => signedOut("Your Discord session or server membership needs to be verified. Sign in again."));
    stream.addEventListener("verification", () => { $("connection").textContent = "Waiting for Discord verification…"; });
    stream.onerror = () => {
      $("connection").textContent = "Reconnecting…";
      request("/api/me").catch(() => {});
    };
  } catch (error) {
    signedOut(
      error.message === "Sign in with Discord to continue."
        ? ""
        : error.message,
    );
  }
}
boot();
