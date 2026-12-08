/* Junction Zero incident review (phase 01).

   The list and the detail come from the owner-scoped JSON API. Nothing here decides anything: the
   server validates every decision (state, revision, reason, clearance evidence) and the page shows
   its sentence when it refuses. Detector results and operator decisions are worded apart. */
(() => {
  "use strict";
  const root = document.getElementById("aci");
  if (!root) return;
  const $ = id => document.getElementById(id);
  const list = $("aci-list");
  const listStatus = $("aci-list-status");
  const empty = $("aci-empty");
  const count = $("aci-count");
  const filter = $("aci-state-filter");
  const body = $("aci-detail-body");
  const detailEmpty = $("aci-detail-empty");
  const heading = $("aci-detail-heading");
  const video = $("aci-video");
  const errorBox = $("aci-error");
  const done = $("aci-done");
  const sourcePts = $("aci-source-pts");
  const reason = $("aci-reason");
  const STATE_CHIP = {
    needs_review: "a-chip--attention",
    confirmed: "a-chip--critical",
    dismissed: "a-chip--failed",
    closed: "a-chip--clear"
  };
  let incidents = [];
  let current = null;
  let replay = null;
  let pendingSeek = null;
  let frameShown = null;

  try {
    replay = window.createReplaySurface({ root: root.querySelector(".replay-surface"), video });
  } catch (error) {
    replay = null;
  }

  const csrf = () => document.querySelector("meta[name='csrf-token']")?.content || "";
  async function api(url, options = {}) {
    const response = await fetch(url, {
      credentials: "same-origin",
      ...options,
      headers: { Accept: "application/json", ...(options.body ? { "Content-Type": "application/json", "X-CSRFToken": csrf() } : {}) }
    });
    let data = {};
    try { data = await response.json(); } catch (error) { data = {}; }
    if (!response.ok) {
      const message = data.error || `The server answered ${response.status}. Try again.`;
      throw Object.assign(new Error(message), { status: response.status });
    }
    return data;
  }

  const seconds = value => (value === null || value === undefined || !Number.isFinite(Number(value)))
    ? null : Number(value);
  function clock(value) {
    const s = seconds(value);
    if (s === null) return "—";
    const minutes = Math.floor(s / 60);
    const rest = s - minutes * 60;
    return `${s.toFixed(1)}\u00a0s (${minutes}:${rest.toFixed(1).padStart(4, "0")})`;
  }
  const shortSha = value => (typeof value === "string" && value ? value.slice(0, 12) : "—");
  const evidenceWord = status => status === "insufficient" ? "Insufficient evidence" : "Sufficient evidence";

  function chip(text, modifier, testid) {
    const span = document.createElement("span");
    span.className = `a-chip ${modifier || ""}`.trim();
    span.textContent = text;
    if (testid) span.dataset.testid = testid;
    return span;
  }

  function fillDl(dl, rows) {
    dl.replaceChildren();
    for (const [term, value, opts = {}] of rows) {
      const wrap = document.createElement("div");
      const dt = document.createElement("dt");
      dt.textContent = term;
      const dd = document.createElement("dd");
      dd.textContent = value;
      if (opts.testid) dd.dataset.testid = opts.testid;
      if (opts.muted) dd.classList.add("aci-muted");
      wrap.append(dt, dd);
      dl.append(wrap);
    }
  }

  /* ---- list ---- */
  function renderList() {
    list.replaceChildren();
    count.textContent = incidents.length ? `(${incidents.length})` : "";
    empty.hidden = incidents.length > 0;
    listStatus.textContent = incidents.length
      ? `${incidents.length} incident${incidents.length === 1 ? "" : "s"}.`
      : (filter.value ? "No incidents in this state." : "");
    if (!incidents.length && filter.value) empty.hidden = true;
    for (const item of incidents) {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "aci-item";
      button.dataset.incidentId = item.id;
      button.dataset.testid = `incident-item-${item.id}`;
      button.setAttribute("aria-pressed", String(current?.id === item.id));
      const top = document.createElement("span");
      top.className = "aci-item-top";
      top.append(chip(item.state_label, STATE_CHIP[item.state]));
      if (item.evidence_status === "insufficient") top.append(chip("Insufficient", "a-chip--attention"));
      const title = document.createElement("strong");
      title.className = "aci-item-title";
      title.textContent = `${item.zone.name} · ${item.label}`;
      const meta = document.createElement("span");
      meta.className = "aci-item-meta";
      meta.textContent = `Stopped from ${clock(item.stopped_since_pts)} · rule met ${seconds(item.candidate_pts)?.toFixed(1)} s`;
      const file = document.createElement("span");
      file.className = "aci-item-file";
      file.textContent = `${item.source_name} · ${item.recording_filename}`;
      button.append(top, title, meta, file);
      button.addEventListener("click", () => select(item.id, { focusHeading: false }));
      li.append(button);
      list.append(li);
    }
  }

  list.addEventListener("keydown", event => {
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    const buttons = [...list.querySelectorAll(".aci-item")];
    const index = buttons.indexOf(document.activeElement);
    if (index < 0) return;
    event.preventDefault();
    let next = index;
    if (event.key === "ArrowDown") next = Math.min(buttons.length - 1, index + 1);
    if (event.key === "ArrowUp") next = Math.max(0, index - 1);
    if (event.key === "Home") next = 0;
    if (event.key === "End") next = buttons.length - 1;
    buttons[next].focus();
  });

  async function loadList(preferredId) {
    root.dataset.state = "loading";
    listStatus.textContent = "Loading incidents…";
    try {
      const query = filter.value ? `?state=${encodeURIComponent(filter.value)}` : "";
      const data = await api(`/api/access-incidents${query}`);
      incidents = data.incidents || [];
      renderList();
      root.dataset.state = incidents.length ? "populated" : "empty";
      const wanted = preferredId && incidents.some(item => item.id === preferredId) ? preferredId : null;
      if (wanted) await select(wanted, { focusHeading: false });
      else if (preferredId) await select(preferredId, { focusHeading: false, quiet: true });
    } catch (error) {
      root.dataset.state = "error";
      listStatus.textContent = `The incidents could not be loaded. ${error.message}`;
    }
  }

  /* ---- detail ---- */
  function overlayObjects(time) {
    if (!current) return [];
    const objects = [{
      id: "zone",
      kind: "bay",
      label: `Protected zone: ${current.evidence.zone.name}`,
      corners: current.evidence.zone.corners
    }];
    const frames = current.evidence.evidence_frames || [];
    if (frames.length) {
      let nearest = frames[0];
      for (const frame of frames) if (Math.abs(frame.pts - time) < Math.abs(nearest.pts - time)) nearest = frame;
      const b = nearest.box;
      objects.push({
        id: "box",
        kind: "bay",
        label: `Detector box at ${Number(nearest.pts).toFixed(1)} s (${current.label}, score ${Number(b.score).toFixed(2)})`,
        corners: [[b.x, b.y], [b.x + b.width, b.y], [b.x + b.width, b.y + b.height], [b.x, b.y + b.height]]
      });
      frameShown = nearest.frame_index;
    }
    return objects;
  }

  function redrawOverlay() {
    if (!replay || !current) return;
    const frames = current.evidence.evidence_frames || [];
    let nearest = null;
    for (const frame of frames) if (!nearest || Math.abs(frame.pts - video.currentTime) < Math.abs(nearest.pts - video.currentTime)) nearest = frame;
    if (nearest && nearest.frame_index === frameShown) return;
    replay.show(overlayObjects(video.currentTime), [
      { time: current.stopped_since_pts }, { time: current.candidate_pts }
    ]);
  }
  video.addEventListener("timeupdate", redrawOverlay);
  video.addEventListener("seeked", redrawOverlay);
  video.addEventListener("loadedmetadata", () => {
    if (pendingSeek !== null) {
      video.currentTime = Math.min(pendingSeek, Number.isFinite(video.duration) ? video.duration : pendingSeek);
      pendingSeek = null;
    }
  });

  function seek(value) {
    const s = seconds(value);
    if (s === null) return;
    if (video.readyState >= 1) video.currentTime = s;
    else pendingSeek = s;
  }

  function renderDetail(incident) {
    current = incident;
    frameShown = null;
    body.hidden = false;
    detailEmpty.hidden = true;
    heading.textContent = `${incident.zone.name} · ${incident.label}`;
    $("aci-origin").textContent = incident.origin_text;
    $("aci-recording").textContent =
      `${incident.recording.source_name} · ${incident.recording.filename} · run ${incident.execution_id.slice(0, 8)} · track ${incident.track_id}`;
    const chips = $("aci-chips");
    chips.replaceChildren(
      chip(incident.state_label, STATE_CHIP[incident.state], "incident-state"),
      chip(evidenceWord(incident.evidence_status), incident.evidence_status === "insufficient" ? "a-chip--attention" : "", "incident-evidence-status")
    );

    const available = incident.media_status === "available";
    $("aci-media-missing").hidden = available;
    $("aci-replay").hidden = !available;
    $("aci-use-time").disabled = !available;
    if (available) {
      const stage = root.querySelector(".replay-stage");
      const { width, height } = incident.recording;
      /* The overlay maps fractions of the stage, so the stage takes the recording's own shape. */
      if (stage && width > 0 && height > 0) stage.style.aspectRatio = `${width} / ${height}`;
      const url = incident.recording.content_url;
      if (video.dataset.src !== url) {
        video.dataset.src = url;
        pendingSeek = incident.stopped_since_pts;
        video.src = url;
        video.load();
      } else {
        seek(incident.stopped_since_pts);
      }
      if (replay) replay.show(overlayObjects(incident.stopped_since_pts), [{ time: incident.stopped_since_pts }, { time: incident.candidate_pts }]);
    } else {
      video.removeAttribute("src");
      delete video.dataset.src;
      video.load();
    }
    $("aci-jump-clear").disabled = seconds(incident.observed_clear_from_pts) === null || !available;

    const ev = incident.evidence;
    const clearance = ev.clearance || {};
    fillDl($("aci-times"), [
      ["First seen in zone", clock(incident.first_seen_pts)],
      ["Stopped since", clock(incident.stopped_since_pts)],
      ["Rule met", clock(incident.candidate_pts)],
      ["Last observed in zone", clock(incident.last_observed_pts)],
      ["Stop duration", `${Number(ev.stop_duration_seconds).toFixed(1)}\u00a0s`],
      ["Observed clear from", seconds(clearance.observed_clear_from_pts) === null ? "Not observed" : clock(clearance.observed_clear_from_pts),
        { testid: "incident-observed-clear", muted: seconds(clearance.observed_clear_from_pts) === null }],
      ["Zone observed until", seconds(clearance.zone_observed_until_pts) === null ? "Unknown" : clock(clearance.zone_observed_until_pts)]
    ]);
    const obs = ev.observation || {};
    const motion = ev.motion || {};
    fillDl($("aci-coverage"), [
      ["Frames in episode", String(obs.frames_in_episode)],
      ["Frames with the vehicle visible", String(obs.visible_frames)],
      ["Largest gap between frames", `${Number(obs.max_gap_seconds).toFixed(2)}\u00a0s`],
      ["Movement while stopped", `${Number(motion.max_displacement).toFixed(3)} (limit ${Number(motion.threshold).toFixed(3)} over ${Number(motion.window_seconds).toFixed(1)}\u00a0s, in vehicle heights)`],
      ["Clearance needed", `${Number(clearance.clear_seconds_required).toFixed(1)}\u00a0s of an observed empty zone`],
      ["Clearance note", clearance.reason || "—"],
      ["Frame policy", ev.refs.frame_policy]
    ]);
    const reasons = ev.insufficient_reasons || [];
    $("aci-insufficient").hidden = incident.evidence_status !== "insufficient";
    $("aci-reasons").replaceChildren(...reasons.map(text => Object.assign(document.createElement("li"), { textContent: text })));

    const refs = ev.refs;
    fillDl($("aci-refs"), [
      ["Origin", `${refs.origin} (detector result)`],
      ["Execution", refs.execution_id],
      ["Recording", `${refs.recording_id} · sha ${shortSha(refs.recording_sha256)}`],
      ["Recipe version", `${refs.recipe_version_id || "not stored"} · sha ${shortSha(refs.recipe_sha256)}`],
      ["Geometry version", `${refs.geometry_version_id || "not stored"} · sha ${shortSha(refs.geometry_sha256)}`],
      ["Model version", `${refs.model_version_id} · sha ${shortSha(refs.model_artifact_sha256)}`],
      ["Zone", `${ev.zone.id}`],
      ["Evidence digest", shortSha(incident.evidence_sha256)]
    ]);

    renderReview(incident);
    renderHistory(incident.actions || []);
    for (const button of list.querySelectorAll(".aci-item")) {
      button.setAttribute("aria-pressed", String(button.dataset.incidentId === incident.id));
    }
  }

  function renderReview(incident) {
    const allowed = new Set(incident.allowed_actions || []);
    const help = $("aci-review-help");
    errorBox.hidden = true;
    $("aci-confirm").hidden = !allowed.has("confirm");
    $("aci-clear").hidden = !allowed.has("confirm_clearance");
    $("aci-dismiss-field").hidden = !allowed.has("dismiss");
    $("aci-time-field").hidden = !(allowed.has("confirm") || allowed.has("confirm_clearance"));
    $("aci-review-fields").hidden = allowed.size === 0;
    if (allowed.has("confirm")) {
      help.textContent = "Watch the footage from the stop. Confirm if a vehicle blocks the protected zone; dismiss it with a reason if not.";
    } else if (allowed.has("confirm_clearance")) {
      help.textContent = incident.clearance_refusal
        ? incident.clearance_refusal
        : `The recording shows the zone clear from ${clock(incident.observed_clear_from_pts)}. Watch it, then give the time you saw it clear.`;
      $("aci-clear").disabled = Boolean(incident.clearance_refusal);
    } else if (incident.state === "dismissed") {
      help.textContent = "This incident was dismissed. No further decision is needed.";
    } else {
      help.textContent = "This incident is closed. No further decision is needed.";
    }
    if (!allowed.has("confirm_clearance")) $("aci-clear").disabled = false;
    sourcePts.value = "";
    reason.value = "";
  }

  function renderHistory(actions) {
    const history = $("aci-history");
    history.replaceChildren();
    for (const entry of actions) {
      const li = document.createElement("li");
      li.className = `aci-history-item aci-history-item--${entry.by}`;
      const who = document.createElement("strong");
      who.textContent = entry.by === "detector" ? "Detector run" : `Operator ${entry.actor || ""}`.trim();
      const what = document.createElement("span");
      const verb = entry.by === "detector" ? "recorded a candidate (needs review)" : entry.action_label.toLowerCase();
      what.textContent = ` ${verb}`;
      const when = document.createElement("span");
      when.className = "aci-history-meta";
      const at = new Date(entry.acted_at);
      const parts = [`at ${Number.isNaN(at.getTime()) ? entry.acted_at : at.toLocaleString()}`];
      if (seconds(entry.source_pts) !== null) parts.push(`${entry.by === "detector" ? "rule met at" : "reviewed"} ${Number(entry.source_pts).toFixed(1)} s of the recording`);
      when.textContent = parts.join(" · ");
      li.append(who, what, document.createElement("br"), when);
      if (entry.reason) {
        const why = document.createElement("q");
        why.className = "aci-history-reason";
        why.textContent = entry.reason;
        li.append(document.createElement("br"), why);
      }
      history.append(li);
    }
  }

  async function select(id, { focusHeading = true, quiet = false } = {}) {
    done.textContent = "";
    try {
      const data = await api(`/api/access-incidents/${encodeURIComponent(id)}`);
      renderDetail(data.incident);
      const url = new URL(window.location.href);
      url.searchParams.set("incident", id);
      window.history.replaceState(null, "", url);
      if (focusHeading) heading.focus();
    } catch (error) {
      if (quiet) return;
      body.hidden = true;
      detailEmpty.hidden = false;
      detailEmpty.textContent = `This incident could not be opened. ${error.message}`;
    }
  }

  $("aci-use-time").addEventListener("click", () => {
    if (Number.isFinite(video.currentTime)) sourcePts.value = video.currentTime.toFixed(1);
    sourcePts.focus();
  });
  root.querySelectorAll("[data-jump]").forEach(button => {
    button.addEventListener("click", () => { if (current) seek(current[button.dataset.jump]); });
  });

  async function decide(action) {
    if (!current) return;
    errorBox.hidden = true;
    done.textContent = "";
    const payload = { action, expected_revision: current.revision };
    const typed = sourcePts.value.trim();
    if (typed !== "") payload.source_pts = Number(typed);
    if (action === "dismiss") {
      if (!reason.value.trim()) {
        errorBox.textContent = "Say why you are dismissing this incident.";
        errorBox.hidden = false;
        reason.focus();
        return;
      }
      payload.reason = reason.value.trim();
      delete payload.source_pts;
    }
    const buttons = root.querySelectorAll("[data-action]");
    buttons.forEach(button => { button.setAttribute("aria-busy", "true"); });
    try {
      const data = await api(`/api/access-incidents/${encodeURIComponent(current.id)}/actions`, {
        method: "POST",
        body: JSON.stringify(payload)
      });
      const updated = data.incident;
      const index = incidents.findIndex(item => item.id === updated.id);
      if (index >= 0) incidents[index] = { ...incidents[index], ...updated };
      renderList();
      renderDetail(updated);
      done.textContent = `Your decision was saved: ${updated.state_label.toLowerCase()}.`;
    } catch (error) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
      if (error.status === 409) {
        /* Someone else may have decided, or the evidence refused it: show the stored state again. */
        try {
          const data = await api(`/api/access-incidents/${encodeURIComponent(current.id)}`);
          const keep = error.message;
          renderDetail(data.incident);
          errorBox.textContent = keep;
          errorBox.hidden = false;
        } catch (ignored) { /* keep the message */ }
      }
    } finally {
      buttons.forEach(button => button.removeAttribute("aria-busy"));
    }
  }
  root.querySelectorAll("[data-action]").forEach(button => {
    button.addEventListener("click", () => decide(button.dataset.action));
  });

  filter.addEventListener("change", () => loadList(current?.id));
  loadList(new URL(window.location.href).searchParams.get("incident"));
})();
