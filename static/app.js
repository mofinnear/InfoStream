const PAGE_SIZE_OPTIONS = [10, 20, 50, 100];
const storedPageSize = Number(localStorage.getItem("infostream-page-size"));

const state = {
  status: "pending",
  media: "all",
  tone: "all",
  source: "",
  sourceGroup: "",
  sourceGroupSources: [],
  category: "",
  date: "",
  tag: "",
  calendarMonth: `${new Date().getFullYear()}-${String(new Date().getMonth() + 1).padStart(2, "0")}`,
  q: "",
  page: 1,
  pageSize: PAGE_SIZE_OPTIONS.includes(storedPageSize) ? storedPageSize : 20,
  total: 0,
  pageCount: 1,
  items: [],
  stats: null,
  calendar: null,
};

let itemsRequestSequence = 0;
let itemsRequestController = null;
let searchDebounceTimer = 0;

const DISPLAY_SETTINGS_KEY = "infostream-display-settings";
const DISPLAY_DEFAULTS = {
  font: "system",
  bodySize: 13,
  titleSize: 34,
  menuSize: 12,
};
const DISPLAY_FONTS = {
  system: "Inter, ui-sans-serif, -apple-system, BlinkMacSystemFont, \"SF Pro Text\", \"PingFang SC\", \"Microsoft YaHei\", sans-serif",
  pingfang: "\"PingFang SC\", \"Hiragino Sans GB\", \"Microsoft YaHei\", sans-serif",
  serif: "\"Songti SC\", STSong, \"Noto Serif CJK SC\", serif",
  mono: "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
};

function loadDisplaySettings() {
  try {
    const saved = JSON.parse(localStorage.getItem(DISPLAY_SETTINGS_KEY) || "{}");
    return {
      font: DISPLAY_FONTS[saved?.font] ? saved.font : DISPLAY_DEFAULTS.font,
      bodySize: [12, 13, 15, 17, 19].includes(Number(saved?.bodySize)) ? Number(saved.bodySize) : DISPLAY_DEFAULTS.bodySize,
      titleSize: [30, 34, 38, 42].includes(Number(saved?.titleSize)) ? Number(saved.titleSize) : DISPLAY_DEFAULTS.titleSize,
      menuSize: [11, 12, 13, 14].includes(Number(saved?.menuSize)) ? Number(saved.menuSize) : DISPLAY_DEFAULTS.menuSize,
    };
  } catch (error) {
    return { ...DISPLAY_DEFAULTS };
  }
}

let displaySettings = loadDisplaySettings();

function applyDisplaySettings(nextSettings, persist = true) {
  displaySettings = {
    ...DISPLAY_DEFAULTS,
    ...nextSettings,
  };
  const root = document.documentElement;
  root.style.setProperty("--user-font-family", DISPLAY_FONTS[displaySettings.font] || DISPLAY_FONTS.system);
  root.style.setProperty("--user-body-size", `${displaySettings.bodySize}px`);
  root.style.setProperty("--user-title-size", `${displaySettings.titleSize}px`);
  root.style.setProperty("--user-menu-size", `${displaySettings.menuSize}px`);
  if (persist) localStorage.setItem(DISPLAY_SETTINGS_KEY, JSON.stringify(displaySettings));
  const fields = {
    "#settings-font": displaySettings.font,
    "#settings-body-size": String(displaySettings.bodySize),
    "#settings-title-size": String(displaySettings.titleSize),
    "#settings-menu-size": String(displaySettings.menuSize),
  };
  Object.entries(fields).forEach(([selector, value]) => {
    const field = $(selector);
    if (field) field.value = value;
  });
}

const SOURCE_GROUP_META = [
  { id: "platforms", label: "来源平台", description: "知乎、X、Reddit、Hacker News 等实际信息来源" },
];

let CATEGORY_META = [];
let PUBLIC_FEATURES = { resolveXMedia: false };

const SOURCE_GROUP_PREFS_KEY = "infostream-source-group-prefs";
const SOURCE_PANEL_COLLAPSED_KEY = "infostream-source-panel-collapsed";
const CATEGORY_PANEL_COLLAPSED_KEY = "infostream-category-panel-collapsed";
const CALENDAR_PANEL_COLLAPSED_KEY = "infostream-calendar-panel-collapsed";
const INFO_PANEL_COLLAPSED_KEY = "infostream-info-panel-collapsed";
const VIEW_PANEL_COLLAPSED_KEY = "infostream-view-panel-collapsed";

function loadSourceGroupPrefs() {
  const fallback = { names: {}, custom: [], hidden: [], assignments: {} };
  try {
    const parsed = JSON.parse(localStorage.getItem(SOURCE_GROUP_PREFS_KEY) || "{}");
    return {
      names: parsed && parsed.names && typeof parsed.names === "object" ? parsed.names : {},
      custom: Array.isArray(parsed?.custom) ? parsed.custom.filter((group) => group && group.id && group.label) : [],
      hidden: Array.isArray(parsed?.hidden) ? parsed.hidden.filter(Boolean) : [],
      assignments: parsed && parsed.assignments && typeof parsed.assignments === "object" ? parsed.assignments : {},
    };
  } catch (error) {
    return fallback;
  }
}

