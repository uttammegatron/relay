(() => {
  "use strict";

  const STORAGE_KEYS = {
    cookieSource: "relay.cookieSource",
    cookieFile: "relay.cookieFile",
    outputDir: "relay.outputDir",
  };

  const COOKIE_LABELS = {
    none: "No Cookies",
    chrome: "Chrome",
    edge: "Edge",
    brave: "Brave",
    firefox: "Firefox",
    "cookies.txt": "cookies.txt",
  };

  const isRemoteDevice =
    !window.pywebview &&
    location.hostname !== "127.0.0.1" &&
    location.hostname !== "localhost";

  const supportsHover = window.matchMedia("(hover: hover) and (pointer: fine)").matches;

  const state = {
    health: null,
    outputDir: "",
    cookieSource: localStorage.getItem(STORAGE_KEYS.cookieSource) || "none",
    cookieFile: localStorage.getItem(STORAGE_KEYS.cookieFile) || "",
    managedCookies: null,
    popoverOpen: false,
    connectPopoverOpen: false,
    lanUrl: "",
    currentMedia: null,
    mode: "video",
    selectedVideoQuality: "1080",
    selectedAudioQuality: "mp3_320",
    inspectTimer: null,
    inspectAbort: null,
    lastInspectedKey: "",
    ctaTimer: null,
    tasks: new Map(),
    eventSources: new Map(),
    dragDepth: 0,
  };

  const els = {
    adaptiveGlow: document.getElementById("adaptiveGlow"),
    dropOverlay: document.getElementById("dropOverlay"),
    toastContainer: document.getElementById("toastContainer"),

    engineStatusPill: document.getElementById("engineStatusPill"),
    engineStatusDot: document.getElementById("engineStatusDot"),
    engineStatusText: document.getElementById("engineStatusText"),

    connectPopoverAnchor: document.getElementById("connectPopoverAnchor"),
    connectDeviceBtn: document.getElementById("connectDeviceBtn"),
    connectPopoverMenu: document.getElementById("connectPopoverMenu"),
    qrContainer: document.getElementById("qrContainer"),
    lanUrlText: document.getElementById("lanUrlText"),
    copyLanUrlBtn: document.getElementById("copyLanUrlBtn"),

    cookiePopoverAnchor: document.getElementById("cookiePopoverAnchor"),
    cookieTriggerBtn: document.getElementById("cookieTriggerBtn"),
    cookieTriggerLabel: document.getElementById("cookieTriggerLabel"),
    cookieActiveBadge: document.getElementById("cookieActiveBadge"),
    cookiePopoverMenu: document.getElementById("cookiePopoverMenu"),
    popoverCookieCount: document.getElementById("popoverCookieCount"),
    popoverPickFileBtn: document.getElementById("popoverPickFileBtn"),
    popoverPickFileLabel: document.getElementById("popoverPickFileLabel"),

    outputFolderBtn: document.getElementById("outputFolderBtn"),
    outputFolderLabel: document.getElementById("outputFolderLabel"),

    urlDock: document.getElementById("urlDock"),
    urlInput: document.getElementById("urlInput"),
    dockActionBtn: document.getElementById("dockActionBtn"),
    inspectError: document.getElementById("inspectError"),
    inspectErrorText: document.getElementById("inspectErrorText"),

    inspectorStage: document.getElementById("inspectorStage"),
    inspectorCard: document.getElementById("inspectorCard"),
    inspectorThumb: document.getElementById("inspectorThumb"),
    inspectorThumbFallback: document.getElementById("inspectorThumbFallback"),
    thumbAudioWave: document.getElementById("thumbAudioWave"),
    inspectorDomain: document.getElementById("inspectorDomain"),
    inspectorDuration: document.getElementById("inspectorDuration"),
    inspectorUploader: document.getElementById("inspectorUploader"),
    inspectorExtractor: document.getElementById("inspectorExtractor"),
    inspectorTitle: document.getElementById("inspectorTitle"),
    playlistPreview: document.getElementById("playlistPreview"),

    modeToggle: document.getElementById("modeToggle"),
    modeSlider: document.getElementById("modeSlider"),
    modeVideoBtn: document.getElementById("modeVideoBtn"),
    modeAudioBtn: document.getElementById("modeAudioBtn"),
    qualityPills: document.getElementById("qualityPills"),

    downloadBtn: document.getElementById("downloadBtn"),
    downloadBtnText: document.getElementById("downloadBtnText"),
    downloadBtnSpec: document.getElementById("downloadBtnSpec"),

    queueCountBadge: document.getElementById("queueCountBadge"),
    clearCompletedBtn: document.getElementById("clearCompletedBtn"),
    queueEmpty: document.getElementById("queueEmpty"),
    queueList: document.getElementById("queueList"),
  };

  function showToast(message, type = "info", durationMs = 3200) {
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;

    const dot = document.createElement("span");
    dot.className = "toast-dot";

    const text = document.createElement("span");
    text.textContent = message;

    toast.append(dot, text);
    els.toastContainer.appendChild(toast);

    setTimeout(() => {
      toast.classList.add("leaving");
      setTimeout(() => toast.remove(), 200);
    }, durationMs);
  }

  function spawnRipple(targetBtn, event) {
    const rect = targetBtn.getBoundingClientRect();
    const size = Math.max(rect.width, rect.height);
    const wave = document.createElement("span");
    wave.className = "ripple-wave";
    wave.style.width = `${size}px`;
    wave.style.height = `${size}px`;
    const x = event && event.clientX ? event.clientX - rect.left - size / 2 : rect.width / 2 - size / 2;
    const y = event && event.clientY ? event.clientY - rect.top - size / 2 : rect.height / 2 - size / 2;
    wave.style.left = `${x}px`;
    wave.style.top = `${y}px`;
    targetBtn.appendChild(wave);
    setTimeout(() => wave.remove(), 580);
  }

  function isValidHttpUrl(value) {
    try {
      const parsed = new URL(value.trim());
      return parsed.protocol === "http:" || parsed.protocol === "https:";
    } catch {
      return false;
    }
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "";
    const mb = bytes / (1024 * 1024);
    if (mb >= 1024) return `~${(mb / 1024).toFixed(1)} GB`;
    if (mb >= 1) return `~${mb.toFixed(0)} MB`;
    return `~${(bytes / 1024).toFixed(0)} KB`;
  }

  function formatFolderDisplay(fullPath) {
    if (!fullPath) return "Downloads\\Relay";
    const normalized = fullPath.replace(/\\/g, "/").replace(/\/+$/, "");
    const parts = normalized.split("/").filter(Boolean);
    if (parts.length <= 2) return fullPath;
    return parts.slice(-2).join("\\");
  }

  function proxyThumbUrl(rawUrl) {
    if (!rawUrl) return "";
    return `/api/thumbnail?url=${encodeURIComponent(rawUrl)}`;
  }

  async function apiJson(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  function updateFolderDisplay(path) {
    state.outputDir = path;
    localStorage.setItem(STORAGE_KEYS.outputDir, path);
    els.outputFolderLabel.textContent = formatFolderDisplay(path);
    els.outputFolderBtn.title = `Save to: ${path}\nClick to choose folder`;
  }

  /* Custom Cookie Popover Logic */
  function setPopoverOpen(open) {
    state.popoverOpen = open;
    els.cookieTriggerBtn.setAttribute("aria-expanded", String(open));
    els.cookiePopoverMenu.setAttribute("aria-hidden", String(!open));
    els.cookiePopoverMenu.classList.toggle("open", open);
  }

  function syncCookieUi() {
    const mc = state.managedCookies;
    const count = mc && mc.exists ? mc.cookie_count : 0;

    els.cookieTriggerLabel.textContent = COOKIE_LABELS[state.cookieSource] || "No Cookies";

    if (count > 0 && state.cookieSource === "cookies.txt") {
      els.cookieActiveBadge.textContent = String(count);
      els.cookieActiveBadge.classList.remove("hidden");
    } else {
      els.cookieActiveBadge.classList.add("hidden");
    }

    if (count > 0) {
      els.popoverCookieCount.textContent = String(count);
      els.popoverCookieCount.classList.remove("hidden");
      els.popoverPickFileLabel.textContent = "Replace cookies.txt...";
    } else {
      els.popoverCookieCount.classList.add("hidden");
      els.popoverPickFileLabel.textContent = "Import cookies.txt...";
    }

    els.cookiePopoverMenu.querySelectorAll(".popover-item").forEach((item) => {
      const active = item.dataset.cookie === state.cookieSource;
      item.classList.toggle("active", active);
      item.setAttribute("aria-selected", String(active));
    });
  }

  /* Adaptive Thumbnail Ambient Glow via Offscreen Canvas Sampling */
  function extractAdaptiveGlow(imgEl) {
    try {
      const canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      if (!ctx) return;
      canvas.width = 16;
      canvas.height = 16;
      ctx.drawImage(imgEl, 0, 0, 16, 16);
      const { data } = ctx.getImageData(0, 0, 16, 16);

      let bestPrimary = [180, 185, 210];
      let bestScore = -1;
      let sumR = 0;
      let sumG = 0;
      let sumB = 0;
      let count = 0;

      for (let i = 0; i < data.length; i += 4) {
        const r = data[i];
        const g = data[i + 1];
        const b = data[i + 2];
        const max = Math.max(r, g, b);
        const min = Math.min(r, g, b);
        const sat = max - min;
        const lum = (r * 0.299 + g * 0.587 + b * 0.114);

        if (lum > 24 && lum < 235) {
          sumR += r;
          sumG += g;
          sumB += b;
          count += 1;
        }
        const score = sat * 1.4 + (lum > 35 && lum < 220 ? 35 : 0);
        if (score > bestScore) {
          bestScore = score;
          bestPrimary = [r, g, b];
        }
      }

      const avg = count > 0
        ? [Math.round(sumR / count), Math.round(sumG / count), Math.round(sumB / count)]
        : [150, 155, 175];

      document.documentElement.style.setProperty("--glow-primary", bestPrimary.join(", "));
      document.documentElement.style.setProperty("--glow-secondary", avg.join(", "));
      els.adaptiveGlow.classList.add("active");
    } catch {
      els.adaptiveGlow.classList.remove("active");
    }
  }

  function clearAdaptiveGlow() {
    els.adaptiveGlow.classList.remove("active");
  }

  /* Shared-Layout Sliding Segmented Control Measurement */
  function updateModeSlider() {
    const activeBtn = state.mode === "audio" ? els.modeAudioBtn : els.modeVideoBtn;
    if (!activeBtn || !els.modeSlider) return;
    const x = activeBtn.offsetLeft;
    const w = activeBtn.offsetWidth;
    if (w > 0) {
      els.modeSlider.style.width = `${w}px`;
      els.modeSlider.style.transform = `translate3d(${x}px, 0, 0)`;
    }
  }

  async function loadHealthAndSyncPreferences() {
    try {
      const savedDir = localStorage.getItem(STORAGE_KEYS.outputDir);
      if (savedDir) {
        try {
          const synced = await apiJson("/api/output-dir", {
            method: "POST",
            body: JSON.stringify({ output_dir: savedDir }),
          });
          if (synced.output_dir) updateFolderDisplay(synced.output_dir);
        } catch {
          localStorage.removeItem(STORAGE_KEYS.outputDir);
        }
      }

      const health = await apiJson("/api/health");
      state.health = health;
      state.managedCookies = health.managed_cookies || null;
      syncCookieUi();

      if (!state.outputDir && health.output_dir) {
        updateFolderDisplay(health.output_dir);
      }

      const ytdlp = health.yt_dlp_version ? `yt-dlp ${health.yt_dlp_version}` : "yt-dlp";
      if (health.ffmpeg_ready) {
        els.engineStatusDot.className = "status-dot ready";
        els.engineStatusText.textContent = "FFmpeg Ready";
        els.engineStatusPill.title = `FFmpeg (${health.ffmpeg_source || "ready"}): ${health.ffmpeg_path || ""}\n${ytdlp}`;
      } else {
        els.engineStatusDot.className = "status-dot warn";
        els.engineStatusText.textContent = "FFmpeg Missing";
        els.engineStatusPill.title = `FFmpeg not found (${ytdlp})`;
      }
    } catch {
      els.engineStatusDot.className = "status-dot warn";
      els.engineStatusText.textContent = "Offline";
    }
  }

  function syncDockState() {
    const hasText = els.urlInput.value.trim().length > 0;
    els.urlDock.classList.toggle("has-text", hasText);
    els.dockActionBtn.dataset.state = hasText ? "clear" : "paste";
    els.dockActionBtn.title = hasText ? "Clear URL" : "Paste URL from clipboard";
  }

  function showInspectError(message) {
    if (!message) {
      els.inspectError.classList.add("hidden");
      els.inspectErrorText.textContent = "";
      return;
    }
    els.inspectErrorText.textContent = message;
    els.inspectError.classList.remove("hidden");
  }

  function setInspectorOpen(open) {
    els.inspectorStage.classList.toggle("open", open);
    els.inspectorStage.setAttribute("aria-hidden", String(!open));
    if (open) {
      requestAnimationFrame(updateModeSlider);
    } else {
      clearAdaptiveGlow();
    }
  }

  async function inspectCurrentUrl(force = false) {
    const rawUrl = els.urlInput.value.trim();
    if (!rawUrl) {
      state.lastInspectedKey = "";
      state.currentMedia = null;
      els.urlDock.classList.remove("scanning");
      setInspectorOpen(false);
      showInspectError("");
      return;
    }

    if (!isValidHttpUrl(rawUrl)) {
      if (force) {
        showInspectError("Please enter a valid http:// or https:// media URL.");
      }
      return;
    }

    const requestKey = `${rawUrl}::${state.cookieSource}::${state.cookieFile}::${state.managedCookies?.updated_at || 0}`;
    if (!force && requestKey === state.lastInspectedKey && state.currentMedia) {
      setInspectorOpen(true);
      return;
    }

    if (state.inspectAbort) {
      state.inspectAbort.abort();
    }
    const controller = new AbortController();
    state.inspectAbort = controller;

    showInspectError("");
    els.urlDock.classList.add("scanning");

    try {
      const data = await apiJson("/api/info", {
        method: "POST",
        signal: controller.signal,
        body: JSON.stringify({
          url: rawUrl,
          cookie_source: state.cookieSource,
          cookie_file: state.cookieFile || null,
        }),
      });

      state.lastInspectedKey = requestKey;
      state.currentMedia = data;
      state.mode = data.recommended_mode || "video";
      if (state.mode === "video") {
        state.selectedVideoQuality = data.recommended_quality || "1080";
      } else {
        state.selectedAudioQuality = data.recommended_quality || "mp3_320";
      }

      renderInspector(false);
      els.urlDock.classList.remove("scanning");
      setInspectorOpen(true);
    } catch (err) {
      if (err.name === "AbortError") return;
      els.urlDock.classList.remove("scanning");
      setInspectorOpen(false);
      state.currentMedia = null;
      showInspectError(err.message || "Could not inspect this URL.");
    } finally {
      if (state.inspectAbort === controller) {
        state.inspectAbort = null;
      }
    }
  }

  function renderQualityCards(media) {
    const isVideo = state.mode === "video";
    const isSpotify = (media.source_type || "").startsWith("spotify_");
    const options = isVideo ? media.video_options || [] : media.audio_options || [];
    const activeId = isVideo ? state.selectedVideoQuality : state.selectedAudioQuality;

    els.qualityPills.replaceChildren();
    options.forEach((opt, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "quality-pill";
      btn.style.setProperty("--pill-idx", String(idx));
      if (opt.id === activeId && opt.available) {
        btn.classList.add("active");
      }
      btn.disabled = !opt.available;
      if (!opt.available) {
        btn.title = isSpotify ? "Audio-only source" : "Not available for this source";
      }

      if (supportsHover) {
        btn.addEventListener("pointermove", (e) => {
          const rect = btn.getBoundingClientRect();
          btn.style.setProperty("--mx", `${e.clientX - rect.left}px`);
          btn.style.setProperty("--my", `${e.clientY - rect.top}px`);
        });
      }

      const mainRow = document.createElement("div");
      mainRow.className = "quality-pill-main";

      const labelEl = document.createElement("span");
      labelEl.className = "quality-label";
      labelEl.textContent = opt.label;

      const badgeEl = document.createElement("span");
      badgeEl.className = "quality-badge";
      badgeEl.textContent = opt.badge;

      mainRow.append(labelEl, badgeEl);

      const subEl = document.createElement("span");
      subEl.className = "quality-sub";
      if (isVideo) {
        const sz = formatBytes(opt.estimated_bytes);
        subEl.textContent = opt.available ? (sz || "MP4") : "Unavailable";
      } else {
        subEl.textContent = opt.id === "mp3_320" ? "MP3 Audio" : `${opt.label} Audio`;
      }

      btn.append(mainRow, subEl);
      btn.addEventListener("click", () => {
        if (!opt.available) return;
        if (isVideo) {
          state.selectedVideoQuality = opt.id;
        } else {
          state.selectedAudioQuality = opt.id;
        }
        renderQualityCards(media);
        updateDownloadSpec(media);
      });

      els.qualityPills.appendChild(btn);
    });
  }

  function updateDownloadSpec(media) {
    const isPlaylist = Boolean(media && media.tracks && media.tracks.length > 0);
    if (els.downloadBtn.dataset.phase === "idle") {
      els.downloadBtnText.textContent = isPlaylist
        ? `Download All (${media.track_count || media.tracks.length})`
        : "Download";
    }

    if (state.mode === "video") {
      els.downloadBtnSpec.textContent = `${state.selectedVideoQuality}p MP4`;
    } else {
      const chosenAudio = (media?.audio_options || []).find((o) => o.id === state.selectedAudioQuality);
      els.downloadBtnSpec.textContent = chosenAudio
        ? `${chosenAudio.label} ${chosenAudio.badge}`
        : "Audio";
    }
  }

  function renderInspector(crossFadeQualities = false) {
    const media = state.currentMedia;
    if (!media) return;

    const isSpotify = (media.source_type || "").startsWith("spotify_");
    const isPlaylist = Boolean(media.tracks && media.tracks.length > 0);

    els.inspectorTitle.textContent = media.title || "Untitled Media";
    els.inspectorTitle.title = media.title || "";
    els.inspectorUploader.textContent = media.uploader || media.domain || "Source";
    els.inspectorExtractor.textContent = media.extractor || "MEDIA";
    els.inspectorDomain.textContent = media.domain || "web";
    els.inspectorDuration.textContent = media.duration_str || "--:--";

    // Thumbnail + adaptive color sampling
    els.inspectorThumb.classList.remove("hidden");
    els.inspectorThumbFallback.classList.add("hidden");
    if (media.thumbnail) {
      const targetSrc = proxyThumbUrl(media.thumbnail);
      if (els.inspectorThumb.getAttribute("src") !== targetSrc) {
        els.inspectorThumb.src = targetSrc;
      } else if (els.inspectorThumb.complete && els.inspectorThumb.naturalWidth > 0) {
        extractAdaptiveGlow(els.inspectorThumb);
      }
    } else {
      els.inspectorThumb.classList.add("hidden");
      els.inspectorThumbFallback.classList.remove("hidden");
      clearAdaptiveGlow();
    }

    // Playlist tracklist preview
    els.playlistPreview.replaceChildren();
    if (isPlaylist) {
      els.playlistPreview.classList.remove("hidden");
      media.tracks.slice(0, 60).forEach((t, idx) => {
        const row = document.createElement("div");
        row.className = "playlist-track-row";

        const name = document.createElement("span");
        name.className = "playlist-track-name";
        name.textContent = `${idx + 1}. ${t.title}`;

        const dur = document.createElement("span");
        dur.className = "playlist-track-dur mono";
        dur.textContent = t.duration_str || "--:--";

        row.append(name, dur);
        els.playlistPreview.appendChild(row);
      });
    } else {
      els.playlistPreview.classList.add("hidden");
    }

    if (isSpotify) {
      state.mode = "audio";
    }
    const isVideo = state.mode === "video";
    els.modeVideoBtn.disabled = isSpotify;
    els.modeVideoBtn.classList.toggle("active", isVideo);
    els.modeAudioBtn.classList.toggle("active", !isVideo);
    els.modeVideoBtn.setAttribute("aria-selected", String(isVideo));
    els.modeAudioBtn.setAttribute("aria-selected", String(!isVideo));
    els.thumbAudioWave.classList.toggle("hidden", !(isSpotify || !isVideo || !media.has_video));

    requestAnimationFrame(updateModeSlider);
    updateDownloadSpec(media);

    if (crossFadeQualities) {
      els.qualityPills.classList.add("fading");
      setTimeout(() => {
        renderQualityCards(media);
        els.qualityPills.classList.remove("fading");
      }, 115);
    } else {
      renderQualityCards(media);
    }
  }

  function setDownloadCtaPhase(phase) {
    clearTimeout(state.ctaTimer);
    els.downloadBtn.dataset.phase = phase;
    if (phase === "queuing") {
      els.downloadBtnText.textContent = "Queuing...";
    } else if (phase === "added") {
      els.downloadBtnText.textContent = "Added to Queue";
      state.ctaTimer = setTimeout(() => {
        els.downloadBtn.dataset.phase = "idle";
        updateDownloadSpec(state.currentMedia);
      }, 1150);
    } else {
      updateDownloadSpec(state.currentMedia);
    }
  }

  async function triggerDownload() {
    const media = state.currentMedia;
    const rawUrl = (media && media.url) || els.urlInput.value.trim();
    if (!isValidHttpUrl(rawUrl)) {
      showInspectError("Paste a valid URL before downloading.");
      return;
    }

    setDownloadCtaPhase("queuing");

    if (media && media.tracks && media.tracks.length > 0) {
      try {
        const res = await apiJson("/api/download-batch", {
          method: "POST",
          body: JSON.stringify({
            tracks: media.tracks,
            quality: state.selectedAudioQuality,
            cookie_source: state.cookieSource,
            cookie_file: state.cookieFile || null,
            output_dir: state.outputDir || null,
          }),
        });
        const tasks = res.tasks || [];
        for (const t of tasks.slice().reverse()) {
          upsertTask(t);
          subscribeToTask(t.task_id);
        }
        setDownloadCtaPhase("added");
        showToast(`Queued ${tasks.length} tracks`, "success");
      } catch (err) {
        setDownloadCtaPhase("idle");
        showInspectError(err.message || "Failed to queue playlist.");
      }
      return;
    }

    const quality = state.mode === "video" ? state.selectedVideoQuality : state.selectedAudioQuality;

    try {
      const task = await apiJson("/api/download", {
        method: "POST",
        body: JSON.stringify({
          url: rawUrl,
          mode: state.mode,
          quality,
          title: media ? media.title : null,
          thumbnail: media ? media.thumbnail : null,
          cookie_source: state.cookieSource,
          cookie_file: state.cookieFile || null,
          output_dir: state.outputDir || null,
          spotify_meta: media ? media.spotify_meta || null : null,
        }),
      });
      upsertTask(task);
      subscribeToTask(task.task_id);
      setDownloadCtaPhase("added");
    } catch (err) {
      setDownloadCtaPhase("idle");
      showInspectError(err.message || "Failed to start download.");
    }
  }

  function isTerminalStatus(status) {
    return status === "completed" || status === "failed" || status === "cancelled";
  }

  function subscribeToTask(taskId) {
    if (state.eventSources.has(taskId)) return;
    const source = new EventSource(`/api/progress/${encodeURIComponent(taskId)}`);
    state.eventSources.set(taskId, source);

    source.onmessage = (event) => {
      try {
        const payload = JSON.parse(event.data);
        const prev = state.tasks.get(taskId);
        upsertTask(payload);
        if (isTerminalStatus(payload.status)) {
          if (prev && prev.status !== payload.status) {
            if (payload.status === "completed") {
              showToast(`Saved ${payload.filename}`, "success");
            } else if (payload.status === "failed") {
              showToast(payload.error || "Transfer failed", "error", 4200);
            }
          }
          closeEventSource(taskId);
        }
      } catch {
        // ignore heartbeat
      }
    };

    source.onerror = () => {
      const task = state.tasks.get(taskId);
      if (task && isTerminalStatus(task.status)) {
        closeEventSource(taskId);
        return;
      }
      closeEventSource(taskId);
      setTimeout(refreshTasksSnapshot, 1200);
    };
  }

  function closeEventSource(taskId) {
    const src = state.eventSources.get(taskId);
    if (src) {
      src.close();
      state.eventSources.delete(taskId);
    }
  }

  async function refreshTasksSnapshot() {
    try {
      const data = await apiJson("/api/tasks");
      for (const t of (data.tasks || []).reverse()) {
        upsertTask(t);
        if (!isTerminalStatus(t.status)) {
          subscribeToTask(t.task_id);
        }
      }
    } catch {
      // ignore transient error
    }
  }

  function upsertTask(task) {
    state.tasks.set(task.task_id, task);
    let card = els.queueList.querySelector(`[data-task-id="${CSS.escape(task.task_id)}"]`);
    if (!card) {
      card = buildTaskCard(task);
      els.queueList.prepend(card);
    }
    updateTaskCard(card, task);
    updateQueueChrome();
  }

  function createSvgIcon(paths, sizeClass = "icon-xs") {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", sizeClass);
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.9");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    for (const d of paths) {
      const p = document.createElementNS(ns, "path");
      p.setAttribute("d", d);
      svg.appendChild(p);
    }
    return svg;
  }

  function createWaveEq() {
    const eq = document.createElement("span");
    eq.className = "wave-eq";
    eq.setAttribute("aria-hidden", "true");
    for (let i = 0; i < 4; i++) {
      eq.appendChild(document.createElement("span"));
    }
    return eq;
  }

  function buildTaskCard(task) {
    const card = document.createElement("article");
    card.className = "task-card spotlight-surface";
    card.dataset.taskId = task.task_id;

    const sheen = document.createElement("div");
    sheen.className = "spotlight-sheen";
    sheen.setAttribute("aria-hidden", "true");

    if (supportsHover) {
      card.addEventListener("pointermove", (e) => {
        if (e.pointerType !== "mouse") return;
        const rect = card.getBoundingClientRect();
        card.style.setProperty("--mx", `${e.clientX - rect.left}px`);
        card.style.setProperty("--my", `${e.clientY - rect.top}px`);
        card.style.setProperty("--spot-alpha", "1");
      });
      card.addEventListener("pointerleave", () => {
        card.style.setProperty("--spot-alpha", "0");
      });
    }

    const thumbWrap = document.createElement("div");
    thumbWrap.className = "task-thumb-wrap";
    if (task.thumbnail) {
      const img = document.createElement("img");
      img.className = "task-thumb";
      img.alt = "";
      img.src = proxyThumbUrl(task.thumbnail);
      img.addEventListener("error", () => {
        img.remove();
        thumbWrap.appendChild(createSvgIcon(["M5 5h14v14H5z", "M10 9l5 3-5 3z"], "icon-md"));
      });
      thumbWrap.appendChild(img);
    } else {
      thumbWrap.appendChild(createSvgIcon(["M5 5h14v14H5z", "M10 9l5 3-5 3z"], "icon-md"));
    }

    const main = document.createElement("div");
    main.className = "task-main";

    const topRow = document.createElement("div");
    topRow.className = "task-top-row";

    const titleEl = document.createElement("span");
    titleEl.className = "task-title";
    titleEl.dataset.role = "title";

    const badgeEl = document.createElement("span");
    badgeEl.className = "task-format-badge";
    badgeEl.dataset.role = "format";

    topRow.append(titleEl, badgeEl);

    const track = document.createElement("div");
    track.className = "task-progress-track";
    const fill = document.createElement("div");
    fill.className = "task-progress-fill";
    fill.dataset.role = "fill";
    track.appendChild(fill);

    const subRow = document.createElement("div");
    subRow.className = "task-sub-row";

    const subLeft = document.createElement("span");
    subLeft.className = "task-filename mono";
    subLeft.dataset.role = "subleft";

    const telemetry = document.createElement("div");
    telemetry.className = "task-telemetry";
    telemetry.dataset.role = "telemetry";

    subRow.append(subLeft, telemetry);
    main.append(topRow, track, subRow);

    const actions = document.createElement("div");
    actions.className = "task-actions";
    actions.dataset.role = "actions";

    card.append(sheen, thumbWrap, main, actions);
    return card;
  }

  function updateTaskCard(card, task) {
    const titleEl = card.querySelector('[data-role="title"]');
    const formatEl = card.querySelector('[data-role="format"]');
    const fillEl = card.querySelector('[data-role="fill"]');
    const subLeftEl = card.querySelector('[data-role="subleft"]');
    const telemetryEl = card.querySelector('[data-role="telemetry"]');
    const actionsEl = card.querySelector('[data-role="actions"]');

    titleEl.textContent = task.title || task.filename || "Transfer";
    titleEl.title = task.title || "";
    formatEl.textContent = task.format_label || task.mode;

    const pct = Math.max(0, Math.min(100, Number(task.percent || 0)));
    fillEl.className = "task-progress-fill";

    if (task.status === "fetching" || task.status === "processing") {
      fillEl.classList.add("indeterminate");
    } else if (task.status === "queued") {
      fillEl.style.transform = "scaleX(0)";
    } else if (task.status === "downloading") {
      fillEl.classList.add("downloading");
      fillEl.style.transform = `scaleX(${(pct / 100).toFixed(4)})`;
    } else if (task.status === "completed") {
      fillEl.classList.add("completed");
      fillEl.style.transform = "scaleX(1)";
    } else if (task.status === "failed") {
      fillEl.classList.add("failed");
      fillEl.style.transform = `scaleX(${Math.max(0.08, pct / 100).toFixed(4)})`;
    } else if (task.status === "cancelled") {
      fillEl.classList.add("cancelled");
      fillEl.style.transform = `scaleX(${(pct / 100).toFixed(4)})`;
    }

    if (task.status === "failed" && task.error) {
      subLeftEl.className = "task-error-msg";
      subLeftEl.textContent = task.error;
      subLeftEl.title = task.error;
    } else {
      subLeftEl.className = "task-filename mono";
      subLeftEl.textContent = task.filename || task.domain || "";
      subLeftEl.title = task.filepath || task.filename || "";
    }

    telemetryEl.replaceChildren();
    if (task.status === "downloading") {
      telemetryEl.appendChild(createWaveEq());

      const pctSpan = document.createElement("span");
      pctSpan.className = "task-percent";
      pctSpan.textContent = `${pct.toFixed(1)}%`;

      const speedSpan = document.createElement("span");
      speedSpan.textContent = task.speed || "--";

      const etaSpan = document.createElement("span");
      etaSpan.textContent = `ETA ${task.eta || "--"}`;

      telemetryEl.append(pctSpan, speedSpan, etaSpan);
    } else {
      if (task.status === "fetching" || task.status === "processing") {
        telemetryEl.appendChild(createWaveEq());
      }
      const statusSpan = document.createElement("span");
      statusSpan.className = `task-status-label ${task.status}`;
      const labels = {
        queued: "Queued",
        fetching: "Resolving...",
        processing: "Finalizing...",
        completed: "Completed",
        cancelled: "Cancelled",
        failed: "Failed",
      };
      statusSpan.textContent = labels[task.status] || task.status;
      telemetryEl.appendChild(statusSpan);
    }

    const actionKey = `${task.status}::${Boolean(task.filepath)}`;
    if (actionsEl.dataset.actionKey !== actionKey) {
      actionsEl.dataset.actionKey = actionKey;
      actionsEl.replaceChildren();

      if (!isTerminalStatus(task.status)) {
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "task-btn icon-only cancel-hover danger";
        cancelBtn.title = "Cancel transfer";
        cancelBtn.setAttribute("aria-label", "Cancel transfer");
        cancelBtn.appendChild(createSvgIcon(["M18 6 6 18", "m6 6 12 12"]));
        cancelBtn.addEventListener("click", async () => {
          cancelBtn.disabled = true;
          try {
            const updated = await apiJson(`/api/cancel/${encodeURIComponent(task.task_id)}`, {
              method: "POST",
            });
            upsertTask(updated);
          } catch {
            cancelBtn.disabled = false;
          }
        });
        actionsEl.appendChild(cancelBtn);
      } else if (task.status === "completed") {
        if (isRemoteDevice) {
          const saveBtn = document.createElement("button");
          saveBtn.type = "button";
          saveBtn.className = "task-btn primary-mobile-save";
          saveBtn.title = "Save file directly to this device";
          saveBtn.appendChild(createSvgIcon(["M12 4v11", "m7 11 5 5 5-5", "M5 20h14"]));
          const saveTxt = document.createElement("span");
          saveTxt.textContent = "Save to Device";
          saveBtn.appendChild(saveTxt);
          saveBtn.addEventListener("click", () => {
            const dlLink = document.createElement("a");
            dlLink.href = `/api/fetch-file/${encodeURIComponent(task.task_id)}`;
            dlLink.download = task.filename || "";
            document.body.appendChild(dlLink);
            dlLink.click();
            dlLink.remove();
          });

          const dismissBtn = createDismissButton(task.task_id, card);
          actionsEl.append(saveBtn, dismissBtn);
        } else {
          const openBtn = document.createElement("button");
          openBtn.type = "button";
          openBtn.className = "task-btn";
          openBtn.title = "Open media file";
          openBtn.appendChild(createSvgIcon(["M7 5l12 7-12 7V5z"]));
          const openTxt = document.createElement("span");
          openTxt.textContent = "Open";
          openBtn.appendChild(openTxt);
          openBtn.addEventListener("click", () => {
            apiJson("/api/open-file", {
              method: "POST",
              body: JSON.stringify({ task_id: task.task_id, filepath: task.filepath }),
            }).catch((e) => showToast(e.message, "error"));
          });

          const revealBtn = document.createElement("button");
          revealBtn.type = "button";
          revealBtn.className = "task-btn";
          revealBtn.title = "Show in Windows Explorer";
          revealBtn.appendChild(
            createSvgIcon(["M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9l-2.5-2.1H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"])
          );
          const revTxt = document.createElement("span");
          revTxt.textContent = "Show in Folder";
          revealBtn.appendChild(revTxt);
          revealBtn.addEventListener("click", () => {
            apiJson("/api/reveal-file", {
              method: "POST",
              body: JSON.stringify({ task_id: task.task_id, filepath: task.filepath }),
            }).catch((e) => showToast(e.message, "error"));
          });

          const dismissBtn = createDismissButton(task.task_id, card);
          actionsEl.append(openBtn, revealBtn, dismissBtn);
        }
      } else {
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "task-btn";
        retryBtn.textContent = "Retry";
        retryBtn.addEventListener("click", async () => {
          try {
            const newTask = await apiJson("/api/download", {
              method: "POST",
              body: JSON.stringify({
                url: task.url,
                mode: task.mode,
                quality: task.quality,
                title: task.title,
                thumbnail: task.thumbnail,
                cookie_source: state.cookieSource,
                cookie_file: state.cookieFile || null,
                output_dir: state.outputDir || null,
              }),
            });
            upsertTask(newTask);
            subscribeToTask(newTask.task_id);
          } catch (e) {
            showToast(e.message, "error");
          }
        });

        const dismissBtn = createDismissButton(task.task_id, card);
        actionsEl.append(retryBtn, dismissBtn);
      }
    }
  }

  function createDismissButton(taskId, card) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "task-btn icon-only";
    btn.title = "Remove from list";
    btn.setAttribute("aria-label", "Remove from list");
    btn.appendChild(createSvgIcon(["M18 6 6 18", "m6 6 12 12"]));
    btn.addEventListener("click", async () => {
      closeEventSource(taskId);
      state.tasks.delete(taskId);
      card.remove();
      updateQueueChrome();
      await fetch(`/api/tasks/${encodeURIComponent(taskId)}`, { method: "DELETE" }).catch(() => {});
    });
    return btn;
  }

  function updateQueueChrome() {
    const total = state.tasks.size;
    els.queueCountBadge.textContent = String(total);
    els.queueEmpty.classList.toggle("hidden", total > 0);

    let hasFinished = false;
    for (const t of state.tasks.values()) {
      if (isTerminalStatus(t.status)) {
        hasFinished = true;
        break;
      }
    }
    els.clearCompletedBtn.classList.toggle("hidden", !hasFinished);
  }

  /* 3D Perspective Tilt + Spotlight Sheen on Inspector Card (Fine-pointer hover only) */
  function bindInspectorPhysics() {
    if (!supportsHover) return;
    const card = els.inspectorCard;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    card.addEventListener("pointermove", (e) => {
      if (e.pointerType !== "mouse") return;
      const rect = card.getBoundingClientRect();
      if (!rect.width || !rect.height) return;

      const x = (e.clientX - rect.left) / rect.width;
      const y = (e.clientY - rect.top) / rect.height;

      card.style.setProperty("--mx", `${(x * 100).toFixed(1)}%`);
      card.style.setProperty("--my", `${(y * 100).toFixed(1)}%`);
      card.style.setProperty("--spot-alpha", "1");

      if (!reduceMotion) {
        const rotateY = (x - 0.5) * 4.2;
        const rotateX = (0.5 - y) * 3.6;
        card.classList.add("tilting");
        card.style.transform = `perspective(1100px) rotateX(${rotateX.toFixed(2)}deg) rotateY(${rotateY.toFixed(2)}deg) translateZ(0)`;
      }
    });

    card.addEventListener("pointerleave", () => {
      card.classList.remove("tilting");
      card.style.setProperty("--spot-alpha", "0");
      card.style.transform = "perspective(1100px) rotateX(0deg) rotateY(0deg) translateZ(0)";
    });
  }

  /* Lightweight Pure-JS QR Code SVG Generator (Model 2, Byte Mode, Versions 1-4) */
  function generateQrSvg(text) {
    const bytes = Array.from(new TextEncoder().encode(text));
    // Versions 1-3 use EC Level M (ecBits=0b00), Version 4 uses EC Level L (ecBits=0b01)
    const SPECS = [
      { v: 1, size: 21, total: 16, ec: 10, ecBits: 0, align: [] },
      { v: 2, size: 25, total: 28, ec: 16, ecBits: 0, align: [6, 18] },
      { v: 3, size: 29, total: 44, ec: 26, ecBits: 0, align: [6, 22] },
      { v: 4, size: 33, total: 80, ec: 20, ecBits: 1, align: [6, 26] },
    ];
    const spec = SPECS.find((s) => bytes.length + 2 <= s.total) || SPECS[SPECS.length - 1];
    const n = spec.size;

    // GF(256) arithmetic (primitive 0x11d)
    const EXP = new Uint8Array(512);
    const LOG = new Uint8Array(256);
    let val = 1;
    for (let i = 0; i < 255; i++) {
      EXP[i] = val;
      LOG[val] = i;
      val = (val << 1) ^ (val & 0x80 ? 0x11d : 0);
    }
    for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
    const gfMul = (a, b) => (a === 0 || b === 0 ? 0 : EXP[LOG[a] + LOG[b]]);

    // Reed-Solomon generator polynomial
    let gen = [1];
    for (let i = 0; i < spec.ec; i++) {
      const next = new Array(gen.length + 1).fill(0);
      const factor = EXP[i];
      for (let j = 0; j < gen.length; j++) {
        next[j] ^= gen[j];
        next[j + 1] ^= gfMul(gen[j], factor);
      }
      gen = next;
    }

    // Encode byte-mode bitstream
    const bits = [];
    const pushBits = (v, len) => {
      for (let i = len - 1; i >= 0; i--) bits.push((v >> i) & 1);
    };
    pushBits(0b0100, 4); // Byte mode
    pushBits(bytes.length, 8);
    for (const b of bytes.slice(0, spec.total - 2)) pushBits(b, 8);
    const capBits = spec.total * 8;
    pushBits(0, Math.min(4, capBits - bits.length));
    while (bits.length % 8 !== 0) bits.push(0);
    const padBytes = [0xec, 0x11];
    let padIdx = 0;
    while (bits.length < capBits) {
      pushBits(padBytes[padIdx % 2], 8);
      padIdx++;
    }

    const dataCw = new Uint8Array(spec.total);
    for (let i = 0; i < spec.total; i++) {
      let byteVal = 0;
      for (let b = 0; b < 8; b++) byteVal = (byteVal << 1) | bits[i * 8 + b];
      dataCw[i] = byteVal;
    }

    // Compute RS EC codewords
    const rem = new Uint8Array(spec.total + spec.ec);
    rem.set(dataCw);
    for (let i = 0; i < spec.total; i++) {
      const coef = rem[i];
      if (coef !== 0) {
        for (let j = 0; j < gen.length; j++) {
          rem[i + j] ^= gfMul(gen[j], coef);
        }
      }
    }
    const allCw = new Uint8Array(spec.total + spec.ec);
    allCw.set(dataCw);
    allCw.set(rem.slice(spec.total), spec.total);

    // Initialize QR matrix (-1 = empty, 0 = light, 1 = dark)
    const mat = Array.from({ length: n }, () => new Int8Array(n).fill(-1));
    const fixed = Array.from({ length: n }, () => new Uint8Array(n));
    const setFixed = (r, c, v) => {
      if (r >= 0 && r < n && c >= 0 && c < n) {
        mat[r][c] = v ? 1 : 0;
        fixed[r][c] = 1;
      }
    };

    const drawFinder = (r0, c0) => {
      for (let r = -1; r <= 7; r++) {
        for (let c = -1; c <= 7; c++) {
          const inSquare = r >= 0 && r <= 6 && c >= 0 && c <= 6;
          const dark =
            inSquare &&
            (r === 0 || r === 6 || c === 0 || c === 6 || (r >= 2 && r <= 4 && c >= 2 && c <= 4));
          setFixed(r0 + r, c0 + c, dark ? 1 : 0);
        }
      }
    };
    drawFinder(0, 0);
    drawFinder(0, n - 7);
    drawFinder(n - 7, 0);

    for (let i = 8; i < n - 8; i++) {
      setFixed(6, i, i % 2 === 0 ? 1 : 0);
      setFixed(i, 6, i % 2 === 0 ? 1 : 0);
    }

    if (spec.align.length > 0) {
      for (const ar of spec.align) {
        for (const ac of spec.align) {
          if (fixed[ar][ac]) continue;
          for (let dr = -2; dr <= 2; dr++) {
            for (let dc = -2; dc <= 2; dc++) {
              const dark = Math.max(Math.abs(dr), Math.abs(dc)) !== 1;
              setFixed(ar + dr, ac + dc, dark ? 1 : 0);
            }
          }
        }
      }
    }

    // Reserve format info cells & dark module
    for (let i = 0; i < 9; i++) {
      if (!fixed[8][i]) setFixed(8, i, 0);
      if (!fixed[i][8]) setFixed(i, 8, 0);
    }
    for (let i = 0; i < 8; i++) {
      setFixed(8, n - 1 - i, 0);
      setFixed(n - 1 - i, 8, 0);
    }
    setFixed(n - 8, 8, 1);

    // Place data+EC bits with mask 0 ((r + c) % 2 === 0), then test masks 0..7
    const bitStream = [];
    for (const cw of allCw) {
      for (let b = 7; b >= 0; b--) bitStream.push((cw >> b) & 1);
    }

    const applyMask = (maskId) => {
      const m = mat.map((row) => Int8Array.from(row));
      let idx = 0;
      let up = true;
      for (let right = n - 1; right >= 1; right -= 2) {
        if (right === 6) right = 5;
        for (let step = 0; step < n; step++) {
          const r = up ? n - 1 - step : step;
          for (let dx = 0; dx < 2; dx++) {
            const c = right - dx;
            if (fixed[r][c]) continue;
            const rawBit = idx < bitStream.length ? bitStream[idx++] : 0;
            let invert = false;
            if (maskId === 0) invert = (r + c) % 2 === 0;
            else if (maskId === 1) invert = r % 2 === 0;
            else if (maskId === 2) invert = c % 3 === 0;
            else if (maskId === 3) invert = (r + c) % 3 === 0;
            else if (maskId === 4) invert = (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0;
            else if (maskId === 5) invert = ((r * c) % 2) + ((r * c) % 3) === 0;
            else if (maskId === 6) invert = (((r * c) % 2) + ((r * c) % 3)) % 2 === 0;
            else invert = (((r + c) % 2) + ((r * c) % 3)) % 2 === 0;
            m[r][c] = rawBit ^ (invert ? 1 : 0);
          }
        }
        up = !up;
      }

      // Compute 15-bit format info
      const fmtData = (spec.ecBits << 3) | maskId;
      let d = fmtData << 10;
      for (let i = 14; i >= 10; i--) {
        if ((d >> i) & 1) d ^= 0x537 << (i - 10);
      }
      const fmt = ((fmtData << 10) | d) ^ 0x5412;
      for (let i = 0; i < 6; i++) {
        const bit = (fmt >> i) & 1;
        m[8][i] = bit;
        m[n - 1 - i][8] = bit;
      }
      m[8][7] = (fmt >> 6) & 1;
      m[n - 7][8] = (fmt >> 6) & 1;
      m[8][8] = (fmt >> 7) & 1;
      m[8][n - 8] = (fmt >> 7) & 1;
      m[7][8] = (fmt >> 8) & 1;
      m[8][n - 7] = (fmt >> 8) & 1;
      for (let i = 9; i < 15; i++) {
        const bit = (fmt >> i) & 1;
        m[14 - i][8] = bit;
        m[8][n - 15 + i] = bit;
      }
      return m;
    };

    // Pick mask minimizing runs & balance
    let bestMat = null;
    let bestPen = Infinity;
    for (let mask = 0; mask < 8; mask++) {
      const m = applyMask(mask);
      let pen = 0;
      let darkCount = 0;
      for (let r = 0; r < n; r++) {
        let runR = 1;
        let runC = 1;
        for (let c = 0; c < n; c++) {
          if (m[r][c]) darkCount++;
          if (c > 0) {
            if (m[r][c] === m[r][c - 1]) runR++;
            else {
              if (runR >= 5) pen += runR - 2;
              runR = 1;
            }
            if (m[c][r] === m[c - 1][r]) runC++;
            else {
              if (runC >= 5) pen += runC - 2;
              runC = 1;
            }
          }
        }
        if (runR >= 5) pen += runR - 2;
        if (runC >= 5) pen += runC - 2;
      }
      const pct = (darkCount * 100) / (n * n);
      pen += Math.abs(Math.round((pct - 50) / 5)) * 10;
      if (pen < bestPen) {
        bestPen = pen;
        bestMat = m;
      }
    }

    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${n} ${n}`);
    svg.setAttribute("shape-rendering", "crispEdges");

    const paths = [];
    for (let r = 0; r < n; r++) {
      for (let c = 0; c < n; c++) {
        if (bestMat[r][c] === 1) {
          paths.push(`M${c},${r}h1v1h-1z`);
        }
      }
    }
    const pathEl = document.createElementNS(ns, "path");
    pathEl.setAttribute("d", paths.join(""));
    pathEl.setAttribute("fill", "#08080A");
    svg.appendChild(pathEl);
    return svg;
  }

  function setConnectPopoverOpen(open) {
    state.connectPopoverOpen = open;
    els.connectDeviceBtn.setAttribute("aria-expanded", String(open));
    els.connectPopoverMenu.setAttribute("aria-hidden", String(!open));
    els.connectPopoverMenu.classList.toggle("open", open);
    if (open && state.popoverOpen) {
      setPopoverOpen(false);
    }
  }

  async function toggleConnectPopover() {
    if (state.connectPopoverOpen) {
      setConnectPopoverOpen(false);
      return;
    }
    setConnectPopoverOpen(true);
    try {
      const info = await apiJson("/api/network-info");
      state.lanUrl = info.url;
      els.lanUrlText.textContent = info.url;
      els.lanUrlText.title = info.url;
      els.qrContainer.replaceChildren(generateQrSvg(info.url));
    } catch {
      els.lanUrlText.textContent = "Unavailable";
      showToast("Could not resolve local network IP", "error");
    }
  }

  async function copyLanUrl() {
    if (!state.lanUrl) return;
    try {
      await navigator.clipboard.writeText(state.lanUrl);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = state.lanUrl;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    const prev = els.copyLanUrlBtn.textContent;
    els.copyLanUrlBtn.textContent = "Copied!";
    showToast(`Copied ${state.lanUrl}`, "success", 2200);
    setTimeout(() => {
      els.copyLanUrlBtn.textContent = prev || "Copy URL";
    }, 1400);
  }

  /* Global Drag-and-Drop cookies.txt Import */
  async function uploadCookiesFile(file) {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".txt")) {
      showToast("Please drop a .txt Netscape cookies file.", "error");
      return;
    }

    try {
      const content = await file.text();
      const res = await apiJson("/api/upload-cookies", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content }),
      });

      state.managedCookies = res;
      state.cookieSource = "cookies.txt";
      state.cookieFile = res.path || "";
      localStorage.setItem(STORAGE_KEYS.cookieSource, "cookies.txt");
      localStorage.setItem(STORAGE_KEYS.cookieFile, state.cookieFile);
      syncCookieUi();

      showToast(`Imported ${res.cookie_count} cookies`, "success");
      if (isValidHttpUrl(els.urlInput.value)) {
        inspectCurrentUrl(true);
      }
    } catch (err) {
      showToast(err.message || "Failed to import cookies.txt", "error", 4200);
    }
  }

  function bindDragAndDrop() {
    window.addEventListener("dragenter", (e) => {
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types).includes("Files")) return;
      e.preventDefault();
      state.dragDepth += 1;
      els.dropOverlay.classList.remove("hidden");
    });

    window.addEventListener("dragover", (e) => {
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types).includes("Files")) return;
      e.preventDefault();
    });

    window.addEventListener("dragleave", (e) => {
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types).includes("Files")) return;
      e.preventDefault();
      state.dragDepth = Math.max(0, state.dragDepth - 1);
      if (state.dragDepth === 0) {
        els.dropOverlay.classList.add("hidden");
      }
    });

    window.addEventListener("drop", async (e) => {
      e.preventDefault();
      state.dragDepth = 0;
      els.dropOverlay.classList.add("hidden");
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length > 0) {
        await uploadCookiesFile(files[0]);
      }
    });
  }

  async function pickCookiesViaDialog() {
    setPopoverOpen(false);
    try {
      const picked = await apiJson("/api/select-cookies-file", { method: "POST" });
      if (picked.selected && picked.cookie_file) {
        state.cookieSource = "cookies.txt";
        state.cookieFile = picked.cookie_file;
        state.managedCookies = picked.managed_cookies || state.managedCookies;
        localStorage.setItem(STORAGE_KEYS.cookieSource, "cookies.txt");
        localStorage.setItem(STORAGE_KEYS.cookieFile, state.cookieFile);
        syncCookieUi();
        const count = state.managedCookies?.cookie_count || 0;
        showToast(`Loaded cookies.txt (${count} cookies)`, "success");
        if (isValidHttpUrl(els.urlInput.value)) {
          inspectCurrentUrl(true);
        }
      }
    } catch (err) {
      showToast(err.message || "Failed to load cookies.txt", "error");
    }
  }

  function bindEvents() {
    bindInspectorPhysics();
    bindDragAndDrop();

    window.addEventListener("resize", updateModeSlider);

    // Keyboard shortcuts: Ctrl+K focuses command dock, Escape closes popovers
    window.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        els.urlInput.focus();
        els.urlInput.select();
      } else if (e.key === "Escape") {
        if (state.popoverOpen) setPopoverOpen(false);
        if (state.connectPopoverOpen) setConnectPopoverOpen(false);
      }
    });

    // Mobile / Tablet QR Popover interactions
    els.connectDeviceBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleConnectPopover();
    });

    els.copyLanUrlBtn.addEventListener("click", copyLanUrl);

    // Cookie Popover interactions
    els.cookieTriggerBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (state.connectPopoverOpen) setConnectPopoverOpen(false);
      setPopoverOpen(!state.popoverOpen);
    });

    document.addEventListener("click", (e) => {
      if (state.popoverOpen && !els.cookiePopoverAnchor.contains(e.target)) {
        setPopoverOpen(false);
      }
      if (state.connectPopoverOpen && !els.connectPopoverAnchor.contains(e.target)) {
        setConnectPopoverOpen(false);
      }
    });

    els.cookiePopoverMenu.querySelectorAll(".popover-item").forEach((item) => {
      item.addEventListener("click", async () => {
        const chosen = item.dataset.cookie || "none";
        state.cookieSource = chosen;
        localStorage.setItem(STORAGE_KEYS.cookieSource, chosen);
        syncCookieUi();
        setPopoverOpen(false);

        if (chosen === "cookies.txt" && !(state.managedCookies && state.managedCookies.exists) && !state.cookieFile) {
          await pickCookiesViaDialog();
        } else if (isValidHttpUrl(els.urlInput.value)) {
          inspectCurrentUrl(true);
        }
      });
    });

    els.popoverPickFileBtn.addEventListener("click", pickCookiesViaDialog);

    // Output Folder Pill with ripple
    els.outputFolderBtn.addEventListener("click", async (e) => {
      spawnRipple(els.outputFolderBtn, e);
      try {
        const res = await apiJson("/api/select-folder", { method: "POST" });
        if (res.output_dir) {
          updateFolderDisplay(res.output_dir);
          if (res.selected) {
            showToast(`Output: ${formatFolderDisplay(res.output_dir)}`, "success", 2400);
          }
        }
      } catch (err) {
        showToast(err.message || "Failed to open folder picker.", "error");
      }
    });

    // Thumbnail load + adaptive ambient glow
    els.inspectorThumb.addEventListener("load", () => {
      if (els.inspectorThumb.naturalWidth > 0) {
        extractAdaptiveGlow(els.inspectorThumb);
      }
    });

    els.inspectorThumb.addEventListener("error", () => {
      els.inspectorThumb.classList.add("hidden");
      els.inspectorThumbFallback.classList.remove("hidden");
      clearAdaptiveGlow();
    });

    // URL input & morphing Paste/Clear dock button
    els.urlInput.addEventListener("input", () => {
      syncDockState();
      clearTimeout(state.inspectTimer);
      const val = els.urlInput.value.trim();
      if (!val) {
        inspectCurrentUrl(false);
        return;
      }
      state.inspectTimer = setTimeout(() => {
        inspectCurrentUrl(false);
      }, 400);
    });

    els.urlInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        clearTimeout(state.inspectTimer);
        inspectCurrentUrl(true);
      }
    });

    els.dockActionBtn.addEventListener("click", async () => {
      if (els.dockActionBtn.dataset.state === "clear") {
        clearTimeout(state.inspectTimer);
        if (state.inspectAbort) state.inspectAbort.abort();
        els.urlInput.value = "";
        syncDockState();
        inspectCurrentUrl(false);
        els.urlInput.focus();
        return;
      }

      try {
        const text = await navigator.clipboard.readText();
        if (text && text.trim()) {
          els.urlInput.value = text.trim();
          syncDockState();
          clearTimeout(state.inspectTimer);
          showToast("URL pasted from clipboard", "info", 1700);
          inspectCurrentUrl(true);
        } else {
          showToast("Clipboard is empty", "info", 1700);
        }
      } catch {
        els.urlInput.focus();
        showToast("Press Ctrl+V inside the command bar", "info");
      }
    });

    // Shared-layout mode switches
    els.modeVideoBtn.addEventListener("click", () => {
      if (els.modeVideoBtn.disabled || state.mode === "video") return;
      state.mode = "video";
      renderInspector(true);
    });

    els.modeAudioBtn.addEventListener("click", () => {
      if (state.mode === "audio") return;
      state.mode = "audio";
      renderInspector(true);
    });

    els.downloadBtn.addEventListener("click", triggerDownload);

    els.clearCompletedBtn.addEventListener("click", async () => {
      const toRemove = [];
      for (const [id, t] of state.tasks.entries()) {
        if (isTerminalStatus(t.status)) {
          toRemove.push(id);
        }
      }
      for (const id of toRemove) {
        closeEventSource(id);
        state.tasks.delete(id);
        const card = els.queueList.querySelector(`[data-task-id="${CSS.escape(id)}"]`);
        if (card) card.remove();
        fetch(`/api/tasks/${encodeURIComponent(id)}`, { method: "DELETE" }).catch(() => {});
      }
      updateQueueChrome();
    });
  }

  function init() {
    if (isRemoteDevice) {
      els.outputFolderBtn.classList.add("hidden");
      els.connectPopoverAnchor.classList.add("hidden");
    }
    syncCookieUi();
    syncDockState();
    bindEvents();
    loadHealthAndSyncPreferences();
    refreshTasksSnapshot();
  }

  init();
})();
