"""Interactive Dark-Mode Desktop Web Hub generator (v3.4: GitHub Stars sync, NEW badges, 3 AI roles, 1-click ChatGPT)."""

from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Any

from src.models import AnalyzedProject, RepoDetails, TriageSelection, WeeklyProjectReview


def repo_anchor_id(full_name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "--", full_name.strip().lower()).strip("-")


_INDEX_HTML = r"""<!DOCTYPE html>
<html lang="ru" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>GitHub AI Radar — Инженерный Веб-хаб</title>
  <style>
    :root[data-theme="dark"] {
      --bg: #0b0f17;
      --surface: #131a26;
      --surface-hover: #1a2333;
      --border: #253047;
      --text: #e6edf3;
      --muted: #8b9bb4;
      --accent: #58a6ff;
      --accent-soft: rgba(88, 166, 255, 0.14);
      --green: #3fb950;
      --green-soft: rgba(63, 185, 80, 0.14);
      --amber: #d29922;
      --red: #f85149;
      --purple: #bc8cff;
      --code-bg: #090d14;
    }
    :root[data-theme="light"] {
      --bg: #f4f6f9;
      --surface: #ffffff;
      --surface-hover: #f0f4f8;
      --border: #d8e0ea;
      --text: #1c2430;
      --muted: #59677a;
      --accent: #0969da;
      --accent-soft: rgba(9, 105, 218, 0.1);
      --green: #1a7f37;
      --green-soft: rgba(26, 127, 55, 0.12);
      --amber: #9a6700;
      --red: #cf222e;
      --purple: #8250df;
      --code-bg: #eef2f7;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.55;
    }
    header {
      position: sticky;
      top: 0;
      z-index: 20;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      padding: 14px 24px;
    }
    .topbar {
      max-width: 1260px;
      margin: 0 auto;
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
      justify-content: space-between;
    }
    .brand {
      font-size: 1.18rem;
      font-weight: 700;
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .brand span.sub { font-size: 0.82rem; font-weight: 500; color: var(--muted); }
    .controls { display: flex; gap: 10px; align-items: center; flex: 1; max-width: 520px; }
    input[type="search"] {
      flex: 1;
      padding: 9px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 0.94rem;
      outline: none;
    }
    input[type="search"]:focus { border-color: var(--accent); }
    .btn {
      cursor: pointer;
      padding: 7px 12px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface-hover);
      color: var(--text);
      font-size: 0.84rem;
      font-weight: 600;
      text-decoration: none;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: 0.15s;
    }
    .btn:hover { border-color: var(--accent); }
    .btn.primary { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }
    .btn.green { background: var(--green-soft); border-color: var(--green); color: var(--green); }
    .filters {
      max-width: 1260px;
      margin: 12px auto 0;
      display: flex;
      flex-wrap: wrap;
      gap: 7px;
    }
    .pill {
      cursor: pointer;
      padding: 5px 12px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--muted);
      font-size: 0.81rem;
      font-weight: 600;
    }
    .pill.active { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }
    main { max-width: 1260px; margin: 22px auto 60px; padding: 0 24px; }
    .weekly-banner {
      background: var(--surface);
      border: 1px solid var(--purple);
      border-radius: 12px;
      padding: 16px 20px;
      margin-bottom: 20px;
      display: none;
    }
    .weekly-banner.visible { display: block; }
    .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(365px, 1fr)); gap: 16px; }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 10px;
      transition: transform 0.12s, border-color 0.12s;
    }
    .card:hover { border-color: var(--accent); transform: translateY(-1px); }
    .card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
    .repo-title { font-size: 1.04rem; font-weight: 700; color: var(--accent); cursor: pointer; word-break: break-word; }
    .star-btn {
      background: transparent;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 4px 8px;
      cursor: pointer;
      color: var(--muted);
      font-size: 0.8rem;
      white-space: nowrap;
    }
    .star-btn.saved { color: var(--amber); border-color: var(--amber); }
    .badges { display: flex; flex-wrap: wrap; gap: 6px; }
    .badge {
      font-size: 0.74rem;
      padding: 2px 8px;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--muted);
    }
    .badge.new { background: var(--accent); color: #fff; border-color: var(--accent); font-weight: 700; }
    .badge.eco { color: var(--green); border-color: rgba(63, 185, 80, 0.45); }
    .badge.hot { color: var(--amber); border-color: rgba(210, 153, 34, 0.45); }
    .badge.verdict { color: var(--accent); border-color: rgba(88, 166, 255, 0.45); font-weight: 600; }
    .badge.ghstar { color: var(--amber); border-color: var(--amber); font-weight: 600; }
    .hook { font-size: 0.93rem; color: var(--text); margin: 2px 0; }
    .mech { font-size: 0.85rem; color: var(--muted); margin: 4px 0; }
    .con { font-size: 0.81rem; color: var(--red); margin: 4px 0 0; opacity: 0.9; }
    .card-actions {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding-top: 8px;
      border-top: 1px solid var(--border);
    }
    .overlay {
      position: fixed;
      inset: 0;
      background: rgba(0, 0, 0, 0.74);
      display: none;
      align-items: center;
      justify-content: center;
      z-index: 50;
      padding: 20px;
    }
    .overlay.open { display: flex; }
    .modal {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      max-width: 880px;
      width: 100%;
      max-height: 92vh;
      overflow-y: auto;
      padding: 24px;
      box-shadow: 0 20px 60px rgba(0,0,0,0.5);
    }
    .modal-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 12px; }
    .preview-img {
      width: 100%;
      max-height: 240px;
      object-fit: cover;
      border-radius: 10px;
      border: 1px solid var(--border);
      margin: 8px 0 14px;
    }
    .tabs {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 12px;
      margin-bottom: 16px;
    }
    .tab {
      cursor: pointer;
      padding: 7px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--muted);
      font-weight: 600;
      font-size: 0.85rem;
    }
    .tab.active { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }
    .role-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
    .flow { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 12px 0 16px; }
    .flow-step { background: var(--code-bg); border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px; font-size: 0.86rem; font-weight: 600; }
    pre {
      background: var(--code-bg);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px;
      overflow-x: auto;
      font-size: 0.86rem;
      white-space: pre-wrap;
    }
    .ai-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; margin-top: 12px; }
    .toast {
      position: fixed;
      bottom: 24px;
      right: 24px;
      background: var(--accent);
      color: #fff;
      padding: 10px 18px;
      border-radius: 10px;
      font-weight: 600;
      display: none;
      z-index: 90;
    }
    .empty { text-align: center; padding: 48px 20px; color: var(--muted); }
  </style>
</head>
<body>
  <header>
    <div class="topbar">
      <div class="brand">
        <span>📡 GitHub AI Radar</span>
        <span class="sub" id="updatedLabel">Windows 11 · Gemini · ChatGPT · Kimi</span>
      </div>
      <div class="controls">
        <input type="search" id="searchInput" placeholder="Поиск: Skydive, Whisper, Telegram, MCP, 1С..." />
        <button class="btn" id="themeBtn" title="Переключить тему">🌗 Тема</button>
      </div>
    </div>
    <div class="filters" id="filterBar">
      <button class="pill active" data-filter="all">Все находки</button>
      <button class="pill" data-filter="top3d">🔥 Топ за 3 дня (9+)</button>
      <button class="pill" data-filter="ghstars" id="ghStarsBtn">⭐ Мои звёзды GitHub (0)</button>
      <button class="pill" data-filter="gemini">✨ Gemini</button>
      <button class="pill" data-filter="chatgpt">🟢 ChatGPT</button>
      <button class="pill" data-filter="kimi">🌙 Kimi</button>
      <button class="pill" data-filter="handsfree">🤚 Без мыши</button>
      <button class="pill" data-filter="bonus">🏭 Полиграфия · 1С · РФ</button>
      <button class="pill" data-filter="evergreen">🏆 Золотой фонд</button>
      <button class="pill" data-filter="weekly">📅 Топ-10 недели</button>
      <button class="pill" data-filter="saved" id="savedFilterBtn">☆ Отложено (0)</button>
    </div>
  </header>

  <main>
    <div class="weekly-banner" id="weeklyBanner"></div>
    <div class="grid" id="cardsGrid"></div>
    <div class="empty" id="emptyState" style="display:none;">По выбранному фильтру пока нет проектов.</div>
  </main>

  <div class="overlay" id="modalOverlay">
    <div class="modal" id="modalBox"></div>
  </div>
  <div class="toast" id="toast">Скопировано в буфер обмена!</div>

  <script src="catalog.js"></script>
  <script>
    const DATA = window.RADAR_CATALOG || { updated_at: "", items: [], weekly: [] };
    const SAVED_KEY = "radar_weekend_saved_v1";
    const VISIT_KEY = "radar_prev_visit_iso_v1";
    const prevVisitIso = localStorage.getItem(VISIT_KEY) || "";
    const todayIso = new Date().toISOString().slice(0, 10);
    setTimeout(() => localStorage.setItem(VISIT_KEY, todayIso), 4000);

    let savedSet = new Set(JSON.parse(localStorage.getItem(SAVED_KEY) || "[]"));
    let currentFilter = "all";
    let searchQuery = "";
    let activeItem = null;
    let activeTab = "arch";
    let activeAiRole = "skeptic";

    function saveLocal() {
      localStorage.setItem(SAVED_KEY, JSON.stringify([...savedSet]));
      document.getElementById("savedFilterBtn").textContent = `☆ Отложено (${savedSet.size})`;
      const ghCount = (DATA.items || []).filter(x => x.is_starred).length;
      document.getElementById("ghStarsBtn").textContent = `⭐ Мои звёзды GitHub (${ghCount})`;
    }

    function showToast(msg) {
      const t = document.getElementById("toast");
      t.textContent = msg;
      t.style.display = "block";
      setTimeout(() => { t.style.display = "none"; }, 2800);
    }

    function escHtml(s) {
      const d = document.createElement("div");
      d.textContent = s || "";
      return d.innerHTML;
    }

    function toggleSave(id, ev) {
      if (ev) ev.stopPropagation();
      if (savedSet.has(id)) savedSet.delete(id);
      else savedSet.add(id);
      saveLocal();
      renderGrid();
    }

    function daysOld(isoStr) {
      if (!isoStr) return 999;
      const dt = new Date(isoStr + "T00:00:00Z");
      if (isNaN(dt.getTime())) return 999;
      return Math.floor((Date.now() - dt.getTime()) / 86400000);
    }

    function matchesFilter(it) {
      if (currentFilter === "saved" && !savedSet.has(it.id)) return false;
      if (currentFilter === "ghstars" && !it.is_starred) return false;
      if (currentFilter === "top3d") {
        if (daysOld(it.shown_iso) > 4 || Number(it.score || 8) < 9) return false;
      }
      if (currentFilter === "gemini" && !["gemini", "multi"].includes(it.ai_ecosystem)) return false;
      if (currentFilter === "chatgpt" && !["chatgpt", "multi"].includes(it.ai_ecosystem)) return false;
      if (currentFilter === "kimi" && !["kimi", "multi"].includes(it.ai_ecosystem)) return false;
      if (currentFilter === "handsfree" && it.trend_cluster !== "Управление ПК без мыши") return false;
      if (currentFilter === "bonus" && it.bucket !== "bonus" && !["polygraphy", "1c", "ru"].includes(it.track)) return false;
      if (currentFilter === "evergreen" && it.bucket !== "evergreen") return false;
      if (currentFilter === "weekly" && !it.in_weekly) return false;
      if (searchQuery) {
        const hay = `${it.full_name} ${it.hook} ${it.tech_mechanism} ${it.under_the_hood} ${it.main_con || ""} ${it.language} ${it.trend_cluster} ${(it.onec_tags||[]).join(" ")}`.toLowerCase();
        if (!hay.includes(searchQuery)) return false;
      }
      return true;
    }

    function renderWeeklyBanner() {
      const b = document.getElementById("weeklyBanner");
      const latestW = (DATA.weekly || [])[0];
      if (currentFilter === "weekly" && latestW) {
        b.className = "weekly-banner visible";
        b.innerHTML = `<strong>☕ Воскресный отбор выживших хитов · ${escHtml(latestW.date_label)}</strong><br/>
          <span style="color:var(--muted)">${escHtml(latestW.intro || "Проекты с подтверждённым ростом за 7 дней.")}</span>`;
      } else if (currentFilter === "ghstars") {
        b.className = "weekly-banner visible";
        b.innerHTML = `<strong>⭐ Общая полка между телефоном и ПК</strong><br/>
          <span style="color:var(--muted)">Ставьте звёздочку ⭐ любому понравившемуся проекту на GitHub с телефона в метро — и на следующее утро он автоматически появится здесь и подскажет радару ваши вкусы.</span>`;
      } else {
        b.className = "weekly-banner";
      }
    }

    function renderGrid() {
      renderWeeklyBanner();
      const grid = document.getElementById("cardsGrid");
      const empty = document.getElementById("emptyState");
      const filtered = (DATA.items || []).filter(matchesFilter);
      if (!filtered.length) {
        grid.innerHTML = "";
        empty.style.display = "block";
        return;
      }
      empty.style.display = "none";
      grid.innerHTML = filtered.map(it => {
        const isSaved = savedSet.has(it.id);
        const isNew = prevVisitIso && it.shown_iso && it.shown_iso > prevVisitIso;
        const ecoMap = { gemini: "✨ Gemini", chatgpt: "🟢 ChatGPT", kimi: "🌙 Kimi", multi: "⚡ Multi-AI" };
        const ecoBadge = ecoMap[it.ai_ecosystem] ? `<span class="badge eco">${ecoMap[it.ai_ecosystem]}</span>` : "";
        const deltaBadge = it.stars_today ? `<span class="badge hot">+${it.stars_today} ⭐/сут</span>` : "";
        const verdictBadge = it.verdict_tag ? `<span class="badge verdict">${escHtml(it.verdict_tag)} · ${it.score || 8}/10</span>` : `<span class="badge verdict">${it.score || 8}/10</span>`;
        const ghStarBadge = it.is_starred ? `<span class="badge ghstar">⭐ В моих звёздах</span>` : "";
        const newBadge = isNew ? `<span class="badge new">NEW</span>` : "";
        const conHtml = it.main_con ? `<p class="con">👎 ${escHtml(it.main_con)}</p>` : "";
        return `
          <article class="card">
            <div>
              <div class="card-head">
                <div class="repo-title" onclick="openModal('${it.id}')">${escHtml(it.full_name)}</div>
                <button class="star-btn ${isSaved ? 'saved' : ''}" onclick="toggleSave('${it.id}', event)">
                  ${isSaved ? "⭐ Отложено" : "☆ На ПК"}
                </button>
              </div>
              <div class="badges" style="margin: 8px 0;">
                ${newBadge}
                ${verdictBadge}
                ${ghStarBadge}
                <span class="badge">⭐ ${Number(it.stars || 0).toLocaleString('ru-RU')}</span>
                ${deltaBadge}
                ${ecoBadge}
                ${it.pc_requirements ? `<span class="badge">${escHtml(it.pc_requirements)}</span>` : ""}
              </div>
              <p class="hook"><strong>${escHtml(it.hook)}</strong></p>
              <p class="mech">⚙️ ${escHtml(it.tech_mechanism)}</p>
              ${conHtml}
            </div>
            <div class="card-actions">
              <span style="font-size:0.78rem;color:var(--muted)">${escHtml(it.shown_date)} · ${escHtml(it.rf_access || "")}</span>
              <div style="display:flex;gap:6px;">
                ${it.telegraph_url ? `<a class="btn" href="${escHtml(it.telegraph_url)}" target="_blank" rel="noopener">📱 Статья</a>` : ""}
                <button class="btn primary" onclick="openModal('${it.id}')">💻 Разбор</button>
              </div>
            </div>
          </article>
        `;
      }).join("");
    }

    function buildAiPrompt(it, role) {
      const factBlock = [
        `Проект: ${it.full_name} (${it.url})`,
        `Моё окружение: Windows 11 + Android, живу в РФ.`,
        `Суть: ${it.hook}`,
        `Архитектура: ${it.under_the_hood}`,
        it.main_con ? `Известный минус: ${it.main_con}` : "",
        it.top_issues && it.top_issues.length ? `Топ открытых Issues: ${it.top_issues.join(" | ")}` : "",
        it.readme_excerpt ? `Фрагмент оригинального README:\n${it.readme_excerpt.slice(0, 1200)}` : ""
      ].filter(Boolean).join("\n");

      if (role === "compare") {
        return `${factBlock}\n\nОтветь коротко и конкретно:\n1) Зачем мне ставить это на Windows 11, если у меня уже есть ChatGPT, Gemini и Kimi в браузере?\n2) В какой конкретной задаче этот инструмент выигрывает в разы, а где он не нужен?\n3) Есть ли более зрелый и простой аналог?`;
      }
      if (role === "setup") {
        return `${factBlock}\n\nПроведи меня за руку:\n1) Как запустить этот проект на Windows 11 максимально чисто (в изолированной папке или готовым бинарником, без мусора в системе)?\n2) Какие ключи (Gemini / ChatGPT / Kimi / Ollama) нужны и сколько это стоит?\n3) Как полностью удалить проект за 10 секунд, если он мне не подойдёт?`;
      }
      return `${factBlock}\n\nВыступи жёстким скептиком без комплиментов:\n1) Это реально полезный рабочий инструмент или однодневный хайп / игрушка на 5 минут?\n2) Какие скрытые расходы (API, железо, баги на Windows) меня ждут?\n3) Итоговый вердикт: стоит ли тратить на него вечер?`;
    }

    window.setAiRole = function(role) {
      activeAiRole = role;
      renderModal();
    };

    window.jumpToChatGptDirect = function(id) {
      const it = (DATA.items || []).find(x => x.id === id);
      if (!it) return;
      const prompt = buildAiPrompt(it, activeAiRole);
      navigator.clipboard.writeText(prompt).catch(() => {});
      const shortQ = prompt.slice(0, 1400);
      window.open("https://chatgpt.com/?q=" + encodeURIComponent(shortQ), "_blank", "noopener");
      showToast("Открываю ChatGPT с готовым вопросом!");
    };

    window.jumpToAi = function(id, targetUrl) {
      const it = (DATA.items || []).find(x => x.id === id);
      if (!it) return;
      const prompt = buildAiPrompt(it, activeAiRole);
      navigator.clipboard.writeText(prompt).then(() => {
        showToast("Техпаспорт + README скопированы! Нажмите Ctrl+V в чате ИИ.");
        if (targetUrl) window.open(targetUrl, "_blank", "noopener");
      });
    };

    window.copyCmd = function(id) {
      const it = (DATA.items || []).find(x => x.id === id);
      if (!it) return;
      navigator.clipboard.writeText(it.windows_quickstart || "").then(() => {
        showToast("Инструкция запуска скопирована!");
      });
    };

    window.switchTab = function(tabName) {
      activeTab = tabName;
      renderModal();
    };

    window.openModal = function(id) {
      const it = (DATA.items || []).find(x => x.id === id);
      if (!it) return;
      activeItem = it;
      activeTab = "arch";
      activeAiRole = "skeptic";
      history.replaceState(null, "", `#repo=${id}`);
      document.getElementById("modalOverlay").classList.add("open");
      renderModal();
    };

    function closeModal() {
      activeItem = null;
      document.getElementById("modalOverlay").classList.remove("open");
      history.replaceState(null, "", window.location.pathname);
    }

    function renderModal() {
      if (!activeItem) return;
      const it = activeItem;
      const steps = (it.how_it_works_steps && it.how_it_works_steps.length)
        ? `<div class="flow">${it.how_it_works_steps.map(s => `<div class="flow-step">${escHtml(s)}</div>`).join("<span>→</span>")}</div>`
        : "";
      const previewUrl = `https://opengraph.githubassets.com/1/${it.full_name}`;
      const shareUrl = `https://t.me/share/url?url=${encodeURIComponent(window.location.href)}&text=${encodeURIComponent("📌 " + it.full_name + " — " + it.hook)}`;

      let bodyHtml = "";
      if (activeTab === "arch") {
        bodyHtml = `
          <img class="preview-img" src="${escHtml(previewUrl)}" alt="${escHtml(it.full_name)}" loading="lazy" onerror="this.style.display='none'" />
          ${it.main_con ? `<p class="con" style="margin-bottom:10px;"><strong>👎 Главный минус:</strong> ${escHtml(it.main_con)}</p>` : ""}
          ${it.why_trending ? `<p style="font-size:0.88rem;color:var(--amber);margin:0 0 10px;"><strong>🔥 Почему сейчас:</strong> ${escHtml(it.why_trending)}</p>` : ""}
          ${steps}
          <h4 style="margin:10px 0 6px;">⚙️ Как устроена технология под капотом</h4>
          <p>${escHtml(it.under_the_hood)}</p>
          <h4 style="margin:16px 0 6px;">🎯 Живой сценарий применения</h4>
          <p>${escHtml(it.practical_scenario)}</p>
        `;
      } else if (activeTab === "win") {
        bodyHtml = `
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
            <strong>💻 Запуск на Windows 10/11 (${escHtml(it.pc_requirements || "проверьте README")} · ${escHtml(it.rf_access || "")})</strong>
            <button class="btn primary" onclick="copyCmd('${it.id}')">📋 Копировать</button>
          </div>
          <pre>${escHtml(it.windows_quickstart)}</pre>
        `;
      } else if (activeTab === "anti") {
        bodyHtml = `
          <h4 style="margin:6px 0;">⚖️ Сравнение с аналогами</h4>
          <p>${escHtml(it.alternatives_diff || "Аналоги в README не выделены.")}</p>
          <h4 style="margin:16px 0 6px;">⚠️ Честный анти-хайп (грабли и жалобы из GitHub Issues)</h4>
          <p>${escHtml(it.honest_drawbacks)}</p>
        `;
      } else if (activeTab === "ai") {
        bodyHtml = `
          <div class="role-row">
            <button class="pill ${activeAiRole==='skeptic'?'active':''}" onclick="setAiRole('skeptic')">🧐 Скептик: полезно или хайп?</button>
            <button class="pill ${activeAiRole==='compare'?'active':''}" onclick="setAiRole('compare')">🆚 Чем лучше обычного чата?</button>
            <button class="pill ${activeAiRole==='setup'?'active':''}" onclick="setAiRole('setup')">🛠 Чистый старт на Win 11</button>
          </div>
          <div class="ai-grid">
            <button class="btn green" onclick="jumpToChatGptDirect('${it.id}')">🟢 Спросить ChatGPT (в 1 клик)</button>
            <button class="btn primary" onclick="jumpToAi('${it.id}', 'https://gemini.google.com/app')">✨ Открыть в Gemini (Ctrl+V)</button>
            <button class="btn primary" onclick="jumpToAi('${it.id}', 'https://www.kimi.com/')">🌙 Открыть в Kimi (Ctrl+V)</button>
            <button class="btn" onclick="jumpToAi('${it.id}', '')">📋 Скопировать промпт</button>
          </div>
          <pre style="margin-top:14px;">${escHtml(buildAiPrompt(it, activeAiRole))}</pre>
        `;
      }

      document.getElementById("modalBox").innerHTML = `
        <div class="modal-top">
          <div>
            <h2 style="margin:0 0 6px;">${escHtml(it.full_name)}</h2>
            <div class="badges">
              <span class="badge verdict">${escHtml(it.verdict_tag || "Разбор")} · ${it.score || 8}/10</span>
              <span class="badge">⭐ ${Number(it.stars || 0).toLocaleString('ru-RU')}</span>
              ${it.pc_requirements ? `<span class="badge">${escHtml(it.pc_requirements)}</span>` : ""}
              ${it.windows_support ? `<span class="badge">${escHtml(it.windows_support)}</span>` : ""}
              ${it.rf_access ? `<span class="badge">${escHtml(it.rf_access)}</span>` : ""}
            </div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <a class="btn" href="${escHtml(shareUrl)}" target="_blank" rel="noopener">📌 В Избранное TG</a>
            <a class="btn" href="${escHtml(it.url)}" target="_blank" rel="noopener">GitHub</a>
            <button class="btn" onclick="document.getElementById('modalOverlay').classList.remove('open');history.replaceState(null,'',window.location.pathname);">✕</button>
          </div>
        </div>
        <div class="tabs">
          <button class="tab ${activeTab==='arch'?'active':''}" onclick="switchTab('arch')">⚙️ Суть и схема</button>
          <button class="tab ${activeTab==='win'?'active':''}" onclick="switchTab('win')">💻 Запуск на Windows</button>
          <button class="tab ${activeTab==='anti'?'active':''}" onclick="switchTab('anti')">⚖️ Аналоги и грабли</button>
          <button class="tab ${activeTab==='ai'?'active':''}" onclick="switchTab('ai')">🤖 Спросить ИИ</button>
        </div>
        <div>${bodyHtml}</div>
      `;
    }

    document.getElementById("modalOverlay").addEventListener("click", e => {
      if (e.target.id === "modalOverlay") closeModal();
    });
    document.addEventListener("keydown", e => { if (e.key === "Escape") closeModal(); });
    document.getElementById("searchInput").addEventListener("input", e => {
      searchQuery = e.target.value.trim().toLowerCase();
      renderGrid();
    });
    document.querySelectorAll("#filterBar .pill").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#filterBar .pill").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        currentFilter = btn.dataset.filter;
        renderGrid();
      });
    });
    document.getElementById("themeBtn").addEventListener("click", () => {
      const root = document.documentElement;
      root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
    });

    if (DATA.updated_at) {
      document.getElementById("updatedLabel").textContent = `Обновлено: ${DATA.updated_at} · База: ${(DATA.items||[]).length}`;
    }
    saveLocal();
    renderGrid();

    function handleRoute() {
      const hash = window.location.hash || "";
      const params = new URLSearchParams(window.location.search);
      const repoId = params.get("repo") || (hash.startsWith("#repo=") ? decodeURIComponent(hash.slice(6)) : "");
      if (repoId) {
        openModal(repoId);
      } else if (hash.startsWith("#weekly")) {
        const wBtn = document.querySelector('[data-filter="weekly"]');
        if (wBtn) wBtn.click();
      } else if (hash.startsWith("#stars")) {
        const sBtn = document.querySelector('[data-filter="ghstars"]');
        if (sBtn) sBtn.click();
      }
    }
    handleRoute();
  </script>
</body>
</html>
"""