let sourceGroupPrefs = loadSourceGroupPrefs();

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function formatDate(value) {
  if (!value) return "时间未知";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value.replace("T", " ").slice(0, 16);
  return new Intl.DateTimeFormat("zh-CN", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(date);
}

function cleanDisplayTitle(value) {
  let title = String(value || "").trim();
  title = title.replace(/^[A-Z]{1,5}-\d+\s*[·•|｜:：-]\s*/i, "");
  title = title.replace(/^(今天待观察|今日待观察|雪球今日话题|知乎热搜|今日话题|热搜)\s*[：:·-]\s*/, "");
  title = title.replace(/\s+(发布线索|模型线索|线索)$/, "");
  return title || "未命名条目";
}

function safeHttpUrl(value) {
  const raw = String(value || "").trim();
  if (!raw || /[\u0000-\u0020]/.test(raw)) return "";
  try {
    const parsed = new URL(raw);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : "";
  } catch (error) {
    return "";
  }
}

function hashColor(value) {
  let hash = 0;
  for (let index = 0; index < value.length; index += 1) hash = value.charCodeAt(index) + ((hash << 5) - hash);
  const palette = ["#6f74ff", "#2ca58d", "#e09f3e", "#c44d58", "#3f88c5", "#9b5de5"];
  return palette[Math.abs(hash) % palette.length];
}

function sourceGroupId(source) {
  return "platforms";
}

function sourceGroupMeta(groupId) {
  return allSourceGroupMeta().find((group) => group.id === groupId) || allSourceGroupMeta().find((group) => group.id === "other");
}

function allSourceGroupMeta() {
  const defaults = SOURCE_GROUP_META.map((group) => ({
    ...group,
    label: sourceGroupPrefs.names[group.id] || group.label,
  }));
  const custom = sourceGroupPrefs.custom.map((group) => ({ ...group, custom: true }));
  return [...defaults, ...custom];
}

function visibleSourceGroupMeta() {
  return allSourceGroupMeta().filter((group) => !sourceGroupPrefs.hidden.includes(group.id));
}

function categoryMeta(categoryId) {
  return CATEGORY_META.find((category) => category.id === categoryId) || { id: categoryId, label: categoryId, description: "" };
}

function saveSourceGroupPrefs() {
  localStorage.setItem(SOURCE_GROUP_PREFS_KEY, JSON.stringify(sourceGroupPrefs));
}

function refreshSourceList() {
  const sourceList = $("#source-list");
  if (!sourceList || !state.stats) return;
  sourceList.replaceChildren();
  renderSourceGroups(state.stats.sources || [], sourceList);
}

function setText(element, text) {
  element.textContent = text || "";
}

function resetPaging() {
  state.page = 1;
}

async function request(url, options = {}) {
  const response = await fetch(url, { headers: { "Content-Type": "application/json" }, ...options });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "请求失败");
  return payload;
}

async function loadPublicConfig() {
  const config = await request("/api/config/public");
  CATEGORY_META = Array.isArray(config.categories) ? config.categories : [];
  PUBLIC_FEATURES = { resolveXMedia: config.features?.resolve_x_media === true };
}

async function loadStats() {
  state.stats = await request("/api/stats");
  const counts = state.stats.counts || {};
  setText($("#count-pending"), counts.pending || 0);
  setText($("#count-scored"), state.stats.scored || 0);
  setText($("#count-total"), state.stats.total || 0);
  setText($("#count-keep"), counts.keep || 0);
  setText($("#count-watch"), counts.watch || 0);
  setText($("#count-discard"), counts.discard || 0);
  setText($("#count-media"), state.stats.media || 0);
  setText($("#stat-total"), state.stats.total || 0);
  setText($("#stat-pending"), counts.pending || 0);
  setText($("#stat-media"), state.stats.media || 0);
  setText($("#stat-feedback"), state.stats.feedback || 0);

  const sourceList = $("#source-list");
  sourceList.replaceChildren();
  renderSourceGroups(state.stats.sources || [], sourceList);
  const categoryList = $("#category-list");
  categoryList.replaceChildren();
  renderCategories(state.stats.categories || [], categoryList);
}

function renderSourceGroups(entries, root) {
  const groupDefinitions = visibleSourceGroupMeta();
  const grouped = new Map(groupDefinitions.map((group) => [group.id, []]));
  entries.forEach((entry) => {
    const assignedGroup = sourceGroupPrefs.assignments[entry.source] || entry.group || sourceGroupId(entry.source);
    const groupId = grouped.has(assignedGroup) ? assignedGroup : "other";
    if (grouped.has(groupId)) grouped.get(groupId).push(entry);
  });

  groupDefinitions.forEach((groupMeta) => {
    const groupEntries = grouped.get(groupMeta.id) || [];
    if (!groupEntries.length && !groupMeta.custom) return;
    groupEntries.sort((left, right) => {
      const countDifference = Number(right.count || 0) - Number(left.count || 0);
      return countDifference || String(left.source).localeCompare(String(right.source), "zh-CN");
    });

    const group = document.createElement("section");
    group.className = "source-group";
    const groupHeading = document.createElement("div");
    groupHeading.className = "source-group-heading";
    const groupButton = document.createElement("button");
    groupButton.className = `source-group-button${state.sourceGroup === groupMeta.id ? " active" : ""}`;
    groupButton.dataset.sourceGroup = groupMeta.id;
    groupButton.type = "button";
    const caret = document.createElement("span");
    caret.className = "source-group-caret";
    caret.textContent = "⌄";
    const groupName = document.createElement("span");
    groupName.className = "source-group-name";
    groupName.textContent = groupMeta.label;
    const groupCount = document.createElement("span");
    groupCount.className = "source-group-count";
    groupCount.textContent = groupEntries.reduce((total, entry) => total + Number(entry.count || 0), 0);
    groupButton.append(caret, groupName, groupCount);
    groupButton.setAttribute("aria-expanded", groupMeta.id === "platforms" || state.sourceGroup === groupMeta.id ? "true" : "false");
    groupButton.title = `展开或收起${groupMeta.description}`;
    groupButton.addEventListener("click", () => {
      const collapsed = group.classList.toggle("collapsed");
      groupButton.setAttribute("aria-expanded", String(!collapsed));
    });
    groupButton.addEventListener("contextmenu", (event) => openSourceGroupMenu(event, groupMeta));

    const filterButton = document.createElement("button");
    filterButton.className = "source-group-filter";
    filterButton.type = "button";
    filterButton.textContent = "⌕";
    filterButton.title = `只看${groupMeta.description}`;
    filterButton.setAttribute("aria-label", `只看${groupMeta.label}`);
    filterButton.addEventListener("click", () => {
      state.source = "";
      state.sourceGroup = groupMeta.id;
      state.sourceGroupSources = groupEntries.map((entry) => entry.source);
      state.category = "";
      state.status = "all";
      state.media = "all";
      state.tone = "all";
      resetPaging();
      updateViewChrome();
      loadItems();
    });
    groupHeading.append(groupButton, filterButton);
    if (groupMeta.id === "platforms") groupHeading.classList.add("hidden");
    group.appendChild(groupHeading);
    if (groupMeta.id !== "platforms" && state.sourceGroup !== groupMeta.id) group.classList.add("collapsed");

    const sourceItems = document.createElement("div");
    sourceItems.className = "source-group-items";
    groupEntries.forEach((entry) => {
      const button = document.createElement("button");
      button.className = `source-button${state.source === entry.source ? " active" : ""}`;
      button.dataset.source = entry.source;
      const dot = document.createElement("span");
      dot.className = "source-dot";
      dot.style.background = hashColor(entry.source);
      const name = document.createElement("span");
      name.className = "source-name-sidebar";
      name.textContent = entry.source;
      const count = document.createElement("span");
      count.className = "source-count";
      count.textContent = entry.count;
      button.append(dot, name, count);
      button.addEventListener("click", () => {
        state.source = entry.source;
        state.sourceGroup = "";
        state.sourceGroupSources = [];
        state.category = "";
        state.status = "all";
        state.media = "all";
        state.tone = "all";
        resetPaging();
        updateViewChrome();
        loadItems();
      });
      button.addEventListener("contextmenu", (event) => openSourceEntryMenu(event, entry, groupMeta.id));
      sourceItems.appendChild(button);
    });
    group.appendChild(sourceItems);
    root.appendChild(group);
  });
}

