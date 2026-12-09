/* Junction Zero incident review (phases 01, 02 and 04-07).

   The list and the detail come from the owner-scoped JSON API. Nothing here decides anything: the
   server validates every action (state, revision, reason, clearance evidence) and the page shows
   its sentence when it refuses. The response panel shows only the actions in `allowed_actions`.
   Detector results and operator decisions are worded apart. */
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
  const assigneeInput = $("aci-assignee");
  const repeatButton = $("aci-repeat");
  const repeatResult = $("aci-repeat-result");
  const rulePanel = $("aci-rules");
  const ruleForm = $("aci-rule-form");

  const STATE_WORDS = {
    needs_review: "Needs review",
    confirmed: "Confirmed",
    monitoring: "Monitoring",
    clearance_pending: "Clearance pending",
    dismissed: "Dismissed",
    closed: "Closed"
  };
  const OPEN_STATES = new Set(["needs_review", "confirmed", "monitoring", "clearance_pending"]);
  const STATE_CHIP = {
    needs_review: "a-chip--attention",
    confirmed: "a-chip--critical",
    monitoring: "a-chip--critical",
    clearance_pending: "a-chip--running aci-chip-steady",
    dismissed: "a-chip--failed",
    closed: "a-chip--clear"
  };
  const KIND_WORDS = { rule_result: "Detector result", decision: "Decision", note: "Note", system: "System" };
  /* Incidents recorded by the phase 05 and 06 rules: an estimate or a lane state, worded as such. */
  const RULE_KINDS = {
    lane_obstruction: {
      noun: "Lane obstruction",
      origin: "Found by the queue rule from mapped camera positions. The rule sees a stopped vehicle with the lane clear ahead, not its cause.",
      overlay: "Outlines: the detector's boxes of the stopped vehicle at the nearest evidence frame in this camera.",
      first: "Stopped from", raised: "Obstruction from", clear: "Observed moving", clearPts: "Recording time when you saw the obstruction move (seconds)"
    },
    queue_spillback_risk: {
      noun: "Queue spillback forecast",
      origin: "Estimate from the queue forecast. A forecast never changes a measured state; check the footage.",
      overlay: "Outlines: the detector's boxes of the queue head at the nearest evidence frame in this camera.",
      first: "Input from", raised: "Warning raised", clear: "Forecast clear", clearPts: "Recording time when you saw the forecast clear (seconds)"
    },
    emergency_access_conflict: {
      noun: "Emergency access conflict",
      origin: "Estimate: an emergency vehicle (detected) is predicted to reach a blocked or at-risk zone. Check the footage.",
      overlay: "Outlines: the detector's boxes of the emergency vehicle at the nearest evidence frame in this camera.",
      first: "Warning raised", raised: "Warning raised", clear: "Observed clear", clearPts: "Recording time when you saw the path clear (seconds)"
    }
  };
  const VERIFY_WORDS = { achieved: "Achieved", not_achieved: "Not achieved", unknown: "Unknown", pending: "Waiting" };
  const DONE_WORDS = {
    confirm: "Incident confirmed. Record what you do in response.",
    dismiss: "Incident dismissed.",
    keep_in_review: "Kept in review. Your reason is in the history.",
    record_response: "Response recorded. The incident is now monitored.",
    mark_clearance_pending: "Marked as clearance pending. Check the footage, then confirm clearance.",
    resume_monitoring: "Monitoring resumed.",
    confirm_clearance: "Clearance confirmed. The incident is closed.",
    acknowledge: "You acknowledged this incident.",
    note: "Note added."
  };
  /* Each action with a text field: the field and the sentence shown when it is empty. */
  const TEXT_FIELDS = {
    dismiss: ["aci-reason", "Say why you are dismissing this incident."],
    keep_in_review: ["aci-reason", "Say why you are keeping this incident in review."],
    record_response: ["aci-response-note", "Say what you did in response."],
    resume_monitoring: ["aci-resume-reason", "Say why the zone is not clear yet."],
    note: ["aci-note", "Write the note first."]
  };

  let incidents = [];
  let current = null;
  let replay = null;
  let pendingSeek = null;
  let frameShown = null;
  let busy = false;
  const startParams = new URL(window.location.href).searchParams;
  const startId = startParams.get("incident");
  let startTime = startParams.has("t") ? Number(startParams.get("t")) : null;
  if (!Number.isFinite(startTime) || startTime < 0) startTime = null;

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

  const seconds = value => (value === null || value === undefined || value === "" || !Number.isFinite(Number(value)))
    ? null : Number(value);
  function clock(value) {
    const s = seconds(value);
    if (s === null) return "—";
    const minutes = Math.floor(s / 60);
    const rest = s - minutes * 60;
    return `${s.toFixed(1)} s (${minutes}:${rest.toFixed(1).padStart(4, "0")})`;
  }
  const shortSecs = value => (seconds(value) === null ? "—" : `${seconds(value).toFixed(1)} s`);
  const shortSha = value => (typeof value === "string" && value ? value.slice(0, 12) : "—");
  const evidenceWord = status => status === "insufficient" ? "Insufficient evidence" : "Sufficient evidence";
  const stateWord = incident => incident.state_label || STATE_WORDS[incident.state] || incident.state;
  const clearanceOf = incident => incident?.clearance || incident?.evidence?.clearance || {};
  const runWords = run => (run && run.number && run.of) ? `Run ${run.number} of ${run.of} · ${run.short || String(run.execution_id || "").slice(0, 8)}` : "";
  function localTime(iso, short = false) {
    const at = new Date(iso);
    if (!iso || Number.isNaN(at.getTime())) return iso || "—";
    return short ? at.toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" }) : at.toLocaleString();
  }
  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  function chip(text, modifier, testid) {
    const span = el("span", `a-chip ${modifier || ""}`.trim(), text);
    if (testid) span.dataset.testid = testid;
    return span;
  }

  function fillDl(dl, rows) {
    dl.replaceChildren();
    for (const [term, value, opts = {}] of rows) {
      const wrap = document.createElement("div");
      const dd = el("dd", "", value);
      if (opts.testid) dd.dataset.testid = opts.testid;
      if (opts.muted) dd.classList.add("aci-muted");
      wrap.append(el("dt", "", term), dd);
      dl.append(wrap);
    }
  }

  /* ---- playback time in the URL ---- */
  let urlTimer = null;
  let lastUrlWrite = 0;
  function writeUrl({ id, time } = {}) {
    const url = new URL(window.location.href);
    if (id !== undefined) {
      if (url.searchParams.get("incident") !== id) url.searchParams.delete("t");
      url.searchParams.set("incident", id);
    }
    if (time !== undefined) {
      if (time === null) url.searchParams.delete("t");
      else url.searchParams.set("t", time.toFixed(1));
    }
    window.history.replaceState(null, "", url);
  }
  /* Throttled to at most two writes a second, with a trailing write so the last position is kept. */
  function syncTimeToUrl() {
    if (!current || current.media_status !== "available" || video.readyState < 1) return;
    const wait = 500 - (performance.now() - lastUrlWrite);
    window.clearTimeout(urlTimer);
    if (wait > 0) { urlTimer = window.setTimeout(syncTimeToUrl, wait); return; }
    lastUrlWrite = performance.now();
    if (Number.isFinite(video.currentTime)) writeUrl({ id: current.id, time: video.currentTime });
  }
  video.addEventListener("seeked", syncTimeToUrl);
  video.addEventListener("pause", syncTimeToUrl);

  /* ---- list ---- */
  function renderList() {
    list.replaceChildren();
    count.textContent = incidents.length ? `(${incidents.length})` : "";
    empty.hidden = incidents.length > 0 || Boolean(filter.value);
    listStatus.textContent = incidents.length
      ? `${incidents.length} incident${incidents.length === 1 ? "" : "s"}.`
      : (filter.value === "open" ? "No open incidents." : filter.value ? "No incidents in this state." : "");
    for (const item of incidents) {
      const li = document.createElement("li");
      const button = el("button", "aci-item");
      button.type = "button";
      button.dataset.incidentId = item.id;
      button.dataset.testid = `incident-item-${item.id}`;
      button.setAttribute("aria-pressed", String(current?.id === item.id));
      const top = el("span", "aci-item-top");
      top.append(chip(stateWord(item), STATE_CHIP[item.state]));
      if (item.evidence_status === "insufficient") top.append(chip("Insufficient", "a-chip--attention"));
      if (item.acknowledged) {
        const ack = el("span", "aci-item-ack");
        const tick = el("span", "", "✓");
        tick.setAttribute("aria-hidden", "true");
        ack.append(tick, document.createTextNode(" Acknowledged"));
        ack.dataset.testid = "incident-item-acknowledged";
        top.append(ack);
      }
      const title = el("strong", "aci-item-title", `${item.zone.name} · ${item.label}`);
      const rule = RULE_KINDS[item.kind];
      const meta = el("span", "aci-item-meta", item.kind === "possible_conflict"
        ? `First estimate ${clock(item.stopped_since_pts)} · warning ${shortSecs(item.candidate_pts)}`
        : rule ? `${rule.noun} · ${rule.raised.toLowerCase()} ${shortSecs(item.candidate_pts)}`
          : `Stopped from ${clock(item.stopped_since_pts)} · rule met ${shortSecs(item.candidate_pts)}`);
      button.append(top, title, meta);
      const ops = [];
      if (item.assignee) ops.push(`Assigned to ${item.assignee}`);
      if (Number(item.observation_count) > 1) ops.push(`${item.observation_count} ${item.kind === "possible_conflict" ? "warnings" : "stops"}`);
      if (item.last_action_at) ops.push(`Last action ${localTime(item.last_action_at, true)}`);
      if (ops.length) button.append(el("span", "aci-item-meta", ops.join(" · ")));
      const fileParts = [item.source_name, item.recording_filename];
      const run = runWords(item.run);
      if (run) fileParts.push(run);
      button.append(el("span", "aci-item-file", fileParts.join(" · ")));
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

  function updateListItem(incident) {
    const index = incidents.findIndex(item => item.id === incident.id);
    if (index < 0) return;
    incidents[index] = { ...incidents[index], ...incident };
    renderList();
  }

  /* ---- overlay ---- */
  function evidenceFrames() {
    if (!current) return [];
    const observations = current.observations || [];
    const frames = observations.flatMap(obs => obs?.evidence?.evidence_frames || []);
    return frames.length ? frames : (current.evidence.evidence_frames || []);
  }
  function nearestFrame(time) {
    let nearest = null;
    for (const frame of evidenceFrames()) if (!nearest || Math.abs(frame.pts - time) < Math.abs(nearest.pts - time)) nearest = frame;
    return nearest;
  }
  function overlayObjects(time) {
    if (!current) return [];
    const objects = [];
    const corners = current.evidence.zone?.corners || [];
    if (corners.length >= 3) objects.push({ id: "zone", kind: "bay", label: `Protected zone: ${current.evidence.zone.name}`, corners });
    const nearest = nearestFrame(time);
    if (nearest && (isConflict(current) || isRule(current))) {
      /* Both vehicles' detector boxes at the nearest analysed time. */
      const seen = new Set();
      const same = evidenceFrames().filter(frame => {
        const key = `${frame.track_id}@${Number(frame.pts).toFixed(2)}`;
        if (Math.abs(frame.pts - nearest.pts) >= 0.06 || seen.has(key)) return false;
        seen.add(key);
        return true;
      });
      same.forEach((frame, index) => {
        const b = frame.box;
        objects.push({
          id: `box-${index}`,
          kind: "bay",
          label: `Detector box at ${Number(frame.pts).toFixed(1)} s (${frame.label || "vehicle"}, track ${frame.track_id})`,
          corners: [[b.x, b.y], [b.x + b.width, b.y], [b.x + b.width, b.y + b.height], [b.x, b.y + b.height]]
        });
      });
      frameShown = nearest.frame_index;
      return objects;
    }
    if (nearest) {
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
  function marks() {
    const times = [{ time: current.stopped_since_pts }, { time: current.candidate_pts }];
    for (const obs of (current.observations || []).slice(1)) times.push({ time: obs.stopped_since_pts });
    return times.filter(mark => seconds(mark.time) !== null);
  }

  function redrawOverlay() {
    if (!replay || !current || current.media_status !== "available") return;
    const nearest = nearestFrame(video.currentTime);
    if (nearest && nearest.frame_index === frameShown) return;
    replay.show(overlayObjects(video.currentTime), marks());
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
    if (s === null || !current || current.media_status !== "available") return;
    if (video.readyState >= 1) video.currentTime = s;
    else pendingSeek = s;
  }

  /* ---- detail ---- */
  function isConflict(incident) {
    return incident?.kind === "possible_conflict";
  }
  function isRule(incident) {
    return Boolean(incident && RULE_KINDS[incident.kind]);
  }

  function metres(value) {
    return seconds(value) === null ? "unknown" : `${Number(value).toFixed(1)} m`;
  }

  function setSectionText(headingId, heading, help) {
    const node = $(headingId);
    node.textContent = heading;
    const helpNode = node.nextElementSibling;
    if (helpNode && helpNode.classList.contains("a-help")) helpNode.textContent = help;
  }

  function vehicleWords(vehicle) {
    if (!vehicle) return "No estimate.";
    if (vehicle.status !== "ok") return `No estimate: ${vehicle.reason || "insufficient observations"}.`;
    const trail = vehicle.observed_trail || [];
    const last = trail[trail.length - 1];
    const measured = last
      ? `Measured: camera position X ${Number(last.road[0]).toFixed(1)} m, Z ${Number(last.road[1]).toFixed(1)} m at ${Number(last.common_t).toFixed(1)} s common time.`
      : "Measured: no camera position kept.";
    const estimated = vehicle.moving
      ? `Estimated: ${Number(vehicle.speed_mps).toFixed(1)} m/s ± ${Number(vehicle.sigma_velocity_mps).toFixed(1)} m/s, position ± ${Number(vehicle.sigma_position_m).toFixed(1)} m.`
      : `Estimated: stopped, position ± ${Number(vehicle.sigma_position_m).toFixed(1)} m.`;
    const interval = vehicle.input_interval || [];
    return `${measured} ${estimated} Input: ${vehicle.observations} observations from ${Number(interval[0]).toFixed(1)} s to ${Number(interval[1]).toFixed(1)} s.`;
  }

  function renderConflictFacts(incident, clearance) {
    const ev = incident.evidence;
    const decision = ev.decision_evidence || {};
    const pair = decision.pair || {};
    const thresholds = ev.thresholds || {};
    setSectionText("aci-times-heading", "Source time", "Seconds from the start of this camera's recording.");
    fillDl($("aci-times"), [
      ["First conflict estimate", clock(incident.stopped_since_pts)],
      ["Warning raised", clock(incident.candidate_pts)],
      ["Predicted closest approach", ev.closest ? `${metres(ev.closest.predicted_gap_m)} gap, ${Number(ev.closest.time_to_closest_s).toFixed(1)} s after ${clock(Number(ev.closest.t) - Number(ev.clock?.offset_seconds || 0))}` : "unknown"],
      ["Warning ended", seconds(ev.end_pts) === null ? "unknown" : `${clock(ev.end_pts)} · ${clearance.reason || ""}`],
      ["Observed clear from", seconds(clearance.observed_clear_from_pts) === null ? "Not observed" : clock(clearance.observed_clear_from_pts),
        { testid: "incident-observed-clear", muted: seconds(clearance.observed_clear_from_pts) === null }],
      ["Pair observed until", seconds(clearance.zone_observed_until_pts) === null ? "Unknown" : clock(clearance.zone_observed_until_pts)]
    ]);
    setSectionText("aci-coverage-heading", "Estimate and assumptions", "The rule's inputs. Measurements and estimates are named as such.");
    const vehicles = decision.vehicles || [];
    fillDl($("aci-coverage"), [
      ["Explanation", ev.explanation || "—"],
      ...vehicles.map((vehicle, index) => [`Vehicle ${index + 1} · ${vehicle.label}`, vehicleWords(vehicle)]),
      ["Predicted gap at the warning", `${metres(pair.predicted_gap_m)} in ${Number(pair.time_to_closest_s).toFixed(1)} s`],
      ["Threshold", `${metres(thresholds.gap_threshold_m)} plus ${metres(pair.margin_m)} for position uncertainty (${thresholds.margin_sigmas} sigma, at most ${metres(thresholds.max_margin_m)})`],
      ["Motion model", `${ev.assumptions?.motion || "constant velocity"}, horizon ${Number(thresholds.horizon_seconds).toFixed(1)} s`],
      ["Vehicle outlines", ev.assumptions?.envelopes || "assumed"],
      ["Warning timing", `raised after ${Number(thresholds.start_seconds).toFixed(1)} s of estimates; ends after ${Number(thresholds.end_seconds).toFixed(1)} s clear or ${Number(thresholds.lost_seconds).toFixed(1)} s without a decision`],
      ["Clearance needed", `${Number(clearance.clear_seconds_required).toFixed(1)} s of estimates with the vehicles clear of each other`],
      ["Limit", ev.note || "A short motion estimate does not predict a collision or driver intent."]
    ]);
    $("aci-insufficient").hidden = true;
    $("aci-reasons").replaceChildren();
    fillDl($("aci-refs"), [
      ["Origin", "conflict rule (estimate from mapped camera positions)"],
      ["Rule version", ev.rule_version],
      ["Analysis", ev.analysis_id],
      ["Match set", ev.match_set_id],
      ["Warning", `${ev.warning_id} · pair ${ev.pair}`],
      ["Clock", `execution ${ev.clock?.execution_id} · offset ${Number(ev.clock?.offset_seconds || 0).toFixed(2)} s`],
      ["Open in junction view", `/junction/recorded?set=${ev.match_set_id}&t=${Number(ev.warning_t).toFixed(1)}`],
      ["Evidence digest", shortSha(incident.evidence_sha256)]
    ]);
  }

  function renderRuleFacts(incident, clearance) {
    const ev = incident.evidence;
    const words = RULE_KINDS[incident.kind];
    const thresholds = ev.thresholds || {};
    const thresholdText = Object.entries(thresholds).map(([key, value]) => `${key.replaceAll("_", " ")} ${value}`).join(" · ");
    setSectionText("aci-times-heading", "Source time", "Seconds from the start of this camera's recording.");
    const rows = [];
    if (incident.kind === "lane_obstruction") {
      rows.push(["First stopped", clock(ev.first_stopped_pts)], ["Obstruction from", clock(ev.obstruction_from_pts)],
        ["Incident raised", clock(ev.raised_pts)], ["Obstruction ended", seconds(ev.end_pts) === null ? "unknown" : `${clock(ev.end_pts)} · ${clearance.reason || ""}`]);
    } else if (incident.kind === "queue_spillback_risk") {
      const fc = ev.forecast_at_raise || {};
      rows.push(["Warning raised", clock(ev.raised_pts)],
        ["Estimate at the warning", `reaches ${incident.zone.name} in ${fc.label || "unknown"}`],
        ["Predicted to reach", clock(ev.predicted_reach_pts)],
        ["Observed to reach", seconds(ev.reached_pts) === null ? "Not observed" : clock(ev.reached_pts)],
        ["Warning ended", seconds(ev.end_pts) === null ? "unknown" : `${clock(ev.end_pts)} · ${clearance.reason || ""}`]);
    } else {
      const arrival = ev.arrival_at_raise || {};
      const range = arrival.range || [];
      rows.push(["Warning raised", clock(ev.raised_pts)],
        ["Estimated arrival", `in ${Number(arrival.seconds).toFixed(0)} s (${Number(range[0]).toFixed(0)}–${range[1] === null || range[1] === undefined ? "?" : Number(range[1]).toFixed(0)} s)`],
        ["Predicted at", clock(ev.predicted_arrival_pts)],
        ["Zone at the warning", ev.zone_state_at_raise === "blocked" ? "Blocked (measured)" : "At risk (estimate)"],
        ["Warning ended", clock(ev.end_pts)]);
    }
    rows.push(["Observed clear from", seconds(clearance.observed_clear_from_pts) === null ? "Not observed" : clock(clearance.observed_clear_from_pts),
      { testid: "incident-observed-clear", muted: seconds(clearance.observed_clear_from_pts) === null }]);
    fillDl($("aci-times"), rows);
    setSectionText("aci-coverage-heading", "Rule inputs", "Measurements and estimates are named as such.");
    const coverage = [["Explanation", ev.explanation || "—"]];
    if (incident.kind === "lane_obstruction") {
      coverage.push(["Lane", ev.lane || "unknown"],
        ["Queued behind it", ev.queue_behind?.length ? `${ev.queue_behind.length} vehicle(s), at most ${ev.max_queue_vehicles} in the queue` : "none observed"],
        ["Clear lane ahead", ev.clear_lane_ahead ? `${metres(ev.clear_lane_ahead.length_m)} (measured)` : "unknown"]);
    } else if (incident.kind === "queue_spillback_risk") {
      const inputs = ev.inputs || {};
      coverage.push(["Lane", ev.lane || "unknown"],
        ["Input interval", inputs.input_interval ? `${Number(inputs.input_interval[0]).toFixed(1)}–${Number(inputs.input_interval[1]).toFixed(1)} s common time` : "unknown"],
        ["Arrivals and departures", `${inputs.arrivals ?? "?"} joined, ${inputs.departures ?? "?"} left`]);
    } else {
      coverage.push(["Vehicle", `${ev.label || "vehicle"} · emergency (detected)`]);
      if (ev.assumption) coverage.push(["Assumption", ev.assumption]);
    }
    coverage.push(["Thresholds", thresholdText || "—"], ["Clearance note", clearance.reason || "—"], ["Limit", ev.note || words.origin]);
    fillDl($("aci-coverage"), coverage);
    $("aci-insufficient").hidden = true;
    $("aci-reasons").replaceChildren();
    const refs = [
      ["Origin", `${words.noun.toLowerCase()} rule (from mapped camera positions)`],
      ["Rule version", ev.rule_version],
      ["Queue analysis", ev.analysis_id]
    ];
    if (ev.forecast_id) refs.push(["Forecast analysis", ev.forecast_id]);
    const at = seconds(ev.raised_pts) === null ? 0 : Number(ev.raised_pts) + Number(ev.clock?.offset_seconds || 0);
    refs.push(["Match set", ev.match_set_id],
      ["Clock", `execution ${ev.clock?.execution_id} · offset ${Number(ev.clock?.offset_seconds || 0).toFixed(2)} s`],
      ["Open in junction view", `/junction/recorded?set=${ev.match_set_id}&t=${at.toFixed(1)}`],
      ["Evidence digest", shortSha(incident.evidence_sha256)]);
    fillDl($("aci-refs"), refs);
  }

  /* ---- phases 05-07: suggestion, recommendations and outcome check ---- */
  function renderSuggestion(incident) {
    const box = $("aci-suggestion");
    const item = (incident.suggestions || [])[0];
    box.hidden = !item;
    if (!item) return;
    $("aci-suggestion-title").textContent = "Likely permitted: emergency vehicle (detected)";
    $("aci-suggestion-text").textContent = `${item.reason} Suggested action: ${item.suggested_action}. Rule ${item.rule_version}.`;
  }

  function recommendable(incident) {
    return ["blocked_access", ...Object.keys(RULE_KINDS)].includes(incident.kind);
  }

  function decisionForm(rec, incident) {
    const form = el("form", "aci-rec-form");
    form.noValidate = true;
    const id = `aci-rec-${rec.id}`;
    const label = el("label", "a-label", "Reason or change (optional to accept; required to change or reject)");
    label.htmlFor = `${id}-text`;
    const text = el("textarea", "a-textarea");
    text.id = `${id}-text`;
    text.maxLength = 1000;
    const timeLabel = el("label", "a-label", "Recording time you reviewed (seconds)");
    timeLabel.htmlFor = `${id}-pts`;
    const time = el("input", "a-input aci-time-input");
    Object.assign(time, { id: `${id}-pts`, type: "number", min: "0", step: "0.1", inputMode: "decimal" });
    time.value = Number.isFinite(video.currentTime) && current?.media_status === "available" && video.currentTime > 0
      ? video.currentTime.toFixed(1) : Number(incident.candidate_pts).toFixed(1);
    const row = el("div", "aci-actions");
    const buttons = [];
    if (rec.status === "recommended") {
      buttons.push(["accept", "Accept", "a-btn a-btn--primary a-btn--sm"], ["change", "Change and accept", "a-btn a-btn--sm"]);
    }
    buttons.push(["reject", "Reject", "a-btn a-btn--sm a-btn--ghost"]);
    for (const [decision, words, cls] of buttons) {
      const button = el("button", cls, words);
      button.type = "button";
      button.dataset.testid = `recommendation-${decision}`;
      button.addEventListener("click", () => decide(rec, decision, text, time, button));
      row.append(button);
    }
    form.append(label, text, timeLabel, time, row);
    return form;
  }

  function renderRecommendations(incident) {
    const section = $("aci-recommend");
    section.hidden = !recommendable(incident);
    if (section.hidden) return;
    const listNode = $("aci-rec-list");
    listNode.replaceChildren();
    const rows = incident.recommendations || [];
    const decided = rows.find(rec => rec.decision && rec.decision.decision !== "reject");
    $("aci-recommend-get").textContent = rows.length ? "Ask again" : "Get recommendations";
    for (const rec of rows) {
      const li = el("li", `aci-rec aci-rec--${rec.status}`);
      li.dataset.testid = `recommendation-${rec.entry_id}`;
      const head = el("div", "aci-rec-head");
      if (rec.rank) {
        const rank = el("span", "aci-rec-rank", String(rec.rank));
        rank.setAttribute("aria-label", `Rank ${rec.rank}`);
        head.append(rank);
      }
      head.append(el("strong", "aci-rec-title", rec.entry.intervention),
        chip(rec.status_label, rec.status === "recommended" ? "a-chip--running aci-chip-steady" : "a-chip--failed"));
      li.append(head);
      const dl = el("dl", "aci-dl");
      fillDl(dl, [
        ["Situation", rec.entry.situation],
        ["Expected outcome", `${rec.entry.expected_outcome?.description || rec.entry.expected_outcome?.metric}`],
        ["If it does not work", rec.entry.next_step || "—"],
        ["Needs", (rec.entry.required_capabilities || []).join(", ") || "nothing extra"]
      ]);
      li.append(dl, el("p", "aci-rec-reason", `Why: ${rec.reason}.`));
      if (rec.decision) {
        const d = rec.decision;
        const when = seconds(d.source_pts) === null ? "" : ` at ${clock(d.source_pts)}`;
        const deadline = seconds(d.deadline_pts) === null ? "" : ` Deadline ${clock(d.deadline_pts)}.`;
        li.append(el("p", "aci-rec-decided", `${d.decision_label} by ${d.actor || "you"}${when}.${d.intervention ? ` Changed to: ${d.intervention}.` : ""}${d.reason ? ` ${d.reason}` : ""}${deadline}`));
      } else if (!decided && OPEN_STATES.has(incident.state)) {
        li.append(decisionForm(rec, incident));
      }
      listNode.append(li);
    }
    renderProgress(incident, decided);
  }

  function renderProgress(incident, decided) {
    const box = $("aci-progress");
    box.hidden = !decided;
    if (!decided) return;
    const line = $("aci-progress-line");
    const next = $("aci-progress-next");
    const latest = decided.decision.latest_verification;
    if (!latest) {
      line.dataset.status = "pending";
      line.textContent = `Expected: ${decided.entry.expected_outcome?.description}. Not checked yet.`;
      next.textContent = "";
      return;
    }
    const r = latest.result;
    line.dataset.status = latest.status;
    const left = latest.status === "pending" && seconds(r.time_left_s) !== null ? ` · ${Number(r.time_left_s).toFixed(0)} s left` : "";
    line.textContent = `${VERIFY_WORDS[latest.status] || latest.status}: ${r.expected}. ${r.reason}${left}. Measured: ${r.measured || "—"}.`;
    next.textContent = latest.status === "not_achieved" && r.next_step ? `Next step: ${r.next_step}.`
      : r.offer || "";
  }

  async function reloadCurrent(message, target) {
    const data = await api(`/api/access-incidents/${encodeURIComponent(current.id)}`);
    updateListItem(data.incident);
    renderDetail(data.incident);
    const doneNode = $("aci-recommend-done");
    doneNode.textContent = message || "";
    if (message) (target || doneNode).focus();
  }

  function recommendError(message) {
    const box = $("aci-recommend-error");
    $("aci-recommend-done").textContent = "";
    box.textContent = message;
    box.hidden = false;
    box.focus();
  }

  async function decide(rec, decision, text, time, button) {
    if (!current || busy) return;
    $("aci-recommend-error").hidden = true;
    const words = text.value.trim();
    if (decision !== "accept" && !words) {
      recommendError(decision === "change" ? "Describe the changed intervention first." : "Say why you reject this recommendation.");
      text.focus();
      return;
    }
    const payload = { decision, expected_revision: current.revision };
    if (decision === "change") payload.intervention = words;
    else if (words) payload.reason = words;
    const typed = seconds(time.value.trim());
    if (decision !== "reject") {
      if (typed === null) { recommendError("Give the recording time you reviewed. The deadline runs from it."); time.focus(); return; }
      payload.source_pts = typed;
    }
    busy = true;
    button.setAttribute("aria-busy", "true");
    try {
      await api(rec.decision_url, { method: "POST", body: JSON.stringify(payload) });
      busy = false;
      await reloadCurrent(decision === "reject" ? "Recommendation rejected. Your reason is in the history."
        : "Recommendation accepted. The response is in the history; check the outcome when the footage allows.");
    } catch (error) {
      busy = false;
      button.removeAttribute("aria-busy");
      if (error.status === 409) { try { await reloadCurrent(""); } catch (ignored) { /* keep the message */ } }
      recommendError(error.message);
    }
  }

  $("aci-recommend-get").addEventListener("click", async event => {
    if (!current || busy) return;
    const button = event.currentTarget;
    $("aci-recommend-error").hidden = true;
    busy = true;
    button.setAttribute("aria-busy", "true");
    const payload = {};
    if (current.media_status === "available" && Number.isFinite(video.currentTime) && video.currentTime > 0) payload.at_pts = Number(video.currentTime.toFixed(2));
    try {
      await api(current.recommendations_url, { method: "POST", body: JSON.stringify(payload) });
      busy = false;
      await reloadCurrent("Recommendations are listed below, best first.");
    } catch (error) {
      busy = false;
      recommendError(error.message);
    } finally {
      button.removeAttribute("aria-busy");
    }
  });

  $("aci-verify").addEventListener("click", async event => {
    if (!current || busy) return;
    const button = event.currentTarget;
    busy = true;
    button.setAttribute("aria-busy", "true");
    try {
      await api(current.verify_url, { method: "POST", body: "{}" });
      busy = false;
      await reloadCurrent("Outcome checked. The result is in the history.", $("aci-progress-line"));
    } catch (error) {
      busy = false;
      recommendError(error.message);
    } finally {
      button.removeAttribute("aria-busy");
    }
  });

  function renderAccessRule(incident, changed) {
    const config = incident.evidence?.refs?.recipe_configuration;
    rulePanel.hidden = incident.kind !== "blocked_access" || !config || seconds(config.obstruction_seconds) === null;
    if (rulePanel.hidden) return;
    fillDl($("aci-rule-settings"), [
      ["Stop duration", shortSecs(config.obstruction_seconds)],
      ["Clearance hold", shortSecs(config.clearance_seconds)],
      ["Motion window", shortSecs(config.stop_window_seconds)],
      ["Maximum frame gap", shortSecs(config.max_gap_seconds)],
    ]);
    if (changed && ruleForm) {
      $("aci-rule-stop").value = config.obstruction_seconds;
      $("aci-rule-clear").value = config.clearance_seconds;
      $("aci-rule-save").disabled = false;
      $("aci-rule-status").textContent = "";
      ruleForm.hidden = false;
    }
  }

  ruleForm?.addEventListener("submit", async event => {
    event.preventDefault();
    if (!current || rulePanel.hidden) return;
    const incident = current;
    const save = $("aci-rule-save");
    const status = $("aci-rule-status");
    const configuration = {
      ...incident.evidence.refs.recipe_configuration,
      obstruction_seconds: $("aci-rule-stop").valueAsNumber,
      clearance_seconds: $("aci-rule-clear").valueAsNumber,
    };
    save.disabled = true;
    status.textContent = "Saving recipe version…";
    try {
      const data = await api(`/api/operations/${encodeURIComponent(incident.operation.id)}/recipe-versions`, {
        method: "POST",
        body: JSON.stringify({ recipe_key: "vehicle_access", configuration }),
      });
      if (current?.id === incident.id) status.textContent = `Recipe version ${data.recipe_version.version} saved for future runs.`;
    } catch (error) {
      if (current?.id === incident.id) status.textContent = error.message;
    } finally {
      if (current?.id === incident.id) save.disabled = false;
    }
  });

  function renderDetail(incident) {
    const changed = !current || current.id !== incident.id;
    current = incident;
    frameShown = null;
    body.hidden = false;
    detailEmpty.hidden = true;
    heading.textContent = `${incident.zone.name} · ${incident.label}`;
    const ruleWords = RULE_KINDS[incident.kind];
    $("aci-origin").textContent = isConflict(incident)
      ? "Found by the conflict rule from mapped camera positions. It is an estimate for you to review."
      : ruleWords ? ruleWords.origin : incident.origin_text;
    $("aci-overlay-caption").textContent = isConflict(incident)
      ? "Outlines: the detector's boxes of both vehicles at the nearest evidence frame in this camera."
      : ruleWords ? ruleWords.overlay
        : "Dashed outline: protected zone. Second outline: the detector's box at the nearest evidence frame.";
    renderSuggestion(incident);
    renderRecommendations(incident);
    renderAccessRule(incident, changed);
    const recordingParts = [incident.recording.source_name, incident.recording.filename,
      runWords(incident.run) || `run ${incident.execution_id.slice(0, 8)}`, `track ${incident.track_id}`];
    $("aci-recording").textContent = recordingParts.join(" · ");
    renderChips(incident);

    const available = incident.media_status === "available";
    const mediaNote = $("aci-media-missing");
    mediaNote.hidden = available;
    $("aci-media-message").textContent = incident.media_message
      || "The recording file is not stored any more, so the footage cannot play. The detector evidence and history below are kept.";
    $("aci-replay").hidden = !available;
    $("aci-use-time").hidden = !available;
    if (available) {
      const stage = root.querySelector(".replay-stage");
      const { width, height } = incident.recording;
      /* The overlay maps fractions of the stage, so the stage takes the recording's own shape. */
      if (stage && width > 0 && height > 0) stage.style.aspectRatio = `${width} / ${height}`;
      let target = null;
      if (changed) {
        target = incident.stopped_since_pts;
        if (startTime !== null && incident.id === startId) target = startTime;
        startTime = null;
      }
      const url = incident.recording.content_url;
      if (video.dataset.src !== url) {
        video.dataset.src = url;
        pendingSeek = target ?? incident.stopped_since_pts;
        video.src = url;
        video.load();
      } else if (target !== null) {
        seek(target);
      }
      if (replay) replay.show(overlayObjects(seconds(target) ?? video.currentTime), marks());
    } else if (video.dataset.src) {
      video.pause();
      video.removeAttribute("src");
      delete video.dataset.src;
      video.load();
      if (changed) writeUrl({ time: null });
    }
    const clearance = clearanceOf(incident);
    $("aci-jump-clear").disabled = seconds(clearance.observed_clear_from_pts) === null || !available;

    const ev = incident.evidence;
    $("aci-observations-help").textContent = isConflict(incident)
      ? "The same vehicles came close again before the warning was observed clear, so these warnings are one incident."
      : "The zone was not observed clear between these stops, so they are one incident.";
    const ptsLabel = root.querySelector("label[for='aci-source-pts']");
    if (ptsLabel) ptsLabel.textContent = isConflict(incident)
      ? "Recording time when you saw the vehicles clear of each other (seconds)"
      : ruleWords ? ruleWords.clearPts : "Recording time when you saw the zone clear (seconds)";
    const jumpWords = isConflict(incident)
      ? { first_seen_pts: "First estimate", stopped_since_pts: "First estimate", candidate_pts: "Warning raised", observed_clear_from_pts: "Observed clear" }
      : ruleWords ? { first_seen_pts: ruleWords.first, stopped_since_pts: ruleWords.raised, candidate_pts: "Incident raised", observed_clear_from_pts: ruleWords.clear }
        : { first_seen_pts: "First seen", stopped_since_pts: "Stopped since", candidate_pts: "Rule met", observed_clear_from_pts: "Observed clear" };
    for (const button of root.querySelectorAll("[data-jump]")) {
      if (jumpWords[button.dataset.jump]) button.textContent = jumpWords[button.dataset.jump];
      if (button.dataset.jump === "first_seen_pts") button.hidden = isConflict(incident) || incident.kind === "emergency_access_conflict";
    }
    if (isConflict(incident) || ruleWords) {
      if (ruleWords) renderRuleFacts(incident, clearance);
      else renderConflictFacts(incident, clearance);
      renderObservations(incident, available);
      renderReview(incident, { reset: changed });
      renderHistory(incident.actions || []);
      renderRelated(incident.related || []);
      if (changed) {
        repeatResult.replaceChildren();
        repeatButton.disabled = false;
      }
      repeatButton.hidden = !incident.reproduce_url;
      for (const button of list.querySelectorAll(".aci-item")) {
        button.setAttribute("aria-pressed", String(button.dataset.incidentId === incident.id));
      }
      return;
    }
    setSectionText("aci-times-heading", "Source time", "Seconds from the start of the recording.");
    setSectionText("aci-coverage-heading", "Observation coverage", "What the detector run actually analysed.");
    fillDl($("aci-times"), [
      ["First seen in zone", clock(incident.first_seen_pts)],
      ["Stopped since", clock(incident.stopped_since_pts)],
      ["Rule met", clock(incident.candidate_pts)],
      ["Last observed in zone", clock(incident.last_observed_pts)],
      ["Stop duration", `${Number(ev.stop_duration_seconds).toFixed(1)} s`],
      ["Observed clear from", seconds(clearance.observed_clear_from_pts) === null ? "Not observed" : clock(clearance.observed_clear_from_pts),
        { testid: "incident-observed-clear", muted: seconds(clearance.observed_clear_from_pts) === null }],
      ["Zone observed until", seconds(clearance.zone_observed_until_pts) === null ? "Unknown" : clock(clearance.zone_observed_until_pts)]
    ]);
    const obs = ev.observation || {};
    const motion = ev.motion || {};
    fillDl($("aci-coverage"), [
      ["Frames in episode", String(obs.frames_in_episode)],
      ["Frames with the vehicle visible", String(obs.visible_frames)],
      ["Largest gap between frames", `${Number(obs.max_gap_seconds).toFixed(2)} s`],
      ["Movement while stopped", `${Number(motion.max_displacement).toFixed(3)} (limit ${Number(motion.threshold).toFixed(3)} over ${Number(motion.window_seconds).toFixed(1)} s, in vehicle heights)`],
      ["Clearance needed", `${Number(clearance.clear_seconds_required).toFixed(1)} s of an observed empty zone`],
      ["Clearance note", clearance.reason || "—"],
      ["Frame policy", ev.refs.frame_policy]
    ]);
    const reasons = ev.insufficient_reasons || [];
    $("aci-insufficient").hidden = incident.evidence_status !== "insufficient";
    $("aci-reasons").replaceChildren(...reasons.map(text => el("li", "", text)));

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

    renderObservations(incident, available);
    renderReview(incident, { reset: changed });
    renderHistory(incident.actions || []);
    renderRelated(incident.related || []);
    if (changed) {
      repeatResult.replaceChildren();
      repeatButton.disabled = false;
    }
    repeatButton.hidden = !incident.reproduce_url;
    for (const button of list.querySelectorAll(".aci-item")) {
      button.setAttribute("aria-pressed", String(button.dataset.incidentId === incident.id));
    }
  }

  function acknowledgedByYou(incident) {
    /* The API leaves "acknowledge" out of allowed_actions once this user has acknowledged an open incident. */
    if (typeof incident.acknowledged_by_you === "boolean") return incident.acknowledged_by_you;
    return OPEN_STATES.has(incident.state) && !(incident.allowed_actions || []).includes("acknowledge");
  }

  function renderChips(incident) {
    const chips = [
      chip(stateWord(incident), STATE_CHIP[incident.state], "incident-state"),
      chip(evidenceWord(incident.evidence_status), incident.evidence_status === "insufficient" ? "a-chip--attention" : "", "incident-evidence-status")
    ];
    if (incident.assignee) chips.push(chip(`Assigned to ${incident.assignee}`, "aci-chip-plain", "incident-assignee-chip"));
    if (incident.acknowledged) {
      chips.push(chip(acknowledgedByYou(incident) ? "Acknowledged by you" : "Acknowledged", "aci-chip-plain", "incident-acknowledged-chip"));
    } else if (OPEN_STATES.has(incident.state)) {
      chips.push(chip("Not acknowledged", "aci-chip-plain", "incident-acknowledged-chip"));
    }
    $("aci-chips").replaceChildren(...chips);
  }

  function renderObservations(incident, available) {
    const observations = incident.observations || [];
    const section = $("aci-observations");
    const many = Number(incident.observation_count) > 1 && observations.length > 1;
    section.hidden = !many;
    const target = $("aci-obs-list");
    target.replaceChildren();
    if (!many) return;
    $("aci-observation-count").textContent = `(${observations.length})`;
    $("aci-observations-heading").firstChild.textContent = isConflict(incident) ? "Related warnings " : "Repeated stops ";
    for (const obs of observations) {
      const n = Number(obs.sequence) + 1;
      const li = el("li", "aci-obs");
      const text = el("div", "aci-obs-text");
      const conflict = isConflict(incident);
      text.append(el("strong", "", conflict ? `Warning ${n}` : `Stop ${n}`));
      text.append(el("span", "aci-obs-times", conflict
        ? `First estimate ${shortSecs(obs.stopped_since_pts)} · warning ${shortSecs(obs.candidate_pts)} · observed until ${shortSecs(obs.last_observed_pts)}`
        : `Stopped from ${shortSecs(obs.stopped_since_pts)} · rule met ${shortSecs(obs.candidate_pts)} · last seen ${shortSecs(obs.last_observed_pts)}`));
      if (obs.evidence_status === "insufficient") text.append(chip("Insufficient", "a-chip--attention"));
      li.append(text);
      if (available) {
        const jumps = el("div", "aci-obs-jumps");
        jumps.setAttribute("role", "group");
        jumps.setAttribute("aria-label", conflict ? `Go to warning ${n}` : `Go to stop ${n}`);
        const fields = conflict ? [["stopped_since_pts", "First estimate"], ["candidate_pts", "Warning"]] : [["stopped_since_pts", "Stopped since"], ["candidate_pts", "Rule met"]];
        for (const [field, words] of fields) {
          if (seconds(obs[field]) === null) continue;
          const button = el("button", "a-btn a-btn--sm", words);
          button.type = "button";
          button.setAttribute("aria-label", `${conflict ? "Warning" : "Stop"} ${n}: go to ${words.toLowerCase()}, ${Number(obs[field]).toFixed(1)} seconds`);
          button.dataset.testid = `incident-observation-${n}-${field}`;
          button.addEventListener("click", () => seek(obs[field]));
          jumps.append(button);
        }
        li.append(jumps);
      }
      target.append(li);
    }
  }

  function renderRelated(related) {
    const section = $("aci-related");
    section.hidden = related.length === 0;
    const target = $("aci-related-list");
    target.replaceChildren();
    for (const item of related) {
      const li = el("li", "aci-related-item");
      const link = el("a", "aci-related-link", `Run ${item.run?.short || item.run_short || item.short || "?"}`);
      link.href = `?incident=${encodeURIComponent(item.id)}`;
      link.dataset.testid = `incident-related-${item.id}`;
      link.addEventListener("click", event => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
        event.preventDefault();
        select(item.id, { focusHeading: true });
      });
      li.append(link, chip(item.state_label || STATE_WORDS[item.state] || item.state, STATE_CHIP[item.state]),
        el("span", "aci-related-meta", `Stopped from ${shortSecs(item.stopped_since_pts)}`));
      target.append(li);
    }
  }

  function renderReview(incident, { reset = false } = {}) {
    const allowed = new Set(incident.allowed_actions || []);
    const show = (id, visible) => { $(id).hidden = !visible; };
    const help = $("aci-review-help");
    if (reset) {
      errorBox.hidden = true;
      errorBox.textContent = "";
      done.textContent = "";
      for (const id of ["aci-reason", "aci-response-note", "aci-resume-reason", "aci-note", "aci-assignee"]) $(id).value = "";
    }
    show("aci-confirm", allowed.has("confirm"));
    show("aci-mark-pending", allowed.has("mark_clearance_pending"));
    show("aci-form-review", allowed.has("dismiss") || allowed.has("keep_in_review"));
    show("aci-dismiss", allowed.has("dismiss"));
    show("aci-keep", allowed.has("keep_in_review"));
    show("aci-form-response", allowed.has("record_response"));
    show("aci-form-clearance", allowed.has("confirm_clearance"));
    show("aci-form-resume", allowed.has("resume_monitoring"));
    show("aci-ack-row", allowed.has("acknowledge"));
    show("aci-form-assign", allowed.has("assign"));
    show("aci-unassign", allowed.has("assign") && Boolean(incident.assignee));
    $("aci-assign").textContent = incident.assignee ? "Change" : "Assign";
    show("aci-coord", allowed.has("acknowledge") || allowed.has("assign"));
    show("aci-form-note", allowed.has("note"));
    show("aci-review-fields", allowed.size > 0);
    if (allowed.has("assign") && (reset || !assigneeInput.value)) assigneeInput.value = incident.assignee || "";

    const clearance = clearanceOf(incident);
    const observedClear = seconds(clearance.observed_clear_from_pts);
    const pendingHelp = $("aci-pending-help");
    const pendingBlocked = allowed.has("mark_clearance_pending") && observedClear === null;
    $("aci-mark-pending").disabled = pendingBlocked;
    pendingHelp.hidden = !pendingBlocked;
    pendingHelp.textContent = pendingBlocked
      ? (incident.clearance_refusal || (isConflict(incident)
        ? "The recording has not shown the vehicles clear of each other yet, so clearance cannot be marked pending."
        : "The recording has not shown the zone clear yet, so clearance cannot be marked pending."))
      : "";
    $("aci-clear").disabled = allowed.has("confirm_clearance") && Boolean(incident.clearance_refusal);
    if (allowed.has("confirm_clearance") && (reset || sourcePts.value === "") && observedClear !== null) {
      sourcePts.value = observedClear.toFixed(1);
    }

    const ruleHelp = {
      lane_obstruction: {
        needs_review: "Watch the footage from the stop. Confirm if the vehicle really blocks the lane. Dismiss it with a reason if not, for example a delivery that is allowed to stop.",
        confirmed: "Record what you do about the obstruction, or accept a recommendation above.",
        monitoring: "Keep watching. When the recording shows the vehicle moving, mark clearance pending.",
        clearance_pending: incident.clearance_refusal || `The recording shows the obstruction moving from ${clock(observedClear)}. Check it, then confirm clearance.`
      },
      queue_spillback_risk: {
        needs_review: "This is a forecast. Watch the queue and confirm if it really grows towards the zone. Dismiss it with a reason if not.",
        confirmed: "Record what you do about the queue, or accept a recommendation above.",
        monitoring: "Keep watching. When the forecast clears, mark clearance pending.",
        clearance_pending: incident.clearance_refusal || `The forecast cleared from ${clock(observedClear)}. Check the footage, then confirm clearance.`
      },
      emergency_access_conflict: {
        needs_review: "An emergency vehicle (detected) is estimated to reach the zone soon. Confirm and act, or dismiss with a reason.",
        confirmed: "Record what you do, or accept a recommendation above.",
        monitoring: "Keep watching. Close this warning with the blocked-access incident of the same zone.",
        clearance_pending: incident.clearance_refusal || "Check the footage, then confirm clearance."
      }
    }[incident.kind];
    const words = ruleHelp ? {
      ...ruleHelp,
      dismissed: "This incident was dismissed. You can still add a note.",
      closed: "This incident is closed. You can still add a note."
    } : isConflict(incident) ? {
      needs_review: "Watch both cameras from the first estimate. Confirm if the vehicles really approach each other. Dismiss it with a reason if not. The warning is an estimate, not a prediction of a collision.",
      confirmed: "Record what you do about the warning, for example a call to the site team.",
      monitoring: "Keep watching. When the recording shows the vehicles clear of each other, mark clearance pending.",
      clearance_pending: incident.clearance_refusal
        || `The recording shows the vehicles clear of each other from ${clock(observedClear)}. Check it, then confirm clearance. This does not prove the junction is safe.`,
      dismissed: "This warning was dismissed. You can still add a note.",
      closed: "This warning is closed. You can still add a note."
    } : {
      needs_review: "Watch the footage from the stop. Confirm if a vehicle blocks the protected zone. Dismiss it with a reason if not.",
      confirmed: "Record what you do about the blocked zone, for example a call to security.",
      monitoring: "Keep watching the zone. When the recording shows it clear, mark clearance pending.",
      clearance_pending: incident.clearance_refusal
        || `The recording shows the zone clear from ${clock(observedClear)}. Check it, then confirm clearance. If the zone is not clear, resume monitoring.`,
      dismissed: "This incident was dismissed. You can still add a note.",
      closed: "This incident is closed. You can still add a note."
    };
    help.textContent = words[incident.state] || "";
  }

  function renderHistory(actions) {
    const history = $("aci-history");
    history.replaceChildren();
    for (const entry of actions) {
      const kind = entry.kind || (entry.by === "detector" ? "rule_result" : "decision");
      const li = el("li", `aci-history-item aci-history-item--${kind}`);
      li.dataset.kind = kind;
      const head = el("p", "aci-history-head");
      head.append(el("span", "aci-kind", KIND_WORDS[kind] || kind));
      const actor = kind === "rule_result" ? "Detector run"
        : kind === "system" && !entry.actor ? "System"
          : `Operator ${entry.actor_name || entry.actor || ""}`.trim();
      head.append(el("strong", "", actor));
      const verb = kind === "rule_result" ? "recorded a candidate (needs review)" : String(entry.action_label || entry.action).toLowerCase();
      head.append(document.createTextNode(` ${verb}`));
      li.append(head);
      if (entry.from_state && entry.to_state && entry.from_state !== entry.to_state) {
        li.append(el("p", "aci-history-change",
          `${STATE_WORDS[entry.from_state] || entry.from_state} to ${STATE_WORDS[entry.to_state] || entry.to_state}`));
      }
      const meta = el("dl", "aci-history-meta");
      const server = document.createElement("div");
      const time = el("time", "", localTime(entry.acted_at));
      time.dateTime = entry.acted_at || "";
      const serverDd = document.createElement("dd");
      serverDd.append(time);
      server.append(el("dt", "", "Server time"), serverDd);
      meta.append(server);
      if (seconds(entry.source_pts) !== null) {
        const source = document.createElement("div");
        source.append(el("dt", "", kind === "rule_result" ? "Rule met at" : "Recording time"),
          el("dd", "", `${Number(entry.source_pts).toFixed(1)} s`));
        meta.append(source);
      }
      li.append(meta);
      if (entry.action === "assign" && typeof entry.assignee === "string") {
        li.append(el("p", "aci-history-reason", entry.assignee ? `Assigned to ${entry.assignee}` : "Assignee removed"));
      }
      if (entry.reason) {
        const why = el("p", "aci-history-reason");
        why.append(el("q", "", entry.reason));
        li.append(why);
      }
      history.append(li);
    }
  }

  async function select(id, { focusHeading = true, quiet = false } = {}) {
    if (current?.id !== id) done.textContent = "";
    try {
      const data = await api(`/api/access-incidents/${encodeURIComponent(id)}`);
      renderDetail(data.incident);
      writeUrl({ id });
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
    button.addEventListener("click", () => {
      if (!current) return;
      const field = button.dataset.jump;
      seek(field === "observed_clear_from_pts" ? clearanceOf(current).observed_clear_from_pts : current[field]);
    });
  });

  /* ---- actions ---- */
  function showError(message, focusTarget) {
    done.textContent = "";
    errorBox.textContent = message;
    errorBox.hidden = false;
    (focusTarget || errorBox).focus();
  }

  function setBusy(on, trigger) {
    busy = on;
    root.querySelectorAll("[data-action]").forEach(button => {
      if (on) {
        button.dataset.wasDisabled = String(button.disabled);
        button.disabled = true;
      } else {
        button.disabled = button.dataset.wasDisabled === "true";
        delete button.dataset.wasDisabled;
        button.removeAttribute("aria-busy");
      }
    });
    if (on && trigger) {
      trigger.setAttribute("aria-busy", "true");
      trigger.dataset.label = trigger.textContent;
      trigger.textContent = "Saving…";
    } else if (!on) {
      root.querySelectorAll("[data-action][data-label]").forEach(button => {
        button.textContent = button.dataset.label;
        delete button.dataset.label;
      });
    }
  }

  async function act(name, trigger) {
    if (!current || busy) return;
    errorBox.hidden = true;
    done.textContent = "";
    const action = name === "unassign" ? "assign" : name;
    const payload = { action, expected_revision: current.revision };
    let usedField = null;
    if (TEXT_FIELDS[action]) {
      const [fieldId, missing] = TEXT_FIELDS[action];
      const field = $(fieldId);
      if (!field.value.trim()) { showError(missing, field); return; }
      payload.reason = field.value.trim();
      usedField = field;
    }
    if (action === "confirm_clearance") {
      const typed = seconds(sourcePts.value.trim());
      if (typed === null) { showError("Give the recording time when you saw the zone clear.", sourcePts); return; }
      payload.source_pts = typed;
    }
    if (action === "assign") {
      payload.assignee = name === "unassign" ? "" : assigneeInput.value.trim();
      if (name !== "unassign" && !payload.assignee) { showError("Type the responder or team to assign.", assigneeInput); return; }
    }
    setBusy(true, trigger);
    let message = null;
    let failure = null;
    try {
      const data = await api(`/api/access-incidents/${encodeURIComponent(current.id)}/actions`, {
        method: "POST",
        body: JSON.stringify(payload)
      });
      const updated = data.incident;
      if (usedField) usedField.value = "";
      if (action === "confirm_clearance") sourcePts.value = "";
      if (action === "assign") assigneeInput.value = updated.assignee || "";
      setBusy(false);
      updateListItem(updated);
      renderDetail(updated);
      message = action === "assign"
        ? (payload.assignee ? `Assigned to ${payload.assignee}.` : "Assignee removed.")
        : (DONE_WORDS[action] || `Saved: ${stateWord(updated).toLowerCase()}.`);
    } catch (error) {
      failure = error;
      setBusy(false);
      if (error.status === 409) {
        /* Someone else may have acted, or the evidence refused it: show the stored incident again. */
        try {
          const data = await api(`/api/access-incidents/${encodeURIComponent(current.id)}`);
          updateListItem(data.incident);
          renderDetail(data.incident);
        } catch (ignored) { /* keep the message */ }
      }
    }
    if (failure) {
      const reloaded = failure.status === 409 ? " The incident was loaded again with its current state." : "";
      showError(`${failure.message}${reloaded}`);
    } else {
      done.textContent = message;
      done.focus();
    }
  }

  root.querySelectorAll("button[data-action]:not([type='submit'])").forEach(button => {
    button.addEventListener("click", () => act(button.dataset.action, button));
  });
  root.querySelectorAll(".aci-form").forEach(form => {
    form.addEventListener("submit", event => {
      event.preventDefault();
      const submitter = event.submitter && event.submitter.dataset.action
        ? event.submitter
        : form.querySelector("button[type='submit']:not([hidden])");
      if (submitter && !submitter.disabled) act(submitter.dataset.action, submitter);
    });
  });

  /* ---- repeat the rule ---- */
  repeatButton.addEventListener("click", async () => {
    if (!current?.reproduce_url || repeatButton.disabled) return;
    const id = current.id;
    repeatButton.disabled = true;
    repeatButton.setAttribute("aria-busy", "true");
    const label = repeatButton.textContent;
    repeatButton.textContent = "Repeating…";
    repeatResult.replaceChildren(el("p", "a-help", "Repeating the rule on the stored detections…"));
    try {
      const data = await api(current.reproduce_url);
      if (current?.id !== id) return;
      const note = el("div", `a-note ${data.reproduced ? "a-note--ok" : "a-note--warn"}`);
      const text = document.createElement("div");
      text.append(el("p", "", data.message || (data.reproduced ? "The rule gave the same result." : "The rule gave a different result.")));
      const rows = data.observations || [];
      if (rows.length) {
        const ul = el("ul", "aci-repeat-list");
        for (const row of rows) {
          ul.append(el("li", "", `Evidence ${shortSha(row.identity_sha256)}: ${row.match ? "same digest" : "different digest"}`));
        }
        text.append(ul);
      }
      note.append(text);
      repeatResult.replaceChildren(note);
    } catch (error) {
      if (current?.id !== id) return;
      repeatResult.replaceChildren(el("p", "a-error", error.message));
    } finally {
      repeatButton.disabled = false;
      repeatButton.removeAttribute("aria-busy");
      repeatButton.textContent = label;
    }
  });

  filter.addEventListener("change", () => loadList(current?.id));
  loadList(startId);
})();