class WebHubGenerator:
    """Maintains persistent searchable catalog and static SPA in docs/ for GitHub Pages & local desktop."""

    def __init__(self, data_dir: Path, docs_dir: Path, base_url: str = "") -> None:
        self.catalog_json_path = data_dir / "hub_catalog.json"
        self.docs_dir = docs_dir
        self.base_url = base_url.rstrip("/")

    def project_link(self, full_name: str) -> str:
        if not self.base_url:
            return ""
        return f"{self.base_url}/#repo={repo_anchor_id(full_name)}"

    def weekly_link(self, today: date) -> str:
        if not self.base_url:
            return ""
        return f"{self.base_url}/#weekly={today.isoformat()}"

    def _load_catalog(self) -> dict[str, Any]:
        if not self.catalog_json_path.exists():
            return {"updated_at": "", "items": [], "weekly": []}
        try:
            raw = json.loads(self.catalog_json_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {
                    "updated_at": raw.get("updated_at", ""),
                    "items": list(raw.get("items", [])),
                    "weekly": list(raw.get("weekly", [])),
                }
        except Exception:
            pass
        return {"updated_at": "", "items": [], "weekly": []}

    def _save_and_export(self, catalog: dict[str, Any]) -> None:
        self.catalog_json_path.parent.mkdir(parents=True, exist_ok=True)
        self.docs_dir.mkdir(parents=True, exist_ok=True)

        tmp = self.catalog_json_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.catalog_json_path)

        (self.docs_dir / ".nojekyll").write_text("", encoding="utf-8")
        (self.docs_dir / "index.html").write_text(_INDEX_HTML, encoding="utf-8")
        js_payload = "window.RADAR_CATALOG = " + json.dumps(catalog, ensure_ascii=False, indent=2) + ";\n"
        (self.docs_dir / "catalog.js").write_text(js_payload, encoding="utf-8")

    def upsert_daily_items(
        self,
        today: date,
        entries: list[tuple[TriageSelection, AnalyzedProject, RepoDetails, str]],
        starred_repos: list[dict[str, Any]] | None = None,
        dry_run: bool = False,
        max_items: int = 250,
    ) -> None:
        if dry_run:
            return
        if not entries and not starred_repos:
            return
        catalog = self._load_catalog()
        by_id: dict[str, dict[str, Any]] = {it["id"]: it for it in catalog["items"] if it.get("id")}
        date_str = today.strftime("%d.%m.%Y")
        date_iso = today.isoformat()

        starred_by_id: dict[str, dict[str, Any]] = {}
        for sr in starred_repos or []:
            if sr.get("full_name"):
                starred_by_id[repo_anchor_id(sr["full_name"])] = sr

        fresh_ids: list[str] = []
        for sel, item, det, telegraph_url in entries:
            c = det.candidate
            d = item.dossier
            rid = repo_anchor_id(c.full_name)
            fresh_ids.append(rid)
            win_clean = (item.windows_support or "Win / Кроссплатформа").replace("🪟", "").strip()
            by_id[rid] = {
                "id": rid,
                "full_name": c.full_name,
                "url": c.url,
                "shown_date": date_str,
                "shown_iso": date_iso,
                "score": sel.score,
                "verdict_tag": item.verdict_tag or ("Попробовать" if sel.score >= 9 else "В копилку"),
                "why_trending": item.why_trending.strip(),
                "main_con": item.main_con.strip(),
                "pc_requirements": item.pc_requirements.strip(),
                "bucket": sel.bucket,
                "track": sel.track or c.track or "global",
                "onec_tags": list(sel.onec_tags or c.onec_tags or []),
                "ai_ecosystem": c.ai_ecosystem,
                "reality_badge": c.reality_badge,
                "trend_cluster": c.trend_cluster,
                "stars": c.stars,
                "stars_today": c.stars_today,
                "language": c.language,
                "license": c.license_spdx if c.license_spdx != "NOASSERTION" else "",
                "hook": (item.one_liner or item.essence or c.description).strip(),
                "tech_mechanism": (item.tech_mechanism or item.benefit or item.essence).strip(),
                "windows_support": win_clean,
                "rf_access": item.rf_access or "🟢 Открытый код",
                "how_it_works_steps": list(d.how_it_works_steps or []),
                "under_the_hood": (d.under_the_hood or d.why_useful or item.essence).strip(),
                "practical_scenario": (d.practical_scenario or item.benefit or d.why_useful).strip(),
                "windows_quickstart": (d.windows_quickstart or d.setup_and_cost or item.entry_barrier).strip(),
                "honest_drawbacks": (d.honest_drawbacks or d.feedback_from_issues or "Критических жалоб в Issues пока нет.").strip(),
                "alternatives_diff": (d.alternatives_diff or d.releases_and_alternatives or "").strip(),
                "readme_excerpt": (det.readme_text or "")[:1500],
                "top_issues": [i.title for i in (det.issues or [])[:3]],
                "telegraph_url": telegraph_url,
                "in_weekly": by_id.get(rid, {}).get("in_weekly", False),
                "is_starred": rid in starred_by_id,
            }

        # Sync GitHub Stars shelf across all items (Android <-> Windows 11)
        if starred_repos is not None:
            for rid, item_dict in by_id.items():
                item_dict["is_starred"] = rid in starred_by_id
            for rid, sr in starred_by_id.items():
                if rid not in by_id:
                    by_id[rid] = {
                        "id": rid,
                        "full_name": sr["full_name"],
                        "url": sr["url"],
                        "shown_date": date_str,
                        "shown_iso": date_iso,
                        "score": 9,
                        "verdict_tag": "Отложено ⭐",
                        "why_trending": "Отмечено вами звёздочкой на GitHub",
                        "main_con": "",
                        "pc_requirements": sr.get("language") or "",
                        "bucket": "starred",
                        "track": "global",
                        "onec_tags": [],
                        "ai_ecosystem": "",
                        "reality_badge": "⭐ GitHub Star",
                        "trend_cluster": "",
                        "stars": sr.get("stars", 0),
                        "stars_today": 0,
                        "language": sr.get("language", ""),
                        "license": sr.get("license", ""),
                        "hook": sr.get("description") or sr["full_name"],
                        "tech_mechanism": "Добавлено в общую полку из ваших звёзд GitHub. Откройте вкладку «Спросить ИИ» для быстрого разбора.",
                        "windows_support": "Кроссплатформа",
                        "rf_access": "🟢 Открытый код",
                        "how_it_works_steps": [],
                        "under_the_hood": sr.get("description") or "См. README на GitHub.",
                        "practical_scenario": "Сохранённый вами проект со смартфона или ПК.",
                        "windows_quickstart": f"git clone {sr['url']}.git",
                        "honest_drawbacks": "Проверьте Issues на GitHub или спросите Скептика во вкладке «Спросить ИИ».",
                        "alternatives_diff": "",
                        "readme_excerpt": "",
                        "top_issues": [],
                        "telegraph_url": "",
                        "in_weekly": False,
                        "is_starred": True,
                    }
                    fresh_ids.append(rid)

        ordered = [by_id[rid] for rid in fresh_ids if rid in by_id]
        seen_ids = set(fresh_ids)
        for old_it in catalog["items"]:
            oid = old_it.get("id")
            if oid and oid not in seen_ids and oid in by_id:
                ordered.append(by_id[oid])
                seen_ids.add(oid)

        catalog["updated_at"] = date_str
        catalog["items"] = ordered[:max_items]
        self._save_and_export(catalog)

    def upsert_weekly_digest(
        self,
        today: date,
        week_intro: str,
        top_reviews: list[WeeklyProjectReview],
        gem_reviews: list[WeeklyProjectReview],
        meta_by_key: dict[str, dict[str, Any]],
        details_map: dict[str, RepoDetails],
        telegraph_url: str = "",
        dry_run: bool = False,
    ) -> None:
        if dry_run:
            return
        catalog = self._load_catalog()
        by_id: dict[str, dict[str, Any]] = {it["id"]: it for it in catalog["items"] if it.get("id")}
        date_str = today.strftime("%d.%m.%Y")
        date_iso = today.isoformat()

        for it in by_id.values():
            it["in_weekly"] = False

        for rev in top_reviews + gem_reviews:
            rid = repo_anchor_id(rev.full_name)
            det = details_map.get(rev.full_name.lower())
            m = meta_by_key.get(rev.full_name.lower(), {})
            if rid in by_id:
                by_id[rid]["in_weekly"] = True
                by_id[rid]["stars"] = max(by_id[rid].get("stars", 0), m.get("current_stars", 0))
            else:
                c = det.candidate if det else None
                by_id[rid] = {
                    "id": rid,
                    "full_name": rev.full_name,
                    "url": c.url if c else f"https://github.com/{rev.full_name}",
                    "shown_date": date_str,
                    "shown_iso": date_iso,
                    "score": 9,
                    "verdict_tag": rev.verdict_badge or "Хит недели",
                    "why_trending": rev.status_note,
                    "main_con": "",
                    "pc_requirements": "",
                    "bucket": "weekly",
                    "track": "global",
                    "onec_tags": [],
                    "ai_ecosystem": c.ai_ecosystem if c else "",
                    "reality_badge": rev.verdict_badge or "Хит недели",
                    "trend_cluster": "",
                    "stars": m.get("current_stars", 0),
                    "stars_today": m.get("stars_delta_7d", 0),
                    "language": c.language if c else "",
                    "license": (c.license_spdx if (c and c.license_spdx != "NOASSERTION") else ""),
                    "hook": rev.essence,
                    "tech_mechanism": rev.status_note,
                    "windows_support": (rev.entry_barrier or "Кроссплатформа").replace("🪟", "").strip(),
                    "rf_access": "🟢 Открытый код",
                    "how_it_works_steps": [],
                    "under_the_hood": rev.quick_dossier or rev.essence,
                    "practical_scenario": rev.status_note,
                    "windows_quickstart": rev.windows_quickstart or rev.quick_dossier or "См. инструкции в README на GitHub.",
                    "honest_drawbacks": rev.status_note,
                    "alternatives_diff": "",
                    "readme_excerpt": (det.readme_text or "")[:1500] if det else "",
                    "top_issues": [i.title for i in (det.issues or [])[:3]] if det else [],
                    "telegraph_url": telegraph_url,
                    "in_weekly": True,
                    "is_starred": False,
                }
                catalog["items"].insert(0, by_id[rid])

        weekly_record = {
            "date_iso": date_iso,
            "date_label": date_str,
            "intro": week_intro,
            "telegraph_url": telegraph_url,
            "top_count": len(top_reviews),
            "gems_count": len(gem_reviews),
        }
        weekly_list = [w for w in catalog.get("weekly", []) if w.get("date_iso") != date_iso]
        weekly_list.insert(0, weekly_record)

        catalog["updated_at"] = date_str
        catalog["weekly"] = weekly_list[:16]
        self._save_and_export(catalog)