function renderCategories(entries, root) {
  const counts = new Map(entries.map((entry) => [entry.id, Number(entry.count || 0)]));
  CATEGORY_META.forEach((category) => {
    const count = counts.get(category.id) || 0;
    if (!count) return;
    const button = document.createElement("button");
    button.className = `category-button${state.category === category.id ? " active" : ""}`;
    button.type = "button";
    button.title = category.description;
    const dot = document.createElement("span");
    dot.className = `category-dot category-${category.id}`;
    const name = document.createElement("span");
    name.className = "category-name";
    name.textContent = category.label;
    const countElement = document.createElement("span");
    countElement.className = "category-count";
    countElement.textContent = count;
    button.append(dot, name, countElement);
    button.addEventListener("click", () => {
      state.category = category.id;
      state.source = "";
      state.sourceGroup = "";
      state.sourceGroupSources = [];
      state.status = "all";
      state.media = "all";
      state.tone = "all";
      resetPaging();
      updateViewChrome();
      loadItems();
    });
    root.appendChild(button);
  });
}

function dateKey(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function monthKey(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
}

function monthLabel(value) {
  const [year, month] = String(value || "").split("-").map(Number);
  return year && month ? `${year}年${month}月` : "日期筛选";
}

function renderTagOptions(entries = []) {
  const select = $("#tag-filter");
  if (!select) return;
  select.replaceChildren();
  const allOption = document.createElement("option");
  allOption.value = "";
  allOption.textContent = "全部标签";
  select.appendChild(allOption);
  entries.forEach((entry) => {
    const option = document.createElement("option");
    option.value = entry.label;
    option.textContent = `${entry.label} · ${entry.count}`;
    select.appendChild(option);
  });
  select.value = state.tag;
}

function renderCalendar(payload = state.calendar) {
  const grid = $("#calendar-grid");
  if (!grid) return;
  const [year, month] = String(state.calendarMonth).split("-").map(Number);
  if (!year || !month) return;
  setText($("#calendar-month"), monthLabel(state.calendarMonth));
  grid.replaceChildren();
  const firstDay = new Date(year, month - 1, 1);
  const offset = (firstDay.getDay() + 6) % 7;
  const daysInMonth = new Date(year, month, 0).getDate();
  const previousMonthDays = new Date(year, month - 1, 0).getDate();
  const counts = payload?.days || {};

  for (let index = 0; index < 42; index += 1) {
    const dayNumber = index - offset + 1;
    const date = new Date(year, month - 1, dayNumber);
    const key = dateKey(date);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "calendar-day";
    if (dayNumber < 1 || dayNumber > daysInMonth) button.classList.add("outside");
    if (state.date === key) button.classList.add("selected");
    if (key === dateKey(new Date())) button.classList.add("today");
    const count = Number(counts[key] || 0);
    if (count) button.classList.add("has-items");
    const number = document.createElement("span");
    number.className = "calendar-day-number";
    number.textContent = String(dayNumber < 1 ? previousMonthDays + dayNumber : dayNumber > daysInMonth ? dayNumber - daysInMonth : dayNumber);
    button.appendChild(number);
    if (count) {
      const dot = document.createElement("span");
      dot.className = "calendar-day-dot";
      dot.title = `${count} 条信息`;
      button.appendChild(dot);
    }
    button.title = `${key}${count ? ` · ${count} 条信息` : ""}`;
    button.addEventListener("click", () => {
      if (dayNumber < 1 || dayNumber > daysInMonth) {
        state.calendarMonth = monthKey(date);
        loadCalendar();
      }
      state.date = key;
      state.status = "all";
      resetPaging();
      updateViewChrome();
      renderCalendar();
      loadItems();
    });
    grid.appendChild(button);
  }
  const clearButton = $("#clear-filters");
  clearButton?.classList.toggle("hidden", !state.date && !state.tag);
}

async function loadCalendar() {
  try {
    const payload = await request(`/api/calendar?month=${encodeURIComponent(state.calendarMonth)}`);
    state.calendar = payload;
    renderTagOptions(payload.tags || []);
    renderCalendar(payload);
  } catch (error) {
    showToast(error.message, "error");
  }
}

let sourceContextMenu;

function closeSourceContextMenu() {
  if (sourceContextMenu) sourceContextMenu.classList.add("hidden");
}

function showSourceContextMenu(event, actions) {
  event.preventDefault();
  event.stopPropagation();
  if (!sourceContextMenu) {
    sourceContextMenu = document.createElement("div");
    sourceContextMenu.id = "source-context-menu";
    sourceContextMenu.className = "source-context-menu hidden";
    sourceContextMenu.setAttribute("role", "menu");
    document.body.appendChild(sourceContextMenu);
  }
  sourceContextMenu.replaceChildren();
  actions.forEach((action) => {
    if (action.separator) {
      const separator = document.createElement("div");
      separator.className = "source-context-separator";
      sourceContextMenu.appendChild(separator);
      return;
    }
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = action.label;
    if (action.danger) button.classList.add("danger");
    button.addEventListener("click", () => {
      closeSourceContextMenu();
      action.run();
    });
    sourceContextMenu.appendChild(button);
  });
  sourceContextMenu.classList.remove("hidden");
  const left = Math.min(event.clientX, window.innerWidth - sourceContextMenu.offsetWidth - 8);
  const top = Math.min(event.clientY, window.innerHeight - sourceContextMenu.offsetHeight - 8);
  sourceContextMenu.style.left = `${Math.max(8, left)}px`;
  sourceContextMenu.style.top = `${Math.max(8, top)}px`;
}

function addCustomSourceGroup() {
  const label = window.prompt("新分组名称", "我的来源");
  if (!label || !label.trim()) return;
  const id = `custom-${Date.now()}`;
  sourceGroupPrefs.custom.push({ id, label: label.trim(), description: "自定义来源分组", custom: true });
  saveSourceGroupPrefs();
  refreshSourceList();
}

function renameSourceGroup(groupMeta) {
  const label = window.prompt("重命名分组", groupMeta.label);
  if (!label || !label.trim() || label.trim() === groupMeta.label) return;
  if (groupMeta.custom) {
    const custom = sourceGroupPrefs.custom.find((group) => group.id === groupMeta.id);
    if (custom) custom.label = label.trim();
  } else {
    sourceGroupPrefs.names[groupMeta.id] = label.trim();
  }
  saveSourceGroupPrefs();
  refreshSourceList();
}

function deleteSourceGroup(groupMeta) {
  if (!window.confirm(`删除“${groupMeta.label}”分组？其中的信息不会被删除。`)) return;
  if (groupMeta.custom) {
    sourceGroupPrefs.custom = sourceGroupPrefs.custom.filter((group) => group.id !== groupMeta.id);
    Object.keys(sourceGroupPrefs.assignments).forEach((source) => {
      if (sourceGroupPrefs.assignments[source] === groupMeta.id) delete sourceGroupPrefs.assignments[source];
    });
  } else if (!sourceGroupPrefs.hidden.includes(groupMeta.id)) {
    sourceGroupPrefs.hidden.push(groupMeta.id);
  }
  if (state.sourceGroup === groupMeta.id) {
    state.sourceGroup = "";
    state.sourceGroupSources = [];
  }
  saveSourceGroupPrefs();
  refreshSourceList();
}

function restoreDefaultSourceGroups() {
  sourceGroupPrefs.hidden = [];
  saveSourceGroupPrefs();
  refreshSourceList();
}

function openSourcePanelMenu(event) {
  showSourceContextMenu(event, [
    { label: "新增来源分组", run: addCustomSourceGroup },
    { separator: true },
    { label: "恢复默认分组", run: restoreDefaultSourceGroups },
  ]);
}

function openSourceGroupMenu(event, groupMeta) {
  showSourceContextMenu(event, [
    { label: "新增来源分组", run: addCustomSourceGroup },
    { label: "重命名分组", run: () => renameSourceGroup(groupMeta) },
    { label: "删除分组", danger: true, run: () => deleteSourceGroup(groupMeta) },
  ]);
}

function moveSourceToGroup(entry, groupId, fallbackGroupId) {
  if (groupId === fallbackGroupId) delete sourceGroupPrefs.assignments[entry.source];
  else sourceGroupPrefs.assignments[entry.source] = groupId;
  saveSourceGroupPrefs();
  refreshSourceList();
}

function openSourceEntryMenu(event, entry, currentGroupId) {
  const actions = [
    {
      label: "恢复自动归类",
      run: () => moveSourceToGroup(entry, entry.group || sourceGroupId(entry.source), currentGroupId),
    },
    { separator: true },
  ];
  visibleSourceGroupMeta().forEach((groupMeta) => {
    if (groupMeta.id === currentGroupId) return;
    actions.push({
      label: `移到：${groupMeta.label}`,
      run: () => moveSourceToGroup(entry, groupMeta.id, entry.group || sourceGroupId(entry.source)),
    });
  });
  showSourceContextMenu(event, actions);
}

function setSidebarPanelCollapsed(sectionSelector, buttonSelector, storageKey, collapsed) {
  const section = $(sectionSelector);
  const button = $(buttonSelector);
  if (!section || !button) return;
  section.classList.toggle("collapsed", collapsed);
  button.setAttribute("aria-expanded", String(!collapsed));
  localStorage.setItem(storageKey, collapsed ? "1" : "0");
}

function setupSidebarPanels() {
  const sourceCollapsed = localStorage.getItem(SOURCE_PANEL_COLLAPSED_KEY) === "1";
  const categoryCollapsed = localStorage.getItem(CATEGORY_PANEL_COLLAPSED_KEY) === "1";
  const calendarCollapsed = localStorage.getItem(CALENDAR_PANEL_COLLAPSED_KEY) === "1";
  const infoCollapsed = localStorage.getItem(INFO_PANEL_COLLAPSED_KEY) === "1";
  const viewCollapsed = localStorage.getItem(VIEW_PANEL_COLLAPSED_KEY) === "1";
  setSidebarPanelCollapsed(".info-section", "#info-panel-toggle", INFO_PANEL_COLLAPSED_KEY, infoCollapsed);
  setSidebarPanelCollapsed(".view-section", "#view-panel-toggle", VIEW_PANEL_COLLAPSED_KEY, viewCollapsed);
  setSidebarPanelCollapsed(".sources-section", "#source-panel-toggle", SOURCE_PANEL_COLLAPSED_KEY, sourceCollapsed);
  setSidebarPanelCollapsed(".categories-section", "#category-panel-toggle", CATEGORY_PANEL_COLLAPSED_KEY, categoryCollapsed);
  setSidebarPanelCollapsed(".calendar-section", "#calendar-panel-toggle", CALENDAR_PANEL_COLLAPSED_KEY, calendarCollapsed);
  $("#source-panel-toggle")?.addEventListener("click", () => {
    setSidebarPanelCollapsed(
      ".sources-section",
      "#source-panel-toggle",
      SOURCE_PANEL_COLLAPSED_KEY,
      !$(".sources-section").classList.contains("collapsed"),
    );
  });
  $("#category-panel-toggle")?.addEventListener("click", () => {
    setSidebarPanelCollapsed(
      ".categories-section",
      "#category-panel-toggle",
      CATEGORY_PANEL_COLLAPSED_KEY,
      !$(".categories-section").classList.contains("collapsed"),
    );
  });
  $("#calendar-panel-toggle")?.addEventListener("click", () => {
    setSidebarPanelCollapsed(
      ".calendar-section",
      "#calendar-panel-toggle",
      CALENDAR_PANEL_COLLAPSED_KEY,
      !$(".calendar-section").classList.contains("collapsed"),
    );
  });
  $("#info-panel-toggle")?.addEventListener("click", () => {
    setSidebarPanelCollapsed(
      ".info-section",
      "#info-panel-toggle",
      INFO_PANEL_COLLAPSED_KEY,
      !$(".info-section").classList.contains("collapsed"),
    );
  });
  $("#view-panel-toggle")?.addEventListener("click", () => {
    setSidebarPanelCollapsed(
      ".view-section",
      "#view-panel-toggle",
      VIEW_PANEL_COLLAPSED_KEY,
      !$(".view-section").classList.contains("collapsed"),
    );
  });
  $("#source-panel-toggle")?.addEventListener("contextmenu", openSourcePanelMenu);
  document.addEventListener("click", closeSourceContextMenu);
  window.addEventListener("resize", closeSourceContextMenu);
  window.addEventListener("scroll", closeSourceContextMenu, true);
}

function updateViewChrome() {
  $$(".nav-button").forEach((button) => {
    const matchesStatus = button.dataset.status && button.dataset.status === state.status && !state.source && !state.category && state.media === "all" && state.tone === "all";
    const matchesMedia = button.dataset.media && button.dataset.media === state.media && !state.category && state.media !== "all";
    const matchesTone = button.dataset.tone && button.dataset.tone === state.tone && !state.category && state.tone !== "all";
    button.classList.toggle("active", Boolean(matchesStatus || matchesMedia || matchesTone));
  });
  const titles = {
    pending: ["信息瀑布", "快速扫选标题和来源，值得深入的再展开详情。"],
    scored: ["已评分", "找到之前判断过的信息，必要时可以重新修改评分。"],
    all: ["全部候选信息", "包括已保留、观察和本轮过滤的历史条目。"],
    keep: ["已保留", "这些条目会进入后续核实、深挖和每日摘要。"],
    watch: ["观察中", "暂时不进正文，但保留为趋势和新鲜事物线索。"],
    discard: ["过滤库", "本轮不打扰，但不会从历史里消失。"],
  };
  let [title, description] = titles[state.status] || titles.pending;
  if (state.media === "images") [title, description] = ["视觉素材", "集中查看图片、截图、界面和 AI 生成图。"];
  if (state.tone === "sensitive") [title, description] = ["反向警示", "低权重展示可迁移的风险机制，不放大冲突细节。"];
  if (state.source) [title, description] = [state.source, "按来源查看候选信息。"];
  if (state.category) {
    const category = categoryMeta(state.category);
    [title, description] = [category.label, `${category.description}。`];
  }
  if (state.sourceGroup && !state.source) {
    const group = sourceGroupMeta(state.sourceGroup);
    [title, description] = [group.label, `${group.description}。`];
  }
  if (state.date || state.tag) {
    const filters = [state.date, state.tag ? `标签：${state.tag}` : ""].filter(Boolean).join(" · ");
    [title, description] = ["信息瀑布", `${filters} · 按日期与标签筛选信息。`];
  }
  setText($("#view-title"), title);
  setText($(".view-description"), description);
  $("#clear-filters")?.classList.toggle("hidden", !state.date && !state.tag);
}

async function loadItems() {
  if (searchDebounceTimer) {
    clearTimeout(searchDebounceTimer);
    searchDebounceTimer = 0;
  }
  const requestSequence = ++itemsRequestSequence;
  itemsRequestController?.abort();
  const controller = new AbortController();
  itemsRequestController = controller;
  const params = new URLSearchParams({
    status: state.status,
    q: state.q,
    media: state.media,
    tone: state.tone,
    page: String(state.page),
    page_size: String(state.pageSize),
  });
  if (state.source) params.set("source", state.source);
  if (state.sourceGroup) params.set("source_group", state.sourceGroup);
  state.sourceGroupSources.forEach((source) => params.append("source_list", source));
  if (state.category) params.set("category", state.category);
  if (state.date) params.set("date", state.date);
  if (state.tag) params.set("tag", state.tag);
  try {
    const payload = await request(`/api/items?${params.toString()}`, { signal: controller.signal });
    if (requestSequence !== itemsRequestSequence) return;
    state.items = payload.items || [];
    state.page = Number(payload.page || state.page);
    state.pageSize = Number(payload.page_size || state.pageSize);
    state.total = Number(payload.total || 0);
    state.pageCount = Number(payload.page_count || 1);
    renderFeed();
    renderPagination();
    setText($("#last-updated"), `刚刚更新 · ${state.total} 条可见`);
  } catch (error) {
    if (requestSequence !== itemsRequestSequence || error.name === "AbortError") return;
    showToast(error.message, "error");
  } finally {
    if (requestSequence === itemsRequestSequence) itemsRequestController = null;
  }
}

function renderPagination() {
  const pagination = $("#pagination");
  if (!pagination) return;
  const visible = state.total > 0;
  pagination.classList.toggle("hidden", !visible);
  if (!visible) return;
  const first = (state.page - 1) * state.pageSize + 1;
  const last = Math.min(state.total, state.page * state.pageSize);
  setText($("#page-summary"), `${first}–${last} / ${state.total}`);
  setText($("#page-current"), `${state.page} / ${state.pageCount}`);
  $("#page-size").value = String(state.pageSize);
  $("#page-prev").disabled = state.page <= 1;
  $("#page-next").disabled = state.page >= state.pageCount;
}

function goToPage(page) {
  const nextPage = Math.max(1, Math.min(Number(page) || 1, state.pageCount));
  if (nextPage === state.page) return;
  state.page = nextPage;
  loadItems();
}

const mediaResolutionCache = new Map();

function isXMediaPageUrl(value) {
  try {
    const parsed = new URL(String(value || ""), window.location.href);
    return /^(?:www\.)?(?:x|twitter)\.com$/i.test(parsed.hostname) && /\/status\/\d+\/photo\/\d+/i.test(parsed.pathname);
  } catch (error) {
    return false;
  }
}

function resolveMediaForItem(item, entry, mediaIndex) {
  const sourceUrl = safeHttpUrl(entry.url);
  if (!isXMediaPageUrl(sourceUrl)) return Promise.resolve(entry.thumbnail || sourceUrl);
  if (!mediaResolutionCache.has(sourceUrl)) {
    const promise = request("/api/media/resolve", {
      method: "POST",
      body: JSON.stringify({ item_id: item.id, media_index: mediaIndex, url: sourceUrl }),
    })
      .then((payload) => {
        if (!payload?.url) throw new Error("图片地址为空");
        entry.thumbnail = payload.url;
        return payload.url;
      })
      .catch(() => null);
    mediaResolutionCache.set(sourceUrl, promise);
  }
  return mediaResolutionCache.get(sourceUrl);
}

function createMediaLink(item, entry, mediaIndex, preview = false) {
  const link = document.createElement("a");
  link.className = preview ? "preview-media-link" : "media-link";
  const originalUrl = safeHttpUrl(item.url || entry.url);
  const imageUrl = safeHttpUrl(entry.thumbnail);
  if (imageUrl && !/\/profile_images\//i.test(imageUrl)) {
    link.href = imageUrl;
    link.target = "_blank";
    link.rel = "noreferrer";
    link.title = "打开图片原图";
  } else if (originalUrl) {
    link.href = originalUrl;
    link.target = "_blank";
    link.rel = "noreferrer";
    link.title = "打开原帖查看图片";
  }
  const image = document.createElement("img");
  image.loading = "lazy";
  image.alt = "";
  const fallback = document.createElement("span");
  fallback.className = preview ? "preview-media-fallback" : "media-fallback";
  fallback.textContent = "图片加载中…";
  link.append(image, fallback);

  const fail = () => {
    image.classList.add("hidden");
    fallback.classList.remove("hidden");
    fallback.textContent = originalUrl ? "图片暂时无法访问 · 查看原帖" : "图片暂时无法访问";
  };
  image.addEventListener("error", fail);
  const setSource = (resolvedUrl) => {
    const safeResolvedUrl = safeHttpUrl(resolvedUrl);
    if (!safeResolvedUrl) {
      fail();
      return;
    }
    image.src = safeResolvedUrl;
    link.href = safeResolvedUrl;
    link.target = "_blank";
    link.rel = "noreferrer";
    link.title = "打开图片原图";
    image.classList.remove("hidden");
    fallback.classList.add("hidden");
  };
  const sourceUrl = entry.thumbnail || entry.url;
  const needsXResolution = isXMediaPageUrl(entry.url) && (!entry.thumbnail || /\/profile_images\//i.test(entry.thumbnail));
  if (needsXResolution && PUBLIC_FEATURES.resolveXMedia) {
    image.classList.add("hidden");
    resolveMediaForItem(item, entry, mediaIndex).then(setSource);
  } else if (needsXResolution) {
    fail();
  } else {
    setSource(sourceUrl);
  }
  return link;
}

function renderInterpretation(data) {
  const body = $("#interpretation-body");
  if (!body) return;
  body.replaceChildren();
  if (!data) {
    setText(body, "暂时没有生成解读。");
    return;
  }

  const meta = document.createElement("div");
  meta.className = "interpretation-meta";
  meta.textContent = `${data.label || "结构化初读"} · 置信度${data.confidence || "中"}`;
  body.appendChild(meta);

  const groups = [
    ["已知事实", data.facts, "facts"],
    ["可能含义", data.interpretation, "meaning"],
    ["继续观察", data.watch, "watch"],
    ["注意", data.caution, "caution"],
  ];
  groups.forEach(([label, entries, className]) => {
    if (!Array.isArray(entries) || entries.length === 0) return;
    const section = document.createElement("div");
    section.className = `interpretation-group ${className}`;
    const heading = document.createElement("span");
    heading.className = "interpretation-group-label";
    heading.textContent = label;
    const list = document.createElement("ul");
    entries.slice(0, 5).forEach((entry) => {
      const li = document.createElement("li");
      li.textContent = String(entry);
      list.appendChild(li);
    });
    section.append(heading, list);
    body.appendChild(section);
  });
  if (data.disclaimer) {
    const disclaimer = document.createElement("p");
    disclaimer.className = "interpretation-disclaimer";
    disclaimer.textContent = data.disclaimer;
    body.appendChild(disclaimer);
  }
}

async function loadInterpretation(item, force = false) {
  const panel = $("#preview-interpretation");
  const button = $("#interpret-button");
  const body = $("#interpretation-body");
  if (!panel || !body) return;
  panel.classList.remove("hidden");
  if (!force && item.interpretation) {
    renderInterpretation(item.interpretation);
    return;
  }
  if (button) {
    button.disabled = true;
    button.textContent = "生成中…";
  }
  setText(body, "正在整理已收集的信息…");
  try {
    const payload = await request(`/api/items/${item.id}/interpretation`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    item.interpretation = payload.interpretation || null;
    renderInterpretation(item.interpretation);
  } catch (error) {
    setText(body, `暂时无法生成解读：${error.message}`);
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "重新生成";
    }
  }
}

function openItemPreview(item) {
  const dialog = $("#item-dialog");
  if (!dialog) return;
  const category = categoryMeta(item.category);
  setText($("#preview-title"), item.title);
  setText(
    $("#preview-source"),
    `${item.source_platform || item.source || "未分类"} · ${formatDate(item.published_at || item.collected_at)}`,
  );
  setText($("#preview-category"), `主题 · ${category.label}`);
  setText($("#preview-summary"), item.summary || "暂无摘录；这是一个待判断候选。 ");
  setText($("#preview-engagement"), item.engagement || "—");
  setText($("#preview-verification"), item.verification_status || "待核实");
  setText($("#preview-reason-text"), item.ranking_explanation || "来自候选池，等待你的判断。");
  dialog.dataset.itemId = String(item.id);

  const interpretationPanel = $("#preview-interpretation");
  const interpretationCategories = new Set(["finance", "ai", "tech", "emerging", "news"]);
  const shouldInterpret = interpretationCategories.has(item.category);
  interpretationPanel?.classList.toggle("hidden", !shouldInterpret);
  if (shouldInterpret) {
    setText($("#interpretation-body"), item.interpretation ? "" : "正在整理已收集的信息…");
  }

  const tagList = $("#preview-tags");
  tagList.replaceChildren();
  (item.tags || []).forEach((tag) => {
    const tagElement = document.createElement("span");
    tagElement.className = "preview-tag";
    tagElement.textContent = `#${tag}`;
    tagList.appendChild(tagElement);
  });

  const media = $("#preview-media");
  media.replaceChildren();
  (item.media || []).slice(0, 4).forEach((entry, mediaIndex) => {
    if (entry.type === "image") {
      media.appendChild(createMediaLink(item, entry, mediaIndex, true));
    } else {
      const mediaLabel = document.createElement("span");
      mediaLabel.className = "preview-media-label";
      mediaLabel.textContent = entry.type === "video" ? "▶ 视频" : "♫ 音频";
      media.appendChild(mediaLabel);
    }
  });
  media.classList.toggle("hidden", media.children.length === 0);

  const original = $("#preview-original");
  const originalUrl = safeHttpUrl(item.url);
  if (originalUrl) {
    original.href = originalUrl;
    original.classList.remove("hidden");
  } else {
    original.removeAttribute("href");
    original.classList.add("hidden");
  }
  dialog.showModal();
  if (shouldInterpret) void loadInterpretation(item);
}

function renderFeed() {
  const feed = $("#feed");
  feed.replaceChildren();
  $("#empty-state").classList.toggle("hidden", state.items.length !== 0);
  state.items.forEach((item) => feed.appendChild(renderItem(item)));
  const feedbackCount = state.stats?.feedback || 0;
  $("#weight-callout").classList.toggle("hidden", feedbackCount === 0);
}

function renderItem(item) {
  const card = $("#item-template").content.firstElementChild.cloneNode(true);
  card.dataset.id = item.id;
  const platform = $(".source-platform", card);
  setText(platform, item.source_platform || item.source || "未分类");
  setText($(".item-category", card), categoryMeta(item.category).label);
  $(".source-badge", card).style.background = hashColor(item.source || "source");
  setText($(".item-time", card), formatDate(item.published_at || item.collected_at));
  const title = $(".item-title", card);
  setText(title, cleanDisplayTitle(item.title));
  title.title = item.title || "";
  title.setAttribute("aria-label", item.title || "查看信息摘录");
  const itemUrl = safeHttpUrl(item.url);
  if (itemUrl) title.href = itemUrl;
  else {
    title.removeAttribute("href");
    title.classList.add("no-link");
  }
  title.addEventListener("click", (event) => {
    event.preventDefault();
    openItemPreview(item);
  });
  setText($(".item-author", card), item.author ? `@${item.author}` : "");
  setText($(".item-summary", card), item.summary || "暂无摘要；这是一个待判断候选。 ");
  const tagList = $(".tag-list", card);
  const visibleTags = (item.tags || []).slice(0, 1);
  visibleTags.forEach((tag) => {
    const tagElement = document.createElement("span");
    tagElement.className = "tag";
    tagElement.textContent = `#${tag}`;
    tagList.appendChild(tagElement);
  });
  if ((item.tags || []).length > visibleTags.length) {
    const more = document.createElement("span");
    more.className = "tag-more";
    more.textContent = `+${(item.tags || []).length - visibleTags.length}`;
    tagList.appendChild(more);
  }
  const meta = [];
  if (item.engagement) meta.push(item.engagement);
  if (item.user_reason) meta.push(`你的理由：${item.user_reason}`);
  setText($(".item-meta", card), meta.join(" · "));
  setText($(".detail-verification", card), item.verification_status ? `核验：${item.verification_status}` : "");
  const toneBadge = $(".tone-badge", card);
  if (item.tone === "sensitive") {
    toneBadge.textContent = "低曝光 · 反向警示";
    toneBadge.classList.add("sensitive");
  } else {
    toneBadge.textContent = "和谐度正常";
    toneBadge.classList.add("normal");
  }
  setText($(".rank-pill", card), `排序 ${Number(item.rank || 0).toFixed(1)}`);
  setText($(".why-text", card), `为什么出现：${item.ranking_explanation || "来自候选池，等待你的判断"}`);

  const detailsButton = $(".details-button", card);
  detailsButton.addEventListener("click", () => openItemPreview(item));

  const media = $(".media-preview", card);
  if (Array.isArray(item.media) && item.media.length) {
    media.classList.remove("hidden");
    item.media.slice(0, 3).forEach((entry, mediaIndex) => {
      if (entry.type === "image") {
        media.appendChild(createMediaLink(item, entry, mediaIndex));
      } else {
        const mediaLabel = document.createElement("div");
        mediaLabel.className = "media-label";
        mediaLabel.textContent = entry.type === "video" ? "▶ 视频" : "♫ 音频";
        media.appendChild(mediaLabel);
      }
    });
  }

  $$(".star-button", card).forEach((button) => {
    const buttonScore = Number(button.dataset.score);
    button.classList.toggle("selected", item.score !== null && Number(item.score) === buttonScore);
    button.addEventListener("click", () => submitFeedback(item, "score", buttonScore, ""));
  });
  $$(".mini-button", card).forEach((button) => {
    button.addEventListener("click", () => {
      const row = $(".reason-row", card);
      row.classList.remove("hidden");
      row.dataset.action = button.dataset.action;
      $(".reason-input", row).focus();
      if (button.dataset.action === "discard") $(".reason-input", row).placeholder = "可选：为什么这类内容不值得保留？";
    });
  });
  $(".save-reason", card).addEventListener("click", () => {
    const row = $(".reason-row", card);
    submitFeedback(item, row.dataset.action || "watch", null, $(".reason-input", row).value);
  });
  return card;
}

async function submitFeedback(item, action, score, reason) {
  try {
    const result = await request(`/api/items/${item.id}/feedback`, {
      method: "POST",
      body: JSON.stringify({ action, score: action === "score" ? score : null, reason }),
    });
    const message = action === "score" ? `已记录 ${score} 分，排序会逐步调整` : `已标记为${actionLabel(action)}`;
    showToast(result.weight_model_ready === false ? `${message}；运行权重迁移后才会更新排序` : message);
    await Promise.all([loadStats(), loadItems()]);
  } catch (error) {
    showToast(error.message, "error");
  }
}

function actionLabel(action) {
  return { keep: "保留", discard: "过滤", watch: "观察", merge: "合并", score: "评分" }[action] || action;
}

function showToast(message, type = "success") {
  const existing = $(".toast");
  if (existing) existing.remove();
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;
  toast.textContent = message;
  document.body.appendChild(toast);
  setTimeout(() => toast.remove(), 2600);
}

async function showWeights() {
  const payload = await request("/api/weights");
  const list = $("#weights-list");
  list.replaceChildren();
  if (!payload.weights.length) {
    const empty = document.createElement("div");
    empty.className = "weights-empty";
    empty.textContent = "还没有足够的反馈；先给几条信息评分吧。";
    list.appendChild(empty);
  }
  payload.weights.forEach((entry) => {
    const row = document.createElement("div");
    row.className = "weight-row";
    const label = document.createElement("span");
    label.textContent = entry.feature;
    const bar = document.createElement("div");
    bar.className = "weight-bar";
    const fill = document.createElement("span");
    fill.className = entry.weight >= 0 ? "positive" : "negative";
    fill.style.width = `${Math.min(100, Math.abs(entry.weight) / 2.5 * 100)}%`;
    bar.appendChild(fill);
    const value = document.createElement("strong");
    value.textContent = `${entry.weight >= 0 ? "+" : ""}${Number(entry.weight).toFixed(2)}`;
    const samples = document.createElement("small");
    samples.textContent = `${entry.samples} 次反馈`;
    row.append(label, bar, value, samples);
    list.appendChild(row);
  });
  $("#weights-dialog").showModal();
}

function applyTheme(theme) {
  const resolved = theme === "dark" ? "dark" : "light";
  document.documentElement.dataset.theme = resolved;
  localStorage.setItem("infostream-theme", resolved);
  const button = $("#theme-toggle");
  if (button) {
    $(".theme-icon", button).textContent = resolved === "dark" ? "☀" : "☾";
    $(".theme-label", button).textContent = resolved === "dark" ? "亮色" : "暗色";
    button.setAttribute("aria-label", resolved === "dark" ? "切换亮色模式" : "切换暗色模式");
  }
}

function setupTheme() {
  const saved = localStorage.getItem("infostream-theme") || "light";
  applyTheme(saved);
  $("#theme-toggle").addEventListener("click", () => {
    applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
  });
}

function setupDisplaySettings() {
  applyDisplaySettings(displaySettings, false);
  $("#settings-button")?.addEventListener("click", (event) => {
    event.currentTarget.closest("details")?.removeAttribute("open");
    $("#settings-dialog")?.showModal();
  });
  ["#settings-font", "#settings-body-size", "#settings-title-size", "#settings-menu-size"].forEach((selector) => {
    $(selector)?.addEventListener("change", () => {
      applyDisplaySettings({
        font: $("#settings-font").value,
        bodySize: Number($("#settings-body-size").value),
        titleSize: Number($("#settings-title-size").value),
        menuSize: Number($("#settings-menu-size").value),
      });
    });
  });
  $("#settings-reset")?.addEventListener("click", () => {
    applyDisplaySettings({ ...DISPLAY_DEFAULTS });
  });
  $("#settings-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    $("#settings-dialog")?.close();
  });
}

function setupNavigation() {
  $("#home-button")?.addEventListener("click", () => {
    state.status = "pending";
    state.media = "all";
    state.tone = "all";
    state.source = "";
    state.sourceGroup = "";
    state.sourceGroupSources = [];
    state.category = "";
    state.date = "";
    state.tag = "";
    state.q = "";
    resetPaging();
    const searchInput = $("#search-input");
    if (searchInput) searchInput.value = "";
    $("#search-wrap")?.classList.remove("expanded");
    $("#tag-filter").value = "";
    updateViewChrome();
    renderCalendar();
    $(".main-content")?.scrollTo({ top: 0, behavior: "smooth" });
    loadItems();
  });
  $$(".nav-button").forEach((button) => {
    button.addEventListener("click", () => {
      state.status = button.dataset.status || "all";
      state.media = button.dataset.media || "all";
      state.tone = button.dataset.tone || "all";
      state.source = "";
      state.sourceGroup = "";
      state.sourceGroupSources = [];
      state.category = "";
      resetPaging();
      updateViewChrome();
      loadItems();
    });
  });
  $("#search-input").addEventListener("input", (event) => {
    state.q = event.target.value;
    resetPaging();
    itemsRequestSequence += 1;
    itemsRequestController?.abort();
    if (searchDebounceTimer) clearTimeout(searchDebounceTimer);
    searchDebounceTimer = window.setTimeout(() => {
      searchDebounceTimer = 0;
      loadItems();
    }, 180);
  });
  $("#search-toggle")?.addEventListener("click", () => {
    const wrap = $("#search-wrap");
    const input = $("#search-input");
    const expanded = wrap.classList.toggle("expanded");
    if (expanded) {
      input.focus();
      input.select();
    } else if (!input.value) {
      state.q = "";
      resetPaging();
      loadItems();
    }
  });
  $("#search-input")?.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.currentTarget.value = "";
      state.q = "";
      resetPaging();
      $("#search-wrap").classList.remove("expanded");
      loadItems();
    }
  });
  $("#calendar-prev")?.addEventListener("click", () => {
    const [year, month] = state.calendarMonth.split("-").map(Number);
    const date = new Date(year, month - 2, 1);
    state.calendarMonth = monthKey(date);
    loadCalendar();
  });
  $("#calendar-next")?.addEventListener("click", () => {
    const [year, month] = state.calendarMonth.split("-").map(Number);
    const date = new Date(year, month, 1);
    state.calendarMonth = monthKey(date);
    loadCalendar();
  });
  $("#tag-filter")?.addEventListener("change", (event) => {
    state.tag = event.currentTarget.value;
    state.status = "all";
    resetPaging();
    updateViewChrome();
    loadItems();
  });
  $("#clear-filters")?.addEventListener("click", () => {
    state.date = "";
    state.tag = "";
    resetPaging();
    $("#tag-filter").value = "";
    updateViewChrome();
    renderCalendar();
    loadItems();
  });
  $("#page-size")?.addEventListener("change", (event) => {
    const nextSize = Number(event.currentTarget.value);
    if (!PAGE_SIZE_OPTIONS.includes(nextSize)) return;
    state.pageSize = nextSize;
    localStorage.setItem("infostream-page-size", String(nextSize));
    resetPaging();
    loadItems();
  });
  $("#page-prev")?.addEventListener("click", () => goToPage(state.page - 1));
  $("#page-next")?.addEventListener("click", () => goToPage(state.page + 1));
  $("#refresh-button").addEventListener("click", () => Promise.all([loadStats(), loadItems(), loadCalendar()]));
  $("#show-weights").addEventListener("click", showWeights);
  $("#add-button").addEventListener("click", () => $("#add-dialog").showModal());
  $("#empty-add-button").addEventListener("click", () => $("#add-dialog").showModal());
  $$('[data-close="add-dialog"], [data-close="weights-dialog"], [data-close="item-dialog"], [data-close="settings-dialog"]').forEach((button) => {
    button.addEventListener("click", () => $(`#${button.dataset.close}`).close());
  });
  $("#interpret-button")?.addEventListener("click", () => {
    const itemId = Number($("#item-dialog")?.dataset.itemId);
    const item = state.items.find((entry) => Number(entry.id) === itemId);
    if (item) void loadInterpretation(item, true);
  });
  $("#add-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const mediaUrl = String(form.get("media_url") || "").trim();
    try {
      await request("/api/items", {
        method: "POST",
        body: JSON.stringify({
          title: String(form.get("title") || ""),
          source: String(form.get("source") || "手动添加"),
          url: String(form.get("url") || ""),
          summary: String(form.get("summary") || ""),
          tags: String(form.get("tags") || "").split(",").map((tag) => tag.trim()).filter(Boolean),
          media: mediaUrl ? [{ type: "image", url: mediaUrl, alt: "用户添加的参考图" }] : [],
          origin: "manual",
        }),
      });
      event.target.reset();
      $("#add-dialog").close();
      showToast("已加入候选池");
      await Promise.all([loadStats(), loadItems(), loadCalendar()]);
    } catch (error) {
      showToast(error.message, "error");
    }
  });
}

async function boot() {
  setupTheme();
  setupDisplaySettings();
  setupSidebarPanels();
  setupNavigation();
  updateViewChrome();
  try {
    await loadPublicConfig();
    await Promise.all([loadStats(), loadItems(), loadCalendar()]);
  } catch (error) {
    showToast(error.message, "error");
  }
}

boot();
