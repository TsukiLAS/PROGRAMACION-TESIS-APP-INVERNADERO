/* ==========================================================================
   E.D.E.N. / EVA — Lógica Frontend HMI 100 % Offline (Zero CDN)
   ========================================================================== */

(() => {
  "use strict";

  // ------------------------------------------------------------------------
  // Estado Global
  // ------------------------------------------------------------------------
  const state = {
    token: null,
    user: null,
    lang: "es",
    muted: false,
    pedagogicalMode: "primaria",
    settings: null,
    pots: [],
    encarta: {},
    telemetry: null,
    connected: false,
    alerts: [],
    selectedPotId: null,
    pendingPinPotId: null,
    ws: null,
    wsReconnectTimer: null,
    energyWh: 0,
    lastPowerTs: null,
    profTimerInterval: null,
    profStartMs: null,
    evaState: "idle", // idle | listening | thinking | speaking
    micRecording: false,
    micMode: null, // "click" | "hold"
    mediaStream: null,
    audioCtx: null,
    scriptNode: null,
    pcmChunks: [],
    currentAudio: null,
  };

  // ------------------------------------------------------------------------
  // Diccionario bilingüe ES / EN
  // ------------------------------------------------------------------------
  const I18N = {
    es: {
      brand_sub: "Entorno Didáctico de Experimentación Natural",
      btn_admin: "Admin",
      btn_logout: "Salir",
      stop_label: "(Parada de Emergencia)",
      login_subtitle: "Invernadero Mecatrónico Educativo (100 % Offline)",
      label_username: "Usuario",
      label_password: "Contraseña",
      btn_login: "Ingresar al Invernadero",
      dashboard_title: "Matriz de Cultivo 2×2",
      btn_back: "← Volver",
      sensors_live: "Telemetría Real de la Maceta",
      soil_moisture: "Humedad Sustrato",
      soil_temp: "Temp. Radicular (DS18B20)",
      air_climate: "Ambiente (BME280)",
      flow_sensor: "Caudal YF-S201",
      water_vol_label: "Volumen (mL)",
      btn_water_now: "Regar Maceta",
      tank_blocked: "0 % agua - Rellenar tanque",
      cartesian_title: "Control Cartesiano Libre (XYZ)",
      btn_move_xyz: "Mover Cabezal",
      schedules_title: "Rutinas Horarias de Riego",
      btn_add_schedule: "Agregar",
      history_title: "Historial Diario de Humedad",
      compare_title: "Comparativa de las 4 Macetas",
      admin_panel_title: "Panel Docente / Administrador",
      tab_general: "General & Usuarios",
      tab_pots: "Macetas & Calibración",
      tab_hardware: "Hardware & INA219",
      tab_logs: "Logs",
      tab_thesis: "Validación de Tesis",
      eva_subtitle: "Asistente Colibrí Offline",
      eva_welcome: "¡Hola! Soy EVA. Pregúntame cómo están tus plantas.",
      q_status: "¿Cómo están mis macetas?",
      q_water: "¿Cuál necesita riego?",
      q_climate: "¿Clima actual?",
      eva_placeholder: "Escribe a EVA...",
      btn_send: "Enviar",
      pin_prompt: "Ingresa el PIN de 4 dígitos de tu equipo",
      btn_cancel: "Cancelar",
      btn_enter: "Entrar",
      state_optima: "Óptima",
      state_sedienta: "Sedienta",
      state_saturada: "Saturada",
      state_desconectada: "Desconectada",
      mode_primaria: "Modo Primaria",
      mode_secundaria: "Modo Secundaria",
    },
    en: {
      brand_sub: "Educational Natural Experimentation Environment",
      btn_admin: "Admin",
      btn_logout: "Logout",
      stop_label: "(Emergency Stop)",
      login_subtitle: "Educational Mechatronic Greenhouse (100 % Offline)",
      label_username: "Username",
      label_password: "Password",
      btn_login: "Enter Greenhouse",
      dashboard_title: "2×2 Plant Matrix",
      btn_back: "← Back",
      sensors_live: "Live Pot Telemetry",
      soil_moisture: "Soil Moisture",
      soil_temp: "Root Temp (DS18B20)",
      air_climate: "Air (BME280)",
      flow_sensor: "Flow YF-S201",
      water_vol_label: "Volume (mL)",
      btn_water_now: "Water Pot",
      tank_blocked: "0 % water - Refill tank",
      cartesian_title: "Free Cartesian Control (XYZ)",
      btn_move_xyz: "Move Head",
      schedules_title: "Watering Schedules",
      btn_add_schedule: "Add",
      history_title: "Daily Moisture History",
      compare_title: "4-Pot Comparison",
      admin_panel_title: "Teacher / Admin Panel",
      tab_general: "General & Users",
      tab_pots: "Pots & Calibration",
      tab_hardware: "Hardware & INA219",
      tab_logs: "Logs",
      tab_thesis: "Thesis Validation",
      eva_subtitle: "Offline Hummingbird Assistant",
      eva_welcome: "Hi! I am EVA. Ask me how your plants are doing.",
      q_status: "How are my pots?",
      q_water: "Which pot needs water?",
      q_climate: "Current climate?",
      eva_placeholder: "Write to EVA...",
      btn_send: "Send",
      pin_prompt: "Enter your team's 4-digit PIN",
      btn_cancel: "Cancel",
      btn_enter: "Enter",
      state_optima: "Optimal",
      state_sedienta: "Thirsty",
      state_saturada: "Saturated",
      state_desconectada: "Disconnected",
      mode_primaria: "Elementary Mode",
      mode_secundaria: "High School Mode",
    },
  };

  function t(key) {
    return (I18N[state.lang] && I18N[state.lang][key]) || I18N.es[key] || key;
  }

  function applyTranslations() {
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const k = el.getAttribute("data-i18n");
      if (k) el.textContent = t(k);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      const k = el.getAttribute("data-i18n-placeholder");
      if (k) el.setAttribute("placeholder", t(k));
    });
    document.getElementById("btn-lang-toggle").textContent = state.lang.toUpperCase();
    const modePill = document.getElementById("detail-mode-pill");
    if (modePill) {
      modePill.textContent =
        state.pedagogicalMode === "secundaria" ? t("mode_secundaria") : t("mode_primaria");
    }
  }

  // ------------------------------------------------------------------------
  // Fallbacks SVG Offline (cuando faltan archivos .webp locales)
  // ------------------------------------------------------------------------
  function makePlantFallbackSvg(plantState) {
    const leafColor =
      plantState === "sedienta"
        ? "#D97706"
        : plantState === "saturada"
        ? "#0288D1"
        : plantState === "desconectada"
        ? "#94A3B8"
        : "#2E7D32";
    const svg =
      `<svg viewBox="0 0 120 120" width="112" height="112">` +
      `<path d="M36 78 L84 78 L76 108 L44 108 Z" fill="#C66B3D" stroke="#8D4925" stroke-width="3"/>` +
      `<rect x="32" y="72" width="56" height="9" rx="4" fill="#D97B48" stroke="#8D4925" stroke-width="2.5"/>` +
      `<path d="M60 72 L60 38" stroke="#1B5E20" stroke-width="4" stroke-linecap="round"/>` +
      `<path d="M60 52 C42 48, 34 32, 42 22 C56 26, 62 38, 60 52 Z" fill="${leafColor}"/>` +
      `<path d="M60 46 C78 42, 86 26, 78 16 C64 20, 58 32, 60 46 Z" fill="${leafColor}"/>` +
      `</svg>`;
    return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;
  }

  function makeEvaFallbackSvg(wingUp) {
    const wingY = wingUp ? "20" : "44";
    const svg =
      `<svg viewBox="0 0 80 80" width="66" height="66">` +
      `<ellipse cx="42" cy="46" rx="16" ry="13" fill="#0288D1"/>` +
      `<circle cx="53" cy="34" r="9" fill="#2E7D32"/>` +
      `<path d="M61 33 L75 36 L61 39 Z" fill="#E65100"/>` +
      `<circle cx="55" cy="32" r="2" fill="#FFFFFF"/>` +
      `<path d="M38 40 L16 ${wingY} L28 48 Z" fill="#4CAF50"/>` +
      `<path d="M28 52 L10 64 L22 66 Z" fill="#0277BD"/>` +
      `</svg>`;
    return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;
  }

  function makeFlameSvg(streakColor) {
    const colorMap = {
      sin_racha: "#CBD5E1",
      gris: "#64748B",
      naranja: "#F97316",
      rojo: "#DC2626",
      morado: "#9333EA",
      azul: "#0288D1",
    };
    const fill = colorMap[streakColor] || colorMap.sin_racha;
    return (
      `<svg width="18" height="18" viewBox="0 0 24 24" fill="${fill}">` +
      `<path d="M12 2C12 2 7 7.5 7 12.5C7 15.8 9.2 18.5 12 19.5C14.8 18.5 17 15.8 17 12.5C17 10.5 16 8.5 14.5 7C14.5 7 14.2 9.5 12.8 10.2C13.2 7.5 12 2 12 2Z"/>` +
      `</svg>`
    );
  }

  function attachEvaFallbacks() {
    const up = document.getElementById("eva-img-up");
    const down = document.getElementById("eva-img-down");
    if (up) {
      up.onerror = () => {
        up.onerror = null;
        up.src = makeEvaFallbackSvg(true);
      };
    }
    if (down) {
      down.onerror = () => {
        down.onerror = null;
        down.src = makeEvaFallbackSvg(false);
      };
    }
  }

  function setEvaVisualState(mode) {
    state.evaState = mode;
    const up = document.getElementById("eva-img-up");
    const down = document.getElementById("eva-img-down");
    if (!up || !down) return;
    const fileMap = {
      idle: ["/assets/eva/eva_alas_arriba.webp", "/assets/eva/eva_alas_abajo.webp"],
      listening: ["/assets/eva/eva_escuchando.webp", "/assets/eva/eva_alas_abajo.webp"],
      thinking: ["/assets/eva/eva_pensando.webp", "/assets/eva/eva_alas_arriba.webp"],
      speaking: ["/assets/eva/eva_hablando_1.webp", "/assets/eva/eva_alas_abajo.webp"],
    };
    const [src1, src2] = fileMap[mode] || fileMap.idle;
    up.onerror = () => {
      up.onerror = null;
      up.src = makeEvaFallbackSvg(true);
    };
    down.onerror = () => {
      down.onerror = null;
      down.src = makeEvaFallbackSvg(false);
    };
    up.src = src1;
    down.src = src2;
  }

  // ------------------------------------------------------------------------
  // Helper Fetch API con Token RBAC
  // ------------------------------------------------------------------------
  async function apiFetch(path, options = {}) {
    const headers = Object.assign(
      { "Content-Type": "application/json" },
      options.headers || {}
    );
    if (state.token) {
      headers["X-Session-Token"] = state.token;
    }
    const resp = await fetch(path, Object.assign({}, options, { headers }));
    let data = null;
    try {
      data = await resp.json();
    } catch (_) {
      data = null;
    }
    if (!resp.ok) {
      if (resp.status === 401 && state.token) {
        handleSessionExpired();
      }
      const detail = (data && data.detail) || `HTTP ${resp.status}`;
      throw new Error(detail);
    }
    return data;
  }

  function handleSessionExpired() {
    state.token = null;
    state.user = null;
    showView("login");
  }

  // ------------------------------------------------------------------------
  // Navegación de Vistas
  // ------------------------------------------------------------------------
  function showView(name) {
    ["view-login", "view-dashboard", "view-pot-detail", "view-admin"].forEach((id) => {
      document.getElementById(id).classList.add("hidden");
    });
    const sessionBar = document.getElementById("session-controls");
    const evaWidget = document.getElementById("eva-widget");

    if (name === "login") {
      document.getElementById("view-login").classList.remove("hidden");
      sessionBar.classList.add("hidden");
      evaWidget.classList.add("hidden");
      return;
    }

    sessionBar.classList.remove("hidden");
    evaWidget.classList.remove("hidden");

    if (name === "dashboard") {
      document.getElementById("view-dashboard").classList.remove("hidden");
    } else if (name === "pot-detail") {
      document.getElementById("view-pot-detail").classList.remove("hidden");
    } else if (name === "admin") {
      document.getElementById("view-admin").classList.remove("hidden");
    }
  }

  // ------------------------------------------------------------------------
  // Fondo Dinámico & WebSocket 1 Hz
  // ------------------------------------------------------------------------
  function applyTimeOfDay(tod) {
    document.body.classList.remove("tod-manana", "tod-mediodia", "tod-noche");
    if (tod === "manana" || tod === "mediodia" || tod === "noche") {
      document.body.classList.add(`tod-${tod}`);
    } else {
      const h = new Date().getHours();
      const auto = h >= 6 && h <= 11 ? "manana" : h >= 12 && h <= 17 ? "mediodia" : "noche";
      document.body.classList.add(`tod-${auto}`);
    }
  }

  function updateEvaGreetingByClock() {
    const bubble = document.getElementById("eva-bubble");
    if (!bubble) return;
    if (state.alerts.includes("TANK_EMPTY")) {
      bubble.textContent = "⚠️ 0 % agua - Rellenar tanque";
      return;
    }
    const h = new Date().getHours();
    if (state.lang === "en") {
      bubble.textContent =
        h < 12 ? "Good morning! ☀️" : h < 18 ? "Happy afternoon! 🌿" : "Good evening! 🌙";
    } else {
      bubble.textContent =
        h < 12 ? "¡Buenos días! ¿Vemos las plantas? ☀️" : h < 18 ? "¡Buenas tardes! Todo en orden 🌿" : "¡Buenas noches! Cuidando el invernadero 🌙";
    }
  }

  function connectWebSocket() {
    if (state.ws && state.ws.readyState <= 1) return;
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws/telemetry`;
    const ws = new WebSocket(wsUrl);
    state.ws = ws;

    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        state.connected = Boolean(msg.connected);
        state.telemetry = msg.telemetry || null;
        state.alerts = Array.isArray(msg.alerts) ? msg.alerts : [];
        applyTimeOfDay(msg.time_of_day);
        updateTopbarTelemetry();
        updateClimateAndAlerts();
        if (state.token) {
          renderPotsGrid();
          if (state.selectedPotId) updatePotDetailLive();
          if (!document.getElementById("view-admin").classList.contains("hidden")) {
            updateIna219Panel();
          }
        }
        updateEvaGreetingByClock();
      } catch (_) {
        // Ignorar paquetes malformados
      }
    };

    ws.onclose = () => {
      state.connected = false;
      updateTopbarTelemetry();
      if (state.wsReconnectTimer) clearTimeout(state.wsReconnectTimer);
      state.wsReconnectTimer = setTimeout(connectWebSocket, 3000);
    };
  }

  function updateTopbarTelemetry() {
    const pill = document.getElementById("usb-status-pill");
    const txt = document.getElementById("usb-status-text");
    if (state.connected) {
      pill.classList.remove("disconnected");
      pill.classList.add("connected");
      txt.textContent = "CONNECTED";
    } else {
      pill.classList.remove("connected");
      pill.classList.add("disconnected");
      txt.textContent = "DISCONNECTED";
    }
  }

  function updateClimateAndAlerts() {
    const tel = state.telemetry;
    document.getElementById("bme-temp").textContent = tel ? `${Number(tel.temp_c).toFixed(1)} °C` : "-- °C";
    document.getElementById("bme-hum").textContent = tel ? `${Number(tel.hum_rel_pct).toFixed(1)} % HR` : "-- % HR";
    document.getElementById("bme-press").textContent =
      tel && tel.press_hpa != null ? `${Number(tel.press_hpa).toFixed(1)} hPa` : "-- hPa";
    document.getElementById("ina-summary").textContent = tel ? `${Number(tel.potencia_w).toFixed(2)} W` : "-- W";

    if (tel) {
      const now = Date.now();
      if (state.lastPowerTs !== null) {
        const dtHours = (now - state.lastPowerTs) / 3600000;
        state.energyWh += Number(tel.potencia_w) * dtHours;
      }
      state.lastPowerTs = now;
    }

    const tankBanner = document.getElementById("tank-alert-banner");
    if (state.alerts.includes("TANK_EMPTY")) {
      tankBanner.classList.remove("hidden");
    } else {
      tankBanner.classList.add("hidden");
    }
  }

  // ------------------------------------------------------------------------
  // Tablero 4 Macetas
  // ------------------------------------------------------------------------
  function computePotState(pot) {
    if (!state.connected || !state.telemetry) return "desconectada";
    const hum = Number(state.telemetry[`hum_m${pot.pot_id}`]);
    const sp = state.encarta[pot.species_id];
    const minH = sp ? Number(sp.ideal_ranges.soil_moisture_min_pct) : 50;
    const maxH = sp ? Number(sp.ideal_ranges.soil_moisture_max_pct) : 75;
    if (hum < minH) return "sedienta";
    if (hum > maxH) return "saturada";
    return "optima";
  }

  function renderPotsGrid() {
    const grid = document.getElementById("pots-grid");
    if (!grid || !state.pots.length) return;
    grid.innerHTML = "";

    state.pots.forEach((pot) => {
      const pState = computePotState(pot);
      const sp = state.encarta[pot.species_id];
      const commonName = sp ? sp.common_name : pot.species_id;
      const imgPath = `/assets/plants/${pot.species_id}_${pState}.webp`;

      const card = document.createElement("div");
      card.className = "card pot-card";
      card.innerHTML = `
        <div class="pot-card-header">
          <span class="pot-badge">${pot.name}</span>
          <span class="streak-badge streak-${pot.streak_color}">
            ${makeFlameSvg(pot.streak_color)}
            <span>${pot.streak_days} d</span>
          </span>
        </div>
        <div class="plant-visual">
          <img src="${imgPath}" alt="${commonName}">
        </div>
        <h3>${commonName}</h3>
        <span class="pot-state-pill state-${pState}">${t("state_" + pState)}</span>
      `;
      const imgEl = card.querySelector("img");
      imgEl.onerror = () => {
        imgEl.onerror = null;
        imgEl.src = makePlantFallbackSvg(pState);
      };
      card.addEventListener("click", () => onPotCardClick(pot.pot_id));
      grid.appendChild(card);
    });
  }

  async function onPotCardClick(potId) {
    if (state.user && state.user.role === "admin") {
      await openPotDetail(potId);
      return;
    }
    if (state.user && state.user.role === "team" && Number(state.user.pot_id) === Number(potId)) {
      await openPotDetail(potId);
      return;
    }
    // Solicitar PIN de 4 dígitos
    state.pendingPinPotId = potId;
    document.getElementById("pin-modal-title").textContent = `Maceta ${potId} — PIN`;
    document.getElementById("pin-modal-input").value = "";
    document.getElementById("pin-modal-error").classList.add("hidden");
    document.getElementById("pin-modal").classList.remove("hidden");
    document.getElementById("pin-modal-input").focus();
  }

  // ------------------------------------------------------------------------
  // Vista Detallada de Maceta (Primaria / Secundaria)
  // ------------------------------------------------------------------------
  async function openPotDetail(potId) {
    state.selectedPotId = potId;
    const pot = state.pots.find((p) => p.pot_id === potId);
    if (!pot) return;

    document.getElementById("detail-pot-title").textContent = `${pot.name}`;
    const streakEl = document.getElementById("detail-streak-badge");
    streakEl.className = `streak-badge streak-${pot.streak_color}`;
    streakEl.innerHTML = `${makeFlameSvg(pot.streak_color)} <span>${pot.streak_days} días</span>`;

    const isSec = state.pedagogicalMode === "secundaria" || (state.user && state.user.role === "admin");
    document.getElementById("secundaria-water-input-wrap").classList.toggle("hidden", !isSec);
    document.getElementById("secundaria-cartesian-card").classList.toggle(
      "hidden",
      !(isSec || (state.settings && state.settings.primaria_allow_cartesian))
    );
    document.getElementById("secundaria-schedules-card").classList.toggle("hidden", !isSec);
    document.getElementById("secundaria-compare-card").classList.toggle("hidden", !isSec);

    renderEncartaForPot(pot);
    updatePotDetailLive();
    showView("pot-detail");

    try {
      const hist = await apiFetch(`/api/pots/${potId}/history?days=7`);
      drawLineChart("pot-history-canvas", hist, [`hum_m${potId}_avg`], ["#2E7D32"]);
    } catch (_) {}

    if (isSec) {
      await loadPotSchedules(potId);
      try {
        const comp = await apiFetch("/api/pots/compare/history?days=7");
        drawLineChart(
          "compare-pots-canvas",
          comp,
          ["hum_m1_avg", "hum_m2_avg", "hum_m3_avg", "hum_m4_avg"],
          ["#2E7D32", "#0288D1", "#E65100", "#7B1FA2"]
        );
      } catch (_) {}
    }
  }

  function renderEncartaForPot(pot) {
    const sp = state.encarta[pot.species_id];
    if (!sp) return;
    document.getElementById("encarta-title").textContent = sp.common_name;
    document.getElementById("encarta-sci").textContent = sp.scientific_name;
    const body = document.getElementById("encarta-body");

    if (state.pedagogicalMode === "primaria" && sp.primaria) {
      body.className = "encarta-primaria";
      body.innerHTML = `
        <p>${sp.primaria.summary}</p>
        <p style="margin-top:8px;"><strong>🌱 Cuidado:</strong> ${sp.primaria.care_tip}</p>
        <div class="did-you-know-box">${sp.primaria.did_you_know}</div>
      `;
    } else if (sp.secundaria) {
      body.className = "encarta-secundaria";
      body.innerHTML = `
        <p><strong>Resumen Botánico:</strong> ${sp.secundaria.botanical_summary}</p>
        <p><strong>Protocolo de Riego:</strong> ${sp.secundaria.watering_protocol}</p>
        <p><strong>Notas de Cultivo:</strong> ${sp.secundaria.care_notes}</p>
        <p><strong>Déficit:</strong> ${sp.secundaria.deficit_signs}</p>
        <p><strong>Exceso:</strong> ${sp.secundaria.excess_signs}</p>
      `;
    }
  }

  function updatePotDetailLive() {
    const pid = state.selectedPotId;
    if (!pid) return;
    const tel = state.telemetry;
    document.getElementById("detail-hum-val").textContent = tel ? `${Number(tel[`hum_m${pid}`]).toFixed(1)} %` : "-- %";
    document.getElementById("detail-temp-val").textContent = tel ? `${Number(tel[`temp_m${pid}`]).toFixed(1)} °C` : "-- °C";
    document.getElementById("detail-air-val").textContent = tel ? `${Number(tel.temp_c).toFixed(1)} °C` : "-- °C";
    document.getElementById("detail-flow-val").textContent = tel ? `${Number(tel.flujo_ml).toFixed(1)} mL` : "-- mL";
    if (tel) {
      document.getElementById("cartesian-pos-label").textContent =
        `Posición actual: X=${Number(tel.pos_x).toFixed(1)}, Y=${Number(tel.pos_y).toFixed(1)}, Z=${Number(tel.pos_z).toFixed(1)} mm`;
    }

    const btnWater = document.getElementById("btn-detail-water");
    if (state.alerts.includes("TANK_EMPTY")) {
      btnWater.classList.add("btn-tank-blocked");
      btnWater.disabled = true;
      btnWater.textContent = `🚨 ${t("tank_blocked")}`;
    } else {
      btnWater.classList.remove("btn-tank-blocked");
      btnWater.disabled = false;
      btnWater.innerHTML = `💧 <span>${t("btn_water_now")}</span>`;
    }
  }

  function drawLineChart(canvasId, rows, keys, colors) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    if (!rows || !rows.length) {
      ctx.fillStyle = "#64748B";
      ctx.font = "14px Nunito, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("Sin datos diarios registrados aún", w / 2, h / 2);
      return;
    }

    const pad = 34;
    ctx.strokeStyle = "#CBD5E1";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad, 15);
    ctx.lineTo(pad, h - pad);
    ctx.lineTo(w - 15, h - pad);
    ctx.stroke();

    keys.forEach((key, kIdx) => {
      const vals = rows.map((r) => Number(r[key])).filter((v) => !Number.isNaN(v));
      if (!vals.length) return;
      ctx.strokeStyle = colors[kIdx % colors.length];
      ctx.lineWidth = 2.5;
      ctx.beginPath();
      vals.forEach((val, idx) => {
        const x = pad + (idx / Math.max(1, vals.length - 1)) * (w - pad - 20);
        const y = h - pad - (Math.max(0, Math.min(100, val)) / 100) * (h - pad - 20);
        if (idx === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    });
  }

  async function loadPotSchedules(potId) {
    const ul = document.getElementById("pot-schedules-list");
    ul.innerHTML = "";
    try {
      const list = await apiFetch("/api/schedules");
      list
        .filter((s) => Number(s.pot_id) === Number(potId))
        .forEach((s) => {
          const li = document.createElement("li");
          li.style.cssText = "display:flex;justify-content:space-between;align-items:center;padding:6px 10px;background:#F8FAFC;border-radius:8px;border:1px solid #E2E8F0;";
          li.innerHTML = `<span>⏰ ${s.time_hhmm} — <strong>${s.volume_ml} mL</strong></span>`;
          const del = document.createElement("button");
          del.className = "btn";
          del.textContent = "✕";
          del.onclick = async () => {
            await apiFetch(`/api/schedules/${s.id}`, { method: "DELETE" });
            await loadPotSchedules(potId);
          };
          li.appendChild(del);
          ul.appendChild(li);
        });
    } catch (_) {}
  }

  // ------------------------------------------------------------------------
  // Asistente EVA (Chat + TTS Piper + Micrófono Dual WAV PCM)
  // ------------------------------------------------------------------------
  function appendEvaMessage(text, isUser) {
    const box = document.getElementById("eva-chat-messages");
    const div = document.createElement("div");
    div.className = isUser ? "msg-user" : "msg-eva";
    div.textContent = text;
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
  }

  function playBase64Audio(b64) {
    if (state.muted || !b64) return;
    if (state.currentAudio) {
      state.currentAudio.pause();
      state.currentAudio = null;
    }
    const audio = new Audio(`data:audio/wav;base64,${b64}`);
    state.currentAudio = audio;
    setEvaVisualState("speaking");
    audio.onended = () => setEvaVisualState("idle");
    audio.onerror = () => setEvaVisualState("idle");
    audio.play().catch(() => setEvaVisualState("idle"));
  }

  async function sendEvaQuery({ text = null, audioBase64 = null }) {
    if (text) appendEvaMessage(text, true);
    setEvaVisualState("thinking");
    const rate = Number(document.getElementById("eva-rate-range").value || 1.0);
    try {
      const resp = await apiFetch("/api/ai/chat", {
        method: "POST",
        body: JSON.stringify({
          text,
          audio_base64: audioBase64,
          mode: state.pedagogicalMode,
          lang: state.lang,
          synthesize_audio: !state.muted,
          speech_rate: rate,
        }),
      });
      if (resp.transcripcion && !text) {
        appendEvaMessage(`🎤 "${resp.transcripcion}"`, true);
      }
      appendEvaMessage(resp.respuesta_texto, false);
      if (resp.audio_base64) {
        playBase64Audio(resp.audio_base64);
      } else {
        setEvaVisualState("idle");
      }
    } catch (err) {
      appendEvaMessage(`⚠️ ${err.message}`, false);
      setEvaVisualState("idle");
    }
  }

  function encodeWav16k(float32Samples, sampleRate) {
    const ratio = sampleRate / 16000;
    const newLen = Math.max(1, Math.floor(float32Samples.length / ratio));
    const buf = new ArrayBuffer(44 + newLen * 2);
    const view = new DataView(buf);
    const writeStr = (offset, str) => {
      for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + newLen * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, 16000, true);
    view.setUint32(28, 32000, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, newLen * 2, true);

    let offset = 44;
    for (let i = 0; i < newLen; i++) {
      const s = Math.max(-1, Math.min(1, float32Samples[Math.floor(i * ratio)] || 0));
      view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
      offset += 2;
    }
    const bytes = new Uint8Array(buf);
    let bin = "";
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin);
  }

  async function startMicCapture(mode) {
    if (state.micRecording) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      appendEvaMessage("⚠️ Micrófono no disponible en este navegador.", false);
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const src = ctx.createMediaStreamSource(stream);
      const proc = ctx.createScriptProcessor(4096, 1, 1);
      state.pcmChunks = [];
      proc.onaudioprocess = (e) => {
        state.pcmChunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
      };
      src.connect(proc);
      proc.connect(ctx.destination);

      state.mediaStream = stream;
      state.audioCtx = ctx;
      state.scriptNode = proc;
      state.micRecording = true;
      state.micMode = mode;
      document.getElementById("btn-eva-mic").classList.add("mic-recording");
      setEvaVisualState("listening");
    } catch (err) {
      appendEvaMessage(`⚠️ Error de micrófono: ${err.message}`, false);
    }
  }

  async function stopMicCaptureAndSend() {
    if (!state.micRecording) return;
    state.micRecording = false;
    document.getElementById("btn-eva-mic").classList.remove("mic-recording");

    const sr = state.audioCtx ? state.audioCtx.sampleRate : 16000;
    if (state.scriptNode) state.scriptNode.disconnect();
    if (state.audioCtx) await state.audioCtx.close().catch(() => {});
    if (state.mediaStream) state.mediaStream.getTracks().forEach((tr) => tr.stop());

    const totalLen = state.pcmChunks.reduce((acc, c) => acc + c.length, 0);
    if (totalLen < 800) {
      setEvaVisualState("idle");
      return;
    }
    const merged = new Float32Array(totalLen);
    let pos = 0;
    state.pcmChunks.forEach((c) => {
      merged.set(c, pos);
      pos += c.length;
    });
    const wavB64 = encodeWav16k(merged, sr);
    await sendEvaQuery({ audioBase64: wavB64 });
  }

  // ------------------------------------------------------------------------
  // Panel Admin y Validación de Tesis
  // ------------------------------------------------------------------------
  function updateIna219Panel() {
    const tel = state.telemetry;
    document.getElementById("ina-v").textContent = tel ? `${Number(tel.voltaje_v).toFixed(2)} V` : "-- V";
    document.getElementById("ina-ma").textContent = tel ? `${(Number(tel.corriente_a) * 1000).toFixed(0)} mA` : "-- mA";
    document.getElementById("ina-w").textContent = tel ? `${Number(tel.potencia_w).toFixed(2)} W` : "-- W";
    document.getElementById("ina-wh").textContent = `${state.energyWh.toFixed(3)} Wh`;

    const alertEl = document.getElementById("ina-alert-text");
    const inaAlerts = state.alerts.filter((a) => a.startsWith("INA219"));
    if (inaAlerts.length) {
      alertEl.textContent = `⚠️ Alerta eléctrica: ${inaAlerts.join(", ")}`;
      alertEl.classList.remove("hidden");
    } else {
      alertEl.classList.add("hidden");
    }
  }

  async function loadAdminData() {
    try {
      const settings = await apiFetch("/api/admin/settings");
      state.settings = settings;
      state.pedagogicalMode = settings.pedagogical_mode;
      document.getElementById("adm-ped-mode").value = settings.pedagogical_mode;
      document.getElementById("adm-forced-tod").value = settings.forced_time_of_day;
      document.getElementById("adm-max-water").value = settings.max_water_volume_ml;
      document.getElementById("adm-timeout").value = settings.inactivity_timeout_min;
      document.getElementById("adm-prim-cart").checked = Boolean(settings.primaria_allow_cartesian);
      document.getElementById("adm-sec-quad").checked = Boolean(settings.secundaria_enforce_quadrant);

      const portsData = await apiFetch("/api/serial/ports");
      const comSel = document.getElementById("adm-com-select");
      comSel.innerHTML = `<option value="">Automático (115200 baud)</option>`;
      (portsData.ports || []).forEach((p) => {
        const opt = document.createElement("option");
        opt.value = p.device || p;
        opt.textContent = p.description ? `${p.device} — ${p.description}` : opt.value;
        if (portsData.manual_port === opt.value) opt.selected = true;
        comSel.appendChild(opt);
      });

      const pert = await apiFetch("/api/thesis/perturbation");
      document.getElementById("thesis-pert-label").value = pert.label || "normal";

      const dos = await apiFetch("/api/thesis/dosificacion");
      document.getElementById("dos-summary").textContent = `${dos.summary.count || 0} / 20 ensayos`;

      const evalIa = await apiFetch("/api/thesis/eval-ia");
      document.getElementById("thesis-ia-counter").textContent =
        `${evalIa.summary.completed || 0} / ${evalIa.summary.target || 50} consultas IA`;

      await loadAdminLogs();
      updateIna219Panel();
    } catch (_) {}
  }

  async function loadAdminLogs() {
    try {
      const access = await apiFetch("/api/admin/logs/access?limit=40");
      document.getElementById("tbody-access-logs").innerHTML = access
        .map(
          (r) =>
            `<tr><td>${(r.timestamp || "").slice(11, 19)}</td><td>${r.username}</td><td>${r.action}</td><td>${r.success ? "OK" : "ERR"}</td></tr>`
        )
        .join("");

      const water = await apiFetch("/api/admin/logs/watering?limit=40");
      document.getElementById("tbody-watering-logs").innerHTML = water
        .map(
          (r) =>
            `<tr><td>${(r.timestamp || "").slice(11, 19)}</td><td>M${r.pot_id}</td><td>${r.volume_target_ml}</td><td>${r.source}</td><td>${r.status}</td></tr>`
        )
        .join("");
    } catch (_) {}
  }

  // ------------------------------------------------------------------------
  // Inicialización y Eventos DOM
  // ------------------------------------------------------------------------
  async function bootstrapAuthenticated() {
    const [pots, encartaResp] = await Promise.all([
      apiFetch("/api/pots"),
      apiFetch(`/api/encarta?lang=${state.lang}`),
    ]);
    state.pots = pots;
    state.encarta = {};
    (encartaResp.species || []).forEach((sp) => {
      state.encarta[sp.id] = sp;
    });

    try {
      const voicesResp = await apiFetch("/api/ai/voices");
      const vsel = document.getElementById("eva-voice-select");
      vsel.innerHTML = `<option value="default">Piper (${voicesResp.model_tier})</option>`;
      (voicesResp.voices || []).forEach((v) => {
        const opt = document.createElement("option");
        opt.value = v.id;
        opt.textContent = v.filename;
        vsel.appendChild(opt);
      });
    } catch (_) {}

    document.getElementById("session-user-badge").textContent = state.user.username;
    document
      .getElementById("btn-open-admin")
      .classList.toggle("hidden", state.user.role !== "admin");

    applyTranslations();
    renderPotsGrid();
    showView("dashboard");
  }

  function bindEvents() {
    attachEvaFallbacks();
    applyTimeOfDay("auto");
    applyTranslations();
    connectWebSocket();

    // Login inicial
    document.getElementById("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = document.getElementById("login-error");
      errEl.classList.add("hidden");
      try {
        const resp = await apiFetch("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({
            username: document.getElementById("login-username").value.trim(),
            password: document.getElementById("login-password").value,
          }),
        });
        state.token = resp.token;
        state.user = resp;
        state.pedagogicalMode = resp.pedagogical_mode || "primaria";
        state.lang = resp.language || "es";
        await bootstrapAuthenticated();
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });

    // Logout
    document.getElementById("btn-logout").addEventListener("click", async () => {
      try {
        await apiFetch("/api/auth/logout", { method: "POST" });
      } catch (_) {}
      handleSessionExpired();
    });

    // Idioma ES/EN y Mute
    document.getElementById("btn-lang-toggle").addEventListener("click", async () => {
      state.lang = state.lang === "es" ? "en" : "es";
      applyTranslations();
      updateEvaGreetingByClock();
      if (state.token) {
        const encartaResp = await apiFetch(`/api/encarta?lang=${state.lang}`);
        state.encarta = {};
        (encartaResp.species || []).forEach((sp) => {
          state.encarta[sp.id] = sp;
        });
        renderPotsGrid();
        if (state.selectedPotId) {
          const pot = state.pots.find((p) => p.pot_id === state.selectedPotId);
          if (pot) renderEncartaForPot(pot);
        }
      }
    });

    document.getElementById("btn-mute-toggle").addEventListener("click", () => {
      state.muted = !state.muted;
      document.getElementById("btn-mute-toggle").textContent = state.muted ? "🔇" : "🔊";
      if (state.muted && state.currentAudio) {
        state.currentAudio.pause();
        setEvaVisualState("idle");
      }
    });

    // STOP Parada de Emergencia (siempre visible)
    document.getElementById("btn-emergency-stop").addEventListener("click", async () => {
      if (!state.token) return;
      try {
        await apiFetch("/api/control/stop", { method: "POST" });
        const bubble = document.getElementById("eva-bubble");
        if (bubble) bubble.textContent = "🛑 STOP enviado al controlador";
      } catch (_) {}
    });

    // PIN Modal
    document.getElementById("btn-pin-cancel").addEventListener("click", () => {
      document.getElementById("pin-modal").classList.add("hidden");
    });

    document.getElementById("btn-pin-submit").addEventListener("click", async () => {
      const pin = document.getElementById("pin-modal-input").value.trim();
      const errEl = document.getElementById("pin-modal-error");
      errEl.classList.add("hidden");
      try {
        const resp = await apiFetch("/api/auth/pin-login", {
          method: "POST",
          body: JSON.stringify({ pot_id: state.pendingPinPotId, pin }),
        });
        state.token = resp.token;
        state.user = resp;
        state.pedagogicalMode = resp.pedagogical_mode || "primaria";
        document.getElementById("pin-modal").classList.add("hidden");
        await bootstrapAuthenticated();
        await openPotDetail(state.pendingPinPotId);
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });

    // Navegación Detalle <-> Dashboard <-> Admin
    document.getElementById("btn-back-dashboard").addEventListener("click", () => {
      state.selectedPotId = null;
      showView("dashboard");
    });

    document.getElementById("btn-open-admin").addEventListener("click", async () => {
      showView("admin");
      await loadAdminData();
    });

    document.getElementById("btn-admin-back").addEventListener("click", () => {
      showView("dashboard");
    });

    // Riego en vista detallada
    document.getElementById("btn-detail-water").addEventListener("click", async () => {
      const pid = state.selectedPotId;
      if (!pid) return;
      const fb = document.getElementById("detail-water-feedback");
      const isSec = state.pedagogicalMode === "secundaria" || (state.user && state.user.role === "admin");
      const vol = isSec ? Number(document.getElementById("detail-water-ml").value) : null;
      try {
        const rec = await apiFetch("/api/control/water", {
          method: "POST",
          body: JSON.stringify({ pot_id: pid, volume_ml: vol }),
        });
        fb.textContent = `✓ ${rec.cmd_id} (${rec.estado_final})`;
      } catch (err) {
        fb.textContent = `⚠️ ${err.message}`;
      }
    });

    // Control Cartesiano XYZ
    document.getElementById("btn-move-xyz").addEventListener("click", async () => {
      try {
        await apiFetch("/api/control/move", {
          method: "POST",
          body: JSON.stringify({
            x: Number(document.getElementById("move-x").value),
            y: Number(document.getElementById("move-y").value),
            z: Number(document.getElementById("move-z").value),
          }),
        });
      } catch (err) {
        document.getElementById("detail-water-feedback").textContent = `⚠️ ${err.message}`;
      }
    });

    document.querySelectorAll(".jog-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const dx = Number(btn.getAttribute("data-dx") || 0);
        const dy = Number(btn.getAttribute("data-dy") || 0);
        const xEl = document.getElementById("move-x");
        const yEl = document.getElementById("move-y");
        xEl.value = Math.max(0, Math.min(400, Number(xEl.value) + dx));
        yEl.value = Math.max(0, Math.min(400, Number(yEl.value) + dy));
        document.getElementById("btn-move-xyz").click();
      });
    });

    // Rutinas Horarias Secundaria
    document.getElementById("btn-add-schedule").addEventListener("click", async () => {
      if (!state.selectedPotId) return;
      try {
        await apiFetch("/api/schedules", {
          method: "POST",
          body: JSON.stringify({
            pot_id: state.selectedPotId,
            time_hhmm: document.getElementById("sched-time").value,
            volume_ml: Number(document.getElementById("sched-vol").value),
          }),
        });
        await loadPotSchedules(state.selectedPotId);
      } catch (err) {
        document.getElementById("detail-water-feedback").textContent = `⚠️ ${err.message}`;
      }
    });

    // Tabs del Panel Admin
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.add("hidden"));
        btn.classList.add("active");
        document.getElementById(btn.getAttribute("data-tab")).classList.remove("hidden");
      });
    });

    // Acciones Admin
    document.getElementById("btn-save-settings").addEventListener("click", async () => {
      const updated = await apiFetch("/api/admin/settings", {
        method: "PATCH",
        body: JSON.stringify({
          pedagogical_mode: document.getElementById("adm-ped-mode").value,
          forced_time_of_day: document.getElementById("adm-forced-tod").value,
          max_water_volume_ml: Number(document.getElementById("adm-max-water").value),
          inactivity_timeout_min: Number(document.getElementById("adm-timeout").value),
          primaria_allow_cartesian: document.getElementById("adm-prim-cart").checked,
          secundaria_enforce_quadrant: document.getElementById("adm-sec-quad").checked,
        }),
      });
      state.settings = updated;
      state.pedagogicalMode = updated.pedagogical_mode;
      applyTimeOfDay(updated.forced_time_of_day);
      applyTranslations();
    });

    document.getElementById("btn-update-admin-cred").addEventListener("click", async () => {
      await apiFetch("/api/admin/credentials", {
        method: "PUT",
        body: JSON.stringify({
          username: document.getElementById("adm-new-user").value.trim(),
          password: document.getElementById("adm-new-pass").value,
        }),
      });
    });

    document.getElementById("btn-update-pot-pin").addEventListener("click", async () => {
      const pid = Number(document.getElementById("adm-pin-pot").value);
      const pin = document.getElementById("adm-pin-val").value.trim();
      await apiFetch(`/api/admin/pots/${pid}/pin`, {
        method: "PUT",
        body: JSON.stringify({ pin }),
      });
    });

    document.getElementById("btn-save-pot-cal").addEventListener("click", async () => {
      const pid = Number(document.getElementById("adm-cal-pot").value);
      await apiFetch(`/api/pots/${pid}`, {
        method: "PATCH",
        body: JSON.stringify({
          cap_dry_raw: Number(document.getElementById("adm-cap-dry").value),
          cap_wet_raw: Number(document.getElementById("adm-cap-wet").value),
          flow_pulses_per_ml: Number(document.getElementById("adm-flow-ppm").value),
          streak_days: Number(document.getElementById("adm-streak-days").value),
        }),
      });
      state.pots = await apiFetch("/api/pots");
      renderPotsGrid();
    });

    document.getElementById("btn-reset-plant").addEventListener("click", async () => {
      const pid = Number(document.getElementById("adm-cal-pot").value);
      await apiFetch(`/api/pots/${pid}/reset-plant`, {
        method: "POST",
        body: JSON.stringify({
          species_id: document.getElementById("adm-reset-species").value,
          notes: document.getElementById("adm-reset-notes").value.trim(),
        }),
      });
      state.pots = await apiFetch("/api/pots");
      renderPotsGrid();
    });

    // Hardware Admin
    const hwFb = (msg) => {
      document.getElementById("hw-feedback").textContent = msg;
    };
    document.getElementById("btn-refresh-ports").addEventListener("click", loadAdminData);
    document.getElementById("btn-set-port").addEventListener("click", async () => {
      const port = document.getElementById("adm-com-select").value || null;
      await apiFetch("/api/serial/port", { method: "POST", body: JSON.stringify({ port }) });
      hwFb(`Puerto actualizado: ${port || "Automático"}`);
    });
    document.getElementById("btn-hw-home").addEventListener("click", async () => {
      const r = await apiFetch("/api/control/home", { method: "POST" });
      hwFb(`Home: ${r.cmd_id}`);
    });
    document.getElementById("btn-hw-park").addEventListener("click", async () => {
      const r = await apiFetch("/api/control/park", { method: "POST" });
      hwFb(`Parking: ${r.cmd_id}`);
    });
    document.getElementById("btn-hw-purge").addEventListener("click", async () => {
      try {
        const r = await apiFetch("/api/control/purge", {
          method: "POST",
          body: JSON.stringify({ duration_s: 3.0 }),
        });
        hwFb(`Purga: ${r.cmd_id}`);
      } catch (err) {
        hwFb(`⚠️ ${err.message}`);
      }
    });
    document.getElementById("btn-hw-fan-on").addEventListener("click", async () => {
      await apiFetch("/api/control/fan", { method: "POST", body: JSON.stringify({ state: true }) });
      hwFb("Ventilador D9: ON");
    });
    document.getElementById("btn-hw-fan-off").addEventListener("click", async () => {
      await apiFetch("/api/control/fan", { method: "POST", body: JSON.stringify({ state: false }) });
      hwFb("Ventilador D9: OFF");
    });
    document.getElementById("btn-hw-water-thirsty").addEventListener("click", async () => {
      try {
        const r = await apiFetch("/api/control/water-thirsty", { method: "POST" });
        hwFb(`Riego sedientas: ${(r.dispatched || []).length} enviadas`);
      } catch (err) {
        hwFb(`⚠️ ${err.message}`);
      }
    });
    document.getElementById("btn-reload-logs").addEventListener("click", loadAdminLogs);

    // Pestaña Tesis
    document.getElementById("btn-set-perturbation").addEventListener("click", async () => {
      await apiFetch("/api/thesis/perturbation", {
        method: "PUT",
        body: JSON.stringify({ label: document.getElementById("thesis-pert-label").value.trim() || "normal" }),
      });
    });

    document.getElementById("btn-prof-start").addEventListener("click", async () => {
      const scen = document.getElementById("thesis-prof-scenario").value;
      await apiFetch("/api/thesis/profiler/start", {
        method: "POST",
        body: JSON.stringify({ escenario: scen }),
      });
      state.profStartMs = Date.now();
      if (state.profTimerInterval) clearInterval(state.profTimerInterval);
      state.profTimerInterval = setInterval(() => {
        const secs = Math.floor((Date.now() - state.profStartMs) / 1000);
        const mm = String(Math.floor(secs / 60)).padStart(2, "0");
        const ss = String(secs % 60).padStart(2, "0");
        document.getElementById("thesis-prof-status").textContent = `Grabando ${scen} | ${mm}:${ss}`;
      }, 1000);
    });

    document.getElementById("btn-prof-stop").addEventListener("click", async () => {
      await apiFetch("/api/thesis/profiler/stop", { method: "POST" });
      if (state.profTimerInterval) clearInterval(state.profTimerInterval);
      document.getElementById("thesis-prof-status").textContent = "Detenido";
    });

    document.getElementById("btn-add-dosificacion").addEventListener("click", async () => {
      const r = await apiFetch("/api/thesis/dosificacion", {
        method: "POST",
        body: JSON.stringify({
          ensayo_id: Number(document.getElementById("dos-id").value),
          pot_id: Number(document.getElementById("dos-pot").value),
          volumen_objetivo_ml: Number(document.getElementById("dos-obj").value),
          volumen_sensor_vp_ml: Number(document.getElementById("dos-vp").value),
          pulsos_flujo: Number(document.getElementById("dos-pulses").value),
          volumen_probeta_vr_ml: Number(document.getElementById("dos-vr").value),
        }),
      });
      document.getElementById("dos-id").value = Number(document.getElementById("dos-id").value) + 1;
      document.getElementById("dos-summary").textContent = `${r.summary.count || 0} / 20 ensayos`;
    });

    document.getElementById("btn-open-exports").addEventListener("click", async () => {
      const r = await apiFetch("/api/thesis/open-exports", { method: "POST" });
      document.getElementById("thesis-charts-feedback").textContent = `Carpeta: ${r.path}`;
    });

    document.getElementById("btn-generate-charts").addEventListener("click", async () => {
      const fb = document.getElementById("thesis-charts-feedback");
      fb.textContent = "Generando 5 gráficos PNG (300 DPI)...";
      try {
        const r = await apiFetch("/api/thesis/charts/generate", { method: "POST" });
        fb.textContent = `✓ ${(r.charts || []).length} gráficos generados en ${r.charts_dir}`;
      } catch (err) {
        fb.textContent = `⚠️ ${err.message}`;
      }
    });

    // EVA Chat + Micrófono dual (clic toggle o mantener presionado)
    document.getElementById("btn-eva-toggle").addEventListener("click", () => {
      document.getElementById("eva-chat-panel").classList.toggle("hidden");
    });
    document.getElementById("btn-eva-close").addEventListener("click", () => {
      document.getElementById("eva-chat-panel").classList.add("hidden");
    });
    document.getElementById("eva-rate-range").addEventListener("input", (e) => {
      document.getElementById("eva-rate-val").textContent = e.target.value;
    });

    document.querySelectorAll(".eva-quick-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        sendEvaQuery({ text: btn.getAttribute("data-q") });
      });
    });

    document.getElementById("eva-chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const input = document.getElementById("eva-chat-input");
      const val = input.value.trim();
      if (!val) return;
      input.value = "";
      sendEvaQuery({ text: val });
    });

    const micBtn = document.getElementById("btn-eva-mic");
    let micDownTime = 0;
    micBtn.addEventListener("pointerdown", () => {
      micDownTime = Date.now();
      if (!state.micRecording) {
        startMicCapture("hold");
      }
    });
    micBtn.addEventListener("pointerup", () => {
      const heldMs = Date.now() - micDownTime;
      if (heldMs > 400 && state.micRecording) {
        stopMicCaptureAndSend();
      } else if (state.micRecording && state.micMode === "click") {
        stopMicCaptureAndSend();
      } else if (state.micRecording) {
        state.micMode = "click";
      }
    });
  }

  document.addEventListener("DOMContentLoaded", bindEvents);
})();
