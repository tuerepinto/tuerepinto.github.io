(() => {
  "use strict";

  const CANONICAL_REGIONS = ["Brasil", "EUA", "Europa", "China", "Global"];
  const REGION_ORDER = Object.fromEntries(CANONICAL_REGIONS.map((r, i) => [r, i]));

  const REGION_ALIASES = {
    brasil: "Brasil",
    brazil: "Brasil",
    br: "Brasil",
    "pt-br": "Brasil",
    eua: "EUA",
    us: "EUA",
    usa: "EUA",
    "estados unidos": "EUA",
    "united states": "EUA",
    "américa do norte": "EUA",
    "america do norte": "EUA",
    europa: "Europa",
    europe: "Europa",
    eu: "Europa",
    ue: "Europa",
    frança: "Europa",
    franca: "Europa",
    france: "Europa",
    alemanha: "Europa",
    germany: "Europa",
    "reino unido": "Europa",
    uk: "Europa",
    china: "China",
    cn: "China",
    global: "Global",
    worldwide: "Global",
    internacional: "Global",
    international: "Global",
    "multi-região": "Global",
    "multi-regiao": "Global",
  };

  const THEME_CYCLE = ["dark", "light", "eink"];
  const THEME_LABELS = {
    dark: "Tema: Escuro",
    light: "Tema: Claro",
    eink: "Tema: Kindle",
  };

  const STORAGE_SAVED = "genai_briefing_saved_v1";
  const STORAGE_THEME = "genai_briefing_theme_v1";

  const state = {
    edition: null,
    items: [],
    categories: [],
    selectedCategory: "all",
    selectedRegion: "all",
    searchQuery: "",
    savedOnly: false,
    layout: "list",
    savedIds: loadSavedIds(),
    toastTimer: null,
  };

  const el = {
    editionSelect: document.getElementById("edition-select"),
    editionMeta: document.getElementById("edition-meta"),
    editionNote: document.getElementById("edition-note"),
    btnSaved: document.getElementById("btn-saved"),
    savedCount: document.getElementById("saved-count"),
    btnExportMd: document.getElementById("btn-export-md"),
    btnPrint: document.getElementById("btn-print"),
    btnTheme: document.getElementById("btn-theme"),
    spotlight: document.getElementById("brazil-spotlight"),
    spotlightCount: document.getElementById("brazil-spotlight-count"),
    spotlightBody: document.getElementById("brazil-spotlight-body"),
    radarSection: document.getElementById("radar-section"),
    radarToggle: document.getElementById("radar-toggle"),
    radarTitle: document.getElementById("radar-title"),
    radarChevron: document.getElementById("radar-chevron"),
    radarBody: document.getElementById("radar-body"),
    radarReleasesCard: document.getElementById("radar-releases-card"),
    radarFinopsCard: document.getElementById("radar-finops-card"),
    radarModelsWrap: document.getElementById("radar-models-wrap"),
    searchInput: document.getElementById("search-input"),
    btnBrazilOnly: document.getElementById("btn-brazil-only"),
    regionFilter: document.getElementById("region-filter"),
    layoutToggle: document.getElementById("layout-toggle"),
    categoryPills: document.getElementById("category-pills"),
    sectionsContainer: document.getElementById("sections-container"),
    emptyState: document.getElementById("empty-state"),
    emptyMessage: document.getElementById("empty-message"),
    btnResetFilters: document.getElementById("btn-reset-filters"),
    drawerBackdrop: document.getElementById("drawer-backdrop"),
    drawer: document.getElementById("drawer"),
    drawerMeta: document.getElementById("drawer-meta"),
    drawerTitle: document.getElementById("drawer-title"),
    drawerClose: document.getElementById("drawer-close"),
    drawerBody: document.getElementById("drawer-body"),
    toast: document.getElementById("toast"),
  };

  function loadSavedIds() {
    try {
      const parsed = JSON.parse(localStorage.getItem(STORAGE_SAVED) || "[]");
      return new Set(Array.isArray(parsed) ? parsed.map(String) : []);
    } catch {
      return new Set();
    }
  }

  function persistSavedIds() {
    try {
      localStorage.setItem(STORAGE_SAVED, JSON.stringify([...state.savedIds]));
    } catch {
      // ignora restrições de storage (modo privado/e-reader antigo)
    }
    el.savedCount.textContent = String(state.savedIds.size);
  }

  function applyTheme(theme) {
    const valid = THEME_CYCLE.includes(theme) ? theme : "dark";
    document.documentElement.dataset.theme = valid;
    el.btnTheme.textContent = THEME_LABELS[valid];
  }

  function initTheme() {
    const params = new URLSearchParams(window.location.search);
    if (params.get("mode") === "eink") {
      applyTheme("eink");
      return;
    }
    try {
      applyTheme(localStorage.getItem(STORAGE_THEME) || "dark");
    } catch {
      applyTheme("dark");
    }
  }

  function cycleTheme() {
    const current = document.documentElement.dataset.theme || "dark";
    const next = THEME_CYCLE[(THEME_CYCLE.indexOf(current) + 1) % THEME_CYCLE.length];
    applyTheme(next);
    try {
      localStorage.setItem(STORAGE_THEME, next);
    } catch {
      // sem persistência
    }
  }

  function normalizeRegions(rawInput) {
    const rawList = Array.isArray(rawInput) ? rawInput : [String(rawInput || "")];
    const found = new Set();

    for (const entry of rawList) {
      const cleaned = String(entry || "").replace(/[()]/g, " / ");
      const parts = cleaned.split(/\s*(?:\/|,|;|\+|\||&|\be\b|\band\b)\s*/i);
      for (const part of parts) {
        const key = part.trim().toLowerCase();
        if (!key) continue;
        if (REGION_ALIASES[key]) found.add(REGION_ALIASES[key]);
      }
    }

    if (found.size === 0) return ["Global"];
    return [...found].sort((a, b) => REGION_ORDER[a] - REGION_ORDER[b]);
  }

  function safeHttpsUrl(rawUrl) {
    try {
      const parsed = new URL(String(rawUrl || ""));
      return parsed.protocol === "https:" ? parsed.href : null;
    } catch {
      return null;
    }
  }

  function showToast(message) {
    el.toast.textContent = message;
    el.toast.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      el.toast.hidden = true;
    }, 2400);
  }

  function makeEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function appendHighlighted(parent, text, query) {
    const content = String(text || "");
    const q = query.trim();
    if (!q) {
      parent.textContent = content;
      return;
    }
    const escaped = q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const regex = new RegExp(`(${escaped})`, "gi");
    const parts = content.split(regex);
    parts.forEach((part, idx) => {
      if (idx % 2 === 1) {
        parent.appendChild(makeEl("mark", "", part));
      } else if (part) {
        parent.appendChild(document.createTextNode(part));
      }
    });
  }

  function makeExternalLink(label, rawUrl, className) {
    const href = safeHttpsUrl(rawUrl);
    if (!href) return makeEl("span", "tag", `${label} (link inválido)`);
    const a = makeEl("a", className || "", label);
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }

  function normalizeItem(raw) {
    const regions = normalizeRegions(
      Array.isArray(raw.regions) && raw.regions.length > 0 ? raw.regions : raw.region
    );
    const categoryAliases = {
      artigos: "artigos-estudos",
      estudos: "artigos-estudos",
      "artigos & estudos": "artigos-estudos",
      "artigos-estudos": "artigos-estudos",
      "cyber security": "cyber-security",
      cybersecurity: "cyber-security",
      "cyber-security": "cyber-security",
    };
    const rawCategory = String(raw.category || raw.section || "").trim().toLowerCase();
    return {
      ...raw,
      category: categoryAliases[rawCategory] || rawCategory,
      regions,
      region: regions.join(" / "),
      is_brazil: raw.is_brazil === true || regions.includes("Brasil"),
      secondary_links: Array.isArray(raw.secondary_links) ? raw.secondary_links : [],
      tags: Array.isArray(raw.tags) ? raw.tags : [],
    };
  }

  function getFilteredItems(options = {}) {
    const ignoreRegion = options.ignoreRegion === true;
    const q = state.searchQuery.trim().toLowerCase();

    return state.items.filter((item) => {
      if (state.selectedCategory !== "all" && item.category !== state.selectedCategory) {
        return false;
      }
      if (!ignoreRegion && state.selectedRegion !== "all") {
        if (!item.regions.includes(state.selectedRegion)) return false;
      }
      if (state.savedOnly && !state.savedIds.has(item.id)) {
        return false;
      }
      if (q) {
        const haystack = [
          item.title,
          item.summary,
          item.source,
          item.region,
          item.regions.join(" "),
          item.tags.join(" "),
        ]
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(q)) return false;
      }
      return true;
    });
  }

  function renderEditionMeta() {
    const meta = state.edition.meta || {};
    const brazilCount = state.items.filter((i) => i.is_brazil).length;
    el.editionMeta.textContent = "";

    const metaTokens = [
      meta.edition_label || "Edição",
      `Público: ${meta.audience || "Arquiteto de IA"}`,
      `Itens: ${state.items.length}`,
      `★ Brasil: ${brazilCount}`,
      `Cobertura: ${CANONICAL_REGIONS.join(" · ")}`,
    ];

    metaTokens.forEach((txt, idx) => {
      const span = makeEl("span", idx === 3 ? "badge badge-brazil" : "", txt);
      el.editionMeta.appendChild(span);
    });

    el.editionNote.textContent = meta.note || "";
  }

  function renderRegionFilter() {
    const previous = state.selectedRegion;
    el.regionFilter.textContent = "";

    const allOpt = makeEl("option", "", `Todas as regiões (${state.items.length})`);
    allOpt.value = "all";
    el.regionFilter.appendChild(allOpt);

    CANONICAL_REGIONS.forEach((region) => {
      const count = state.items.filter((item) => item.regions.includes(region)).length;
      const prefix = region === "Brasil" ? "★ Brasil — Destaque" : region;
      const opt = makeEl("option", "", `${prefix} (${count})`);
      opt.value = region;
      el.regionFilter.appendChild(opt);
    });

    el.regionFilter.value = CANONICAL_REGIONS.includes(previous) ? previous : "all";
    syncBrazilQuickButton();
  }

  function syncBrazilQuickButton() {
    const active = state.selectedRegion === "Brasil";
    el.btnBrazilOnly.classList.toggle("active", active);
    el.btnBrazilOnly.setAttribute("aria-pressed", String(active));
  }

  function renderCategoryPills() {
    el.categoryPills.textContent = "";
    const allPill = makeEl("button", `pill${state.selectedCategory === "all" ? " active" : ""}`);
    allPill.type = "button";
    allPill.setAttribute("role", "tab");
    allPill.setAttribute("aria-selected", String(state.selectedCategory === "all"));
    allPill.appendChild(document.createTextNode("Todas"));
    allPill.appendChild(makeEl("span", "badge-count", String(state.items.length)));
    allPill.addEventListener("click", () => {
      state.selectedCategory = "all";
      renderCategoryPills();
      renderContent();
    });
    el.categoryPills.appendChild(allPill);

    state.categories.forEach((cat) => {
      const count = state.items.filter((i) => i.category === cat.id).length;
      const active = state.selectedCategory === cat.id;
      const pill = makeEl("button", `pill${active ? " active" : ""}`);
      pill.type = "button";
      pill.setAttribute("role", "tab");
      pill.setAttribute("aria-selected", String(active));
      pill.appendChild(document.createTextNode(`${cat.order}. ${cat.label}`));
      pill.appendChild(makeEl("span", "badge-count", String(count)));
      pill.addEventListener("click", () => {
        state.selectedCategory = cat.id;
        renderCategoryPills();
        renderContent();
      });
      el.categoryPills.appendChild(pill);
    });
  }

  function renderBrazilSpotlight() {
    const showBlock = state.selectedRegion === "all" || state.selectedRegion === "Brasil";
    el.spotlight.hidden = !showBlock;
    if (!showBlock) return;

    const brazilItems = getFilteredItems({ ignoreRegion: true }).filter((i) => i.is_brazil);
    el.spotlightCount.textContent =
      brazilItems.length === 1 ? "1 item" : `${brazilItems.length} itens`;
    el.spotlightBody.textContent = "";

    if (brazilItems.length === 0) {
      const totalBrazilInEdition = state.items.filter((i) => i.is_brazil).length;
      const msg =
        totalBrazilInEdition === 0
          ? "Nenhum item do Brasil validado nesta edição. Fontes brasileiras (AWS Brasil, Google Brasil, Teletime e Mobile Time) já estão configuradas no pipeline para as próximas coletas das 06:00."
          : "Nenhum item do Brasil corresponde à busca ou categoria selecionada.";
      el.spotlightBody.appendChild(makeEl("p", "brazil-empty", msg));
      return;
    }

    const list = makeEl("div", "brazil-spotlight-list");
    brazilItems.forEach((item) => {
      const chip = makeEl("div", "brazil-spotlight-item");
      const meta = makeEl("div", "card-meta");
      meta.appendChild(makeEl("span", "badge badge-brazil", "★ Brasil"));
      meta.appendChild(makeEl("span", "", item.date_label));
      meta.appendChild(makeEl("span", "", item.source));

      const btn = makeEl("button", "card-title-btn brazil-spotlight-link");
      btn.type = "button";
      appendHighlighted(btn, item.title, state.searchQuery);
      btn.addEventListener("click", () => openDrawer(item));

      chip.append(meta, btn);
      list.appendChild(chip);
    });
    el.spotlightBody.appendChild(list);
  }

  function renderRadar() {
    const radar = state.edition.radar;
    if (!radar || Object.keys(radar).length === 0) {
      el.radarSection.hidden = true;
      return;
    }
    el.radarSection.hidden = false;
    el.radarTitle.textContent = radar.title || "Radar de Sinais";

    // Gráfico SVG de lançamentos por trimestre
    el.radarReleasesCard.textContent = "";
    const rel = radar.releases_by_quarter;
    if (rel && Array.isArray(rel.series)) {
      el.radarReleasesCard.appendChild(makeEl("h3", "", "Lançamentos de modelos por trimestre"));
      el.radarReleasesCard.appendChild(makeEl("div", "panel-source", rel.source || ""));

      const svgNS = "[http://www.w3.org/2000/svg](http://www.w3.org/2000/svg)";
      const svg = document.createElementNS(svgNS, "svg");
      svg.setAttribute("viewBox", "0 0 360 180");
      svg.setAttribute("class", "quarter-chart");
      svg.setAttribute("role", "img");
      svg.setAttribute("aria-label", "Gráfico de lançamentos de modelos por trimestre");

      const maxVal = Math.max(...rel.series.map((s) => Number(s.count) || 0), 1);
      const barWidth = 68;
      const gap = 36;
      const startX = 42;
      const baseY = 144;
      const maxH = 112;

      rel.series.forEach((point, i) => {
        const val = Number(point.count) || 0;
        const h = Math.max((val / maxVal) * maxH, 4);
        const x = startX + i * (barWidth + gap);
        const y = baseY - h;

        const rect = document.createElementNS(svgNS, "rect");
        rect.setAttribute("x", String(x));
        rect.setAttribute("y", String(y));
        rect.setAttribute("width", String(barWidth));
        rect.setAttribute("height", String(h));
        rect.setAttribute("rx", "4");
        rect.setAttribute("fill", "var(--accent)");
        svg.appendChild(rect);

        const labelVal = document.createElementNS(svgNS, "text");
        labelVal.setAttribute("x", String(x + barWidth / 2));
        labelVal.setAttribute("y", String(y - 8));
        labelVal.setAttribute("text-anchor", "middle");
        labelVal.setAttribute("fill", "var(--text-primary)");
        labelVal.setAttribute("font-size", "13");
        labelVal.setAttribute("font-weight", "700");
        labelVal.textContent = String(val);
        svg.appendChild(labelVal);

        const labelQ = document.createElementNS(svgNS, "text");
        labelQ.setAttribute("x", String(x + barWidth / 2));
        labelQ.setAttribute("y", String(baseY + 20));
        labelQ.setAttribute("text-anchor", "middle");
        labelQ.setAttribute("fill", "var(--text-muted)");
        labelQ.setAttribute("font-size", "11");
        labelQ.textContent = String(point.quarter || "");
        svg.appendChild(labelQ);
      });

      el.radarReleasesCard.appendChild(svg);

      if (Array.isArray(rel.highlights) && rel.highlights.length > 0) {
        const ul = makeEl("ul", "radar-highlights");
        rel.highlights.forEach((h) => ul.appendChild(makeEl("li", "", h)));
        el.radarReleasesCard.appendChild(ul);
      }
    }

    // Barras FinOps
    el.radarFinopsCard.textContent = "";
    const fin = radar.finops_agentic_ai;
    if (fin && Array.isArray(fin.metrics)) {
      el.radarFinopsCard.appendChild(makeEl("h3", "", "FinOps em IA Agêntica"));
      el.radarFinopsCard.appendChild(makeEl("div", "panel-source", fin.source || ""));

      const list = makeEl("div", "bar-list");
      fin.metrics.forEach((m) => {
        const pct = Math.max(0, Math.min(100, Number(m.percent) || 0));
        const row = makeEl("div", "bar-row");
        const head = makeEl("div", "bar-head");
        head.appendChild(makeEl("span", "", m.label || ""));
        head.appendChild(makeEl("span", "mono", `${pct}%`));
        const track = makeEl("div", "bar-track");
        const fill = makeEl("div", `bar-fill ${m.tone || ""}`);
        fill.style.width = `${pct}%`;
        track.appendChild(fill);
        row.append(head, track);
        list.appendChild(row);
      });
      el.radarFinopsCard.appendChild(list);
    }

    // Tabela de modelos com região normalizada (destacando Brasil)
    el.radarModelsWrap.textContent = "";
    const models = radar.models_comparison;
    if (Array.isArray(models) && models.length > 0) {
      const table = makeEl("table", "models-table");
      const thead = makeEl("thead");
      const headRow = makeEl("tr");
      ["Modelo", "Provedor", "Região", "Parâmetros", "Contexto", "Licença", "Preço", "Destaque"].forEach(
        (col) => headRow.appendChild(makeEl("th", "", col))
      );
      thead.appendChild(headRow);
      table.appendChild(thead);

      const tbody = makeEl("tbody");
      models.forEach((m) => {
        const tr = makeEl("tr");
        const regions = normalizeRegions(m.regions || m.region);
        tr.appendChild(makeEl("td", "mono", m.model || ""));
        tr.appendChild(makeEl("td", "", m.provider || ""));

        const regTd = makeEl("td");
        regions.forEach((r) => {
          const isBr = r === "Brasil";
          regTd.appendChild(makeEl("span", isBr ? "badge badge-brazil" : "badge", isBr ? "★ Brasil" : r));
          regTd.appendChild(document.createTextNode(" "));
        });
        tr.appendChild(regTd);

        tr.appendChild(makeEl("td", "", m.params || ""));
        tr.appendChild(makeEl("td", "", m.context || ""));
        tr.appendChild(makeEl("td", "", m.license || ""));
        tr.appendChild(makeEl("td", "", m.pricing || ""));
        tr.appendChild(makeEl("td", "", m.highlight || ""));
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      el.radarModelsWrap.appendChild(table);
    }
  }

  function buildCard(item) {
    const card = makeEl("article", `card${item.is_brazil ? " is-brazil" : ""}`);
    card.id = `card-${item.id}`;

    const meta = makeEl("div", "card-meta");
    item.regions.forEach((r) => {
      const isBr = r === "Brasil";
      meta.appendChild(makeEl("span", isBr ? "badge badge-brazil" : "badge", isBr ? "★ Brasil" : r));
    });
    meta.appendChild(makeEl("span", "badge badge-accent", item.source));
    meta.appendChild(makeEl("span", "", item.date_label));

    const title = makeEl("h3", "card-title");
    const titleBtn = makeEl("button", "card-title-btn");
    titleBtn.type = "button";
    appendHighlighted(titleBtn, item.title, state.searchQuery);
    titleBtn.addEventListener("click", () => openDrawer(item));
    title.appendChild(titleBtn);

    const summary = makeEl("p", "card-summary");
    appendHighlighted(summary, item.summary, state.searchQuery);

    const tags = makeEl("div", "card-tags");
    item.tags.forEach((t) => tags.appendChild(makeEl("span", "tag", t)));

    const footer = makeEl("div", "card-footer");
    const links = makeEl("div", "card-links");
    links.appendChild(makeExternalLink("Fonte oficial ↗", item.url));
    item.secondary_links.forEach((sec) => {
      links.appendChild(makeExternalLink(`${sec.label} ↗`, sec.url));
    });

    const actions = makeEl("div", "card-actions");
    const isSaved = state.savedIds.has(item.id);
    const saveBtn = makeEl("button", `btn${isSaved ? " btn-accent" : ""}`, isSaved ? "Salvo" : "Salvar");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", () => {
      if (state.savedIds.has(item.id)) {
        state.savedIds.delete(item.id);
        showToast("Removido dos salvos.");
      } else {
        state.savedIds.add(item.id);
        showToast("Salvo localmente.");
      }
      persistSavedIds();
      renderContent();
    });

    const copyBtn = makeEl("button", "btn", "Copiar");
    copyBtn.type = "button";
    copyBtn.addEventListener("click", async () => {
      const text = `${item.title} (${item.region} · ${item.source})\n${item.summary}\n${item.url}`;
      try {
        await navigator.clipboard.writeText(text);
        showToast("Resumo e link copiados.");
      } catch {
        showToast("Não foi possível acessar a área de transferência.");
      }
    });

    actions.append(saveBtn, copyBtn);
    footer.append(links, actions);
    card.append(meta, title, summary, tags, footer);
    return card;
  }

  function renderContent() {
    renderBrazilSpotlight();
    const filtered = getFilteredItems();
    el.sectionsContainer.textContent = "";

    if (filtered.length === 0) {
      el.emptyState.hidden = false;
      if (state.selectedRegion === "Brasil") {
        el.emptyMessage.textContent =
          "Nenhum item do Brasil validado para os filtros atuais. Use 'Limpar filtros' para ver as demais regiões.";
      } else {
        el.emptyMessage.textContent = "Nenhum item encontrado com os filtros atuais.";
      }
      return;
    }

    el.emptyState.hidden = true;
    const containerClass = state.layout === "grid" ? "items-grid" : "items-list";

    state.categories.forEach((cat) => {
      const catItems = filtered
        .filter((i) => i.category === cat.id)
        .sort((a, b) => Number(b.is_brazil) - Number(a.is_brazil));
      if (catItems.length === 0) return;

      const section = makeEl("section", "briefing-section");
      const header = makeEl("div", "section-header");
      const h2 = makeEl("h2", "section-title");
      h2.appendChild(makeEl("span", "section-num", `${cat.order}.`));
      h2.appendChild(document.createTextNode(cat.label));
      header.append(h2, makeEl("span", "section-sub", cat.subtitle || ""));

      const list = makeEl("div", containerClass);
      catItems.forEach((item) => list.appendChild(buildCard(item)));
      section.append(header, list);
      el.sectionsContainer.appendChild(section);
    });
  }

  function openDrawer(item) {
    el.drawerMeta.textContent = "";
    item.regions.forEach((r) => {
      const isBr = r === "Brasil";
      el.drawerMeta.appendChild(makeEl("span", isBr ? "badge badge-brazil" : "badge", isBr ? "★ Brasil" : r));
    });
    el.drawerMeta.appendChild(makeEl("span", "badge badge-accent", item.source));
    el.drawerMeta.appendChild(makeEl("span", "", item.date_label));

    el.drawerTitle.textContent = item.title;
    el.drawerBody.textContent = "";
    el.drawerBody.appendChild(makeEl("p", "", item.summary));

    const tags = makeEl("div", "card-tags");
    item.tags.forEach((t) => tags.appendChild(makeEl("span", "tag", t)));
    el.drawerBody.appendChild(tags);

    const linksWrap = makeEl("div", "card-links");
    linksWrap.appendChild(makeExternalLink("Abrir fonte oficial ↗", item.url, "btn btn-accent"));
    item.secondary_links.forEach((sec) => {
      linksWrap.appendChild(makeExternalLink(`${sec.label} ↗`, sec.url, "btn"));
    });
    el.drawerBody.appendChild(linksWrap);

    el.drawerBackdrop.hidden = false;
    el.drawer.hidden = false;
  }

  function closeDrawer() {
    el.drawer.hidden = true;
    el.drawerBackdrop.hidden = true;
  }

  function exportMarkdown() {
    if (!state.edition) return;
    const meta = state.edition.meta || {};
    const lines = [
      `# One-Page GenAI — ${meta.edition_label || ""}`,
      "",
      `**Público:** ${meta.audience || "Arquiteto de Sistemas especialista em IA"}`,
      `**Cobertura:** ${CANONICAL_REGIONS.join(", ")}`,
      "",
    ];

    const brazilItems = state.items.filter((i) => i.is_brazil);
    if (brazilItems.length > 0) {
      lines.push("## ★ Destaque — Brasil");
      brazilItems.forEach((i) => {
        lines.push(`- **${i.title}** (*${i.date_label} — ${i.source}*): ${i.summary} — ${i.url}`);
      });
      lines.push("");
    }

    state.categories.forEach((cat) => {
      const catItems = state.items.filter((i) => i.category === cat.id);
      lines.push(`## ${cat.order}. ${cat.label}`);
      if (catItems.length === 0) {
        lines.push("- *Sem itens validados nesta categoria.*");
      } else {
        catItems.forEach((i) => {
          const prefix = i.is_brazil ? "[★ Brasil] " : "";
          lines.push(`- ${prefix}**${i.title}** (*${i.date_label} — ${i.region} · ${i.source}*): ${i.summary} — ${i.url}`);
        });
      }
      lines.push("");
    });

    const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `briefing-genai-${meta.edition_date || "edicao"}.md`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showToast("Arquivo Markdown exportado.");
  }

  async function loadEdition(path) {
    try {
      const res = await fetch(path, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      state.edition = data;
      const categoryAliases = {
        artigos: "artigos-estudos",
        estudos: "artigos-estudos",
        "artigos & estudos": "artigos-estudos",
        "artigos-estudos": "artigos-estudos",
        "cyber security": "cyber-security",
        cybersecurity: "cyber-security",
        "cyber-security": "cyber-security",
      };
      const normalizedCategories = new Map();
      (Array.isArray(data.categories) ? data.categories : [])
        .slice()
        .sort((a, b) => Number(a.order) - Number(b.order))
        .forEach((category) => {
          const rawId = String(category.id || "").trim().toLowerCase();
          const id = categoryAliases[rawId] || rawId;
          if (normalizedCategories.has(id)) return;
          const isArticles = id === "artigos-estudos";
          const isCyber = id === "cyber-security";
          normalizedCategories.set(id, {
            ...category,
            id,
            label: isArticles ? "Artigos & Estudos" : isCyber ? "Cyber Security" : category.label,
            subtitle: isArticles
              ? "Relatos de engenharia, papers e whitepapers"
              : isCyber
                ? "Segurança, privacidade e ameaças"
                : category.subtitle,
          });
        });
      state.categories = Array.from(normalizedCategories.values());
      state.items = Array.isArray(data.items) ? data.items.map(normalizeItem) : [];

      renderEditionMeta();
      renderRadar();
      renderRegionFilter();
      renderCategoryPills();
      renderContent();
    } catch (err) {
      el.editionNote.textContent =
        `Erro ao carregar ${path} (${err.message}). Se estiver testando localmente, rode "python -m http.server".`;
    }
  }

  async function loadManifest() {
    try {
      const res = await fetch("./data/manifest.json", { cache: "no-store" });
      if (!res.ok) return;
      const manifest = await res.json();
      if (!Array.isArray(manifest.editions) || manifest.editions.length === 0) return;

      el.editionSelect.textContent = "";
      manifest.editions.forEach((ed) => {
        const brTag = ed.brazil_count > 0 ? ` · ★ ${ed.brazil_count} BR` : "";
        const opt = makeEl("option", "", `${ed.label || ed.date} (${ed.item_count}${brTag})`);
        opt.value = ed.path || "./data/latest.json";
        el.editionSelect.appendChild(opt);
      });
    } catch {
      // mantém fallback ./data/latest.json
    }
  }

  function bindEvents() {
    el.btnTheme.addEventListener("click", cycleTheme);
    el.editionSelect.addEventListener("change", (e) => loadEdition(e.target.value));

    el.searchInput.addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      renderContent();
    });

    el.regionFilter.addEventListener("change", (e) => {
      state.selectedRegion = e.target.value;
      syncBrazilQuickButton();
      renderContent();
    });

    el.btnBrazilOnly.addEventListener("click", () => {
      state.selectedRegion = state.selectedRegion === "Brasil" ? "all" : "Brasil";
      el.regionFilter.value = state.selectedRegion;
      syncBrazilQuickButton();
      renderContent();
    });

    el.layoutToggle.addEventListener("click", () => {
      state.layout = state.layout === "list" ? "grid" : "list";
      el.layoutToggle.textContent =
        state.layout === "grid" ? "Visualização: Grade" : "Visualização: Lista";
      el.layoutToggle.setAttribute("aria-pressed", String(state.layout === "grid"));
      renderContent();
    });

    el.btnSaved.addEventListener("click", () => {
      state.savedOnly = !state.savedOnly;
      el.btnSaved.classList.toggle("btn-accent", state.savedOnly);
      el.btnSaved.setAttribute("aria-pressed", String(state.savedOnly));
      renderContent();
    });

    el.btnExportMd.addEventListener("click", exportMarkdown);
    el.btnPrint.addEventListener("click", () => window.print());

    el.radarToggle.addEventListener("click", () => {
      const open = el.radarBody.hidden;
      el.radarBody.hidden = !open;
      el.radarToggle.setAttribute("aria-expanded", String(open));
      el.radarChevron.textContent = open ? "Recolher −" : "Expandir +";
    });

    el.btnResetFilters.addEventListener("click", () => {
      state.selectedCategory = "all";
      state.selectedRegion = "all";
      state.searchQuery = "";
      state.savedOnly = false;
      el.searchInput.value = "";
      el.regionFilter.value = "all";
      el.btnSaved.classList.remove("btn-accent");
      el.btnSaved.setAttribute("aria-pressed", "false");
      syncBrazilQuickButton();
      renderCategoryPills();
      renderContent();
    });

    el.drawerClose.addEventListener("click", closeDrawer);
    el.drawerBackdrop.addEventListener("click", closeDrawer);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeDrawer();
    });
  }

  initTheme();
  persistSavedIds();
  bindEvents();
  loadManifest().finally(() => loadEdition("./data/latest.json"));
})();