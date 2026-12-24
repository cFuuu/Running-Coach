/**
 * race-plan.js — 賽前計畫大視窗（N-50，PLAN §15，2026-12-15 學員 確認）
 *
 * 由首頁賽事倒數區（卡片右上的入口鈕、全部賽事清單的列）開啟。
 * 內容來自 /api/race-plan：後端已把計畫檔 Markdown 轉成 HTML，且原始 HTML 一律跳脫
 * （markdown-it html=False），所以這裡可以直接放進 innerHTML。
 *
 * 版面：依 `##` 章節分段成可收合區塊，預設只展開第一段（「總結」）；章節標題依關鍵字
 * 加單色線條圖示；表格外包橫向捲動容器，短儲存格不換行。
 *
 * 清單分頁（N-50 ⑧，PLAN §15.9）：回應帶 checklist 時，視窗頂部切換「計畫｜清單」。
 * 清單檔的 `- [ ]`／`- [x]` 在這裡換成勾選框，勾選狀態只存在這台裝置的瀏覽器
 * （localStorage，存不了時只在這次開啟有效），不寫回 Markdown 檔。
 *
 * 速查分頁（N-50 ⑨，PLAN §15.10，2026-12-17 學員 確認）：依標題關鍵字從計畫裡挑出比賽當天要看的
 * 段落（當天流程、分段配速、關門、補給時間表），只複製其中的表格放大排版；預設開在速查。
 * 計畫檔一改速查就跟著變，不另存資料。另有章節目錄列、全部展開／收合、兩欄表在手機改成小卡。
 *
 * 賽後分頁（PLAN §15.11，2026-12-25 學員 確認）：計畫檔裡標題含「賽後分析」的 `##` 章節獨立成一個分頁，
 * 不再留在計畫分頁；有這一章時預設開在賽後。
 */

import { api } from '../core/api.js';
import { h, showError, showLoading } from '../core/dom.js';
import { openModal } from '../core/modal.js';
import { displayDate } from '../core/format.js';

// 線條圖示（stroke: currentColor，與章節標題文字同色）。內容是固定字面值，不含外部資料。
var RACE_PLAN_ICON_SVG = {
  clipboardCheck: '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 2.5h6v3H9z"/>'
    + '<path d="M9 13l2 2 4-4"/>',
  pulse: '<path d="M3 12h4l2-5 4 10 2-5h6"/>',
  stopwatch: '<circle cx="12" cy="13.5" r="7.5"/><path d="M12 13.5V9.5M10 2.5h4M12 2.5V6M18.5 6.5 17 8"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
  droplet: '<path d="M12 3s-6 6.6-6 11a6 6 0 0 0 12 0c0-4.4-6-11-6-11z"/>',
  bowl: '<path d="M3.5 11.5h17a8.5 8.5 0 0 1-17 0z"/><path d="M9 7.5c0-1.2 1-1.3 1-2.5M14 7.5c0-1.2 1-1.3 1-2.5"/>',
  moon: '<path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>',
  helpCircle: '<circle cx="12" cy="12" r="9"/><path d="M9.6 9.3a2.5 2.5 0 0 1 4.9.6c0 1.7-2.5 2.2-2.5 3.8"/>'
    + '<circle cx="12" cy="17" r=".6" fill="currentColor"/>',
  bulb: '<path d="M9.5 18h5M10.5 21h3"/>'
    + '<path d="M12 3a6 6 0 0 0-3.6 10.8c.7.6 1.1 1.3 1.1 2.2h5c0-.9.4-1.6 1.1-2.2A6 6 0 0 0 12 3z"/>',
  doc: '<path d="M6 3.5h8.5l3.5 3.5v13.5H6z"/><path d="M14.5 3.5V7H18"/><path d="M9 12h6M9 15.5h6M9 19h3.5"/>',
  flag: '<path d="M5 21V4"/><path d="M5 4h12l-2.5 4.5L17 13H5"/>'
};

// 章節標題關鍵字 → 圖示（PLAN §15.4 的對應表；單一真實來源）。依序比對，第一個命中的為準，
// 都對不到用文件圖示。
var SECTION_ICON_RULES = [
  { keywords: ['總結'], icon: 'clipboardCheck' },
  { keywords: ['成績'], icon: 'flag' },
  { keywords: ['體能', '狀況', '心率', '恢復'], icon: 'pulse' },
  { keywords: ['配速', '分段'], icon: 'stopwatch' },
  { keywords: ['關門'], icon: 'clock' },
  { keywords: ['補給', '水站'], icon: 'droplet' },
  { keywords: ['肝醣', '飲食'], icon: 'bowl' },
  { keywords: ['睡眠'], icon: 'moon' },
  { keywords: ['確認'], icon: 'helpCircle' },
  { keywords: ['建議', '提醒', '判讀'], icon: 'bulb' }
];
var DEFAULT_SECTION_ICON = 'doc';

// 速查分頁要挑的段落（PLAN §15.10 的對應表；單一真實來源）。每條找第一個標題（## 或 ###）含關鍵字的
// 段落，取到下一個同級或更高級標題為止，只複製其中的表格。對不到的那條略過；全部對不到就不顯示速查分頁。
var QUICK_REF_RULES = [
  { keywords: ['當天流程'], label: '當天流程', icon: 'flag' },
  { keywords: ['分段配速'], label: '分段配速', icon: 'stopwatch' },
  { keywords: ['關門'], label: '關門時間', icon: 'clock' },
  { keywords: ['補給時間'], label: '補給時間表', icon: 'droplet' }
];

// 標題含這個字的 `##` 章節拆成「賽後」分頁（PLAN §15.11）。不用「賽後」，避免抓到計畫裡的賽後注意事項
var REVIEW_KEYWORD = '賽後分析';

// 章節數達到這個數量才顯示目錄列（太短的文件不需要）
var TOC_MIN_SECTIONS = 3;

// 短儲存格（時刻、距離、「約 43 分」）不換行的字數上限，避免手機上被擠成直排
var NOWRAP_CELL_MAX_CHARS = 8;
// 第一欄（時刻範圍「HH:MM–HH:MM」「HH:MM → HH:MM」）放寬到這個字數才換行
var NOWRAP_FIRST_CELL_MAX_CHARS = 14;

// 清單勾選狀態：{賽事名稱: {"章節|項目": true/false}}。存不進 localStorage 時退回這份記憶體備份
var CHECKLIST_STORAGE_KEY = 'rc-race-checklist';
var checklistMemory = {};
var TASK_MARK = /^\[([ xX])\]\s+/;

export function racePlanIcon(kind, size, className) {
  var span = h('span', className);
  span.innerHTML = '<svg viewBox="0 0 24 24" width="' + size + '" height="' + size + '" fill="none" stroke="currentColor" '
    + 'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    + RACE_PLAN_ICON_SVG[kind] + '</svg>';
  return span;
}

export function sectionIconFor(title) {
  var text = title || '';
  for (var i = 0; i < SECTION_ICON_RULES.length; i++) {
    var rule = SECTION_ICON_RULES[i];
    if (rule.keywords.some(function (k) { return text.indexOf(k) !== -1; })) return rule.icon;
  }
  return DEFAULT_SECTION_ICON;
}

/** 與 scripts/build_dashboard_offline.py race_plan_requests() 同規則（離線快照依此 URL 烘入） */
function racePlanPath(name) {
  return '/api/race-plan?name=' + encodeURIComponent(name);
}

/**
 * @param {Object} race races 裡的一場（至少要有 name）
 * @param {HTMLElement} [returnFocus] 關閉後焦點還給誰
 */
export function openRacePlan(race, returnFocus) {
  var modal = openModal({ title: '賽前計畫', className: 'race-plan-modal', returnFocus: returnFocus });
  showLoading(modal.body, '載入賽前計畫');
  api(racePlanPath(race.name))
    .then(function (data) {
      if (!modal.isOpen()) return;
      var title = modal.dialog.querySelector('.modal-title');
      if (title && data.title) title.textContent = data.title;
      render(modal.body, data, race.name);
    })
    .catch(function (err) {
      if (modal.isOpen()) showError(modal.body, err.message);
    });
}

/**
 * 把計畫 HTML 裡的賽後分析章節拆出來。回傳 {plan, review}，兩者都是 renderDoc 吃的文件；
 * 沒有賽後分析時 review 為 null、plan 就是原本的 data。
 * 章節內的標題升一級（### → ##）並去掉編號，讓分頁沿用同一套分段與目錄列。
 */
function splitReview(data) {
  var holder = document.createElement('div');
  holder.innerHTML = data.html || '';
  var start = Array.prototype.filter.call(holder.children, function (el) {
    return el.tagName === 'H2' && el.textContent.indexOf(REVIEW_KEYWORD) !== -1;
  })[0];
  if (!start) return { plan: data, review: null };

  var review = document.createElement('div');
  var node = start.nextSibling;
  while (node && node.tagName !== 'H2') {
    var next = node.nextSibling;
    var m = /^H([3-6])$/.exec(node.tagName || '');
    if (m) {
      var heading = h('h' + (Number(m[1]) - 1), null, stripNumber(node.textContent.trim()));
      holder.removeChild(node);
      review.appendChild(heading);
    } else {
      review.appendChild(node);
    }
    node = next;
  }
  holder.removeChild(start);
  return {
    plan: Object.assign({}, data, { html: holder.innerHTML }),
    review: { html: review.innerHTML, updated_at: data.updated_at }
  };
}

/**
 * 分頁：速查（計畫裡挑得出段落才有）｜計畫｜清單（有清單檔才有）｜賽後（計畫檔有賽後分析才有）。
 * 有賽後時預設開賽後，否則開第一個（速查）。只有計畫一份時不顯示分頁列。
 */
function render(body, data, raceName) {
  body.textContent = '';
  var split = splitReview(data);
  data = split.plan;
  var jump = function () {};
  var quick = buildQuickPanel(data, function (heading) { jump(heading); });
  var planPanel = h('div', 'rp-tab-panel');
  renderDoc(planPanel, data, '計畫');

  var tabs = [];
  if (quick) tabs.push({ label: '速查', panel: quick });
  var planIndex = tabs.length;
  tabs.push({ label: '計畫', panel: planPanel });
  if (data.checklist) {
    var checklistPanel = h('div', 'rp-tab-panel');
    renderDoc(checklistPanel, data.checklist, '清單', raceName);
    tabs.push({ label: '清單', panel: checklistPanel });
  }
  if (split.review) {
    var reviewPanel = h('div', 'rp-tab-panel');
    renderDoc(reviewPanel, split.review, REVIEW_KEYWORD);
    tabs.push({ label: '賽後', panel: reviewPanel });
  }
  if (tabs.length === 1) {
    body.appendChild(planPanel);
    return;
  }

  var bar = h('div', 'slog-tabs rp-tabs');
  bar.setAttribute('role', 'tablist');
  function select(i) {
    tabs.forEach(function (t, j) {
      var on = j === i;
      t.button.classList.toggle('is-active', on);
      t.button.setAttribute('aria-selected', on ? 'true' : 'false');
      t.panel.hidden = !on;
    });
  }
  tabs.forEach(function (t, i) {
    t.panel.setAttribute('role', 'tabpanel');
    t.button = h('button', 'slog-tab', t.label);
    t.button.type = 'button';
    t.button.setAttribute('role', 'tab');
    t.button.addEventListener('click', function () {
      select(i);
      body.scrollTop = 0; // 換分頁從頂端看起
    });
    bar.appendChild(t.button);
  });
  body.appendChild(bar);
  tabs.forEach(function (t) { body.appendChild(t.panel); });
  select(split.review ? tabs.length - 1 : 0);
  // 速查「完整內容」：切到計畫分頁、展開並捲到該段標題
  jump = function (heading) {
    select(planIndex);
    jumpToHeading(planPanel, heading);
  };
}

/**
 * 速查分頁：依 QUICK_REF_RULES 從計畫挑段落、只放表格。一段都挑不到回傳 null。
 * @param {function(string)} onMore 點「完整內容」時呼叫，參數為該段在計畫裡的標題文字
 */
function buildQuickPanel(data, onMore) {
  var holder = document.createElement('div');
  holder.innerHTML = data.html || '';
  wrapTables(holder);
  var nodes = Array.prototype.slice.call(holder.children);
  var blocks = [];
  QUICK_REF_RULES.forEach(function (rule) {
    var start = -1;
    for (var i = 0; i < nodes.length; i++) {
      if (/^H[23]$/.test(nodes[i].tagName) && rule.keywords.some(function (k) {
        return nodes[i].textContent.indexOf(k) !== -1;
      })) { start = i; break; }
    }
    if (start < 0) return;
    var level = Number(nodes[start].tagName.charAt(1));
    var tables = [];
    for (var j = start + 1; j < nodes.length; j++) {
      var m = /^H([1-6])$/.exec(nodes[j].tagName);
      if (m && Number(m[1]) <= level) break;
      if (nodes[j].classList.contains('rp-table-wrap')) tables.push(nodes[j]);
    }
    if (tables.length) blocks.push({ rule: rule, heading: nodes[start].textContent.trim(), tables: tables });
  });
  if (!blocks.length) return null;

  var panel = h('div', 'rp-tab-panel rp-quick');
  if (data.updated_at) {
    panel.appendChild(h('p', 'rp-updated', '摘自計畫（更新於 ' + displayDate(data.updated_at.slice(0, 10))
      + ' ' + data.updated_at.slice(11, 16) + '）'));
  }
  blocks.forEach(function (b) {
    var box = h('section', 'rp-section rp-quick-section');
    var head = h('div', 'rp-section-head rp-quick-head');
    head.appendChild(racePlanIcon(b.rule.icon, 18, 'rp-section-icon'));
    head.appendChild(h('h3', 'rp-section-title', b.rule.label));
    var more = h('button', 'rp-quick-more', '完整內容');
    more.type = 'button';
    more.setAttribute('aria-label', b.rule.label + '：到計畫看完整內容');
    more.addEventListener('click', function () { onMore(b.heading); });
    head.appendChild(more);
    box.appendChild(head);
    var content = h('div', 'rp-section-body');
    b.tables.forEach(function (t) { content.appendChild(t); });
    box.appendChild(content);
    panel.appendChild(box);
  });
  return panel;
}

/** 在計畫分頁找標題文字相同的章節（##）或小節（###），展開所在章節並捲過去 */
function jumpToHeading(panel, heading) {
  var target = null;
  Array.prototype.some.call(panel.querySelectorAll('.rp-section'), function (box) {
    var title = box.querySelector('.rp-section-title');
    if (title && title.textContent.trim() === heading) {
      box.open = true;
      target = box;
      return true;
    }
    var sub = Array.prototype.filter.call(box.querySelectorAll('.rp-section-body h3, .rp-section-body h4'),
      function (el) { return el.textContent.trim() === heading; })[0];
    if (sub) {
      box.open = true;
      target = sub;
      return true;
    }
    return false;
  });
  if (target) target.scrollIntoView({ block: 'start' });
}

/** 去掉標題開頭的章節編號（「12.1 成績」→「成績」） */
function stripNumber(title) {
  return title.replace(/^\d+(\.\d+)*\.?\s*/, '');
}

/** 目錄列用的短標題：去掉開頭編號，取到第一個括號或冒號前（「賽前一週：訓練…」→「賽前一週」） */
function shortTitle(title) {
  var t = stripNumber(title);
  return t.split(/[（(：:]/)[0].trim() || title;
}

/** 章節目錄列：每章一顆小按鈕（點了展開並捲過去）＋全部展開／收合 */
function buildToc(sections) {
  var nav = h('nav', 'rp-toc');
  nav.setAttribute('aria-label', '章節目錄');
  sections.forEach(function (sec) {
    var chip = h('button', 'rp-toc-chip');
    chip.type = 'button';
    chip.appendChild(racePlanIcon(sectionIconFor(sec.title), 14, 'rp-toc-icon'));
    chip.appendChild(document.createTextNode(shortTitle(sec.title)));
    chip.addEventListener('click', function () {
      sec.box.open = true;
      sec.box.scrollIntoView({ block: 'start' });
    });
    nav.appendChild(chip);
  });
  var toggle = h('button', 'rp-toc-chip rp-toc-toggle');
  toggle.type = 'button';
  function allOpen() { return sections.every(function (s) { return s.box.open; }); }
  function refresh() { toggle.textContent = allOpen() ? '全部收合' : '全部展開'; }
  toggle.addEventListener('click', function () {
    var open = !allOpen();
    sections.forEach(function (s) { s.box.open = open; });
    refresh();
  });
  sections.forEach(function (s) { s.box.addEventListener('toggle', refresh); });
  refresh();
  nav.appendChild(toggle);
  return nav;
}

/**
 * 畫一份文件（計畫、清單或賽後分析）。
 * @param {string} label 「計畫」「清單」或「賽後分析」，用在更新時間那一行
 * @param {string|null} [checklistOf] 有值＝清單模式：該賽事名稱，勾選狀態依此分開存
 */
function renderDoc(body, data, label, checklistOf) {
  if (data.updated_at) {
    body.appendChild(h('p', 'rp-updated', label + '更新於 ' + displayDate(data.updated_at.slice(0, 10))
      + ' ' + data.updated_at.slice(11, 16)));
  }
  // 後端已跳脫原始 HTML，這裡只負責排版
  var holder = document.createElement('div');
  holder.innerHTML = data.html || '';
  wrapTables(holder);
  // 「⚠️」開頭的引言改成警示樣式
  Array.prototype.forEach.call(holder.querySelectorAll('blockquote'), function (q) {
    if (q.textContent.trim().indexOf('⚠') === 0) q.classList.add('rp-callout-warn');
  });

  var intro = h('div', 'rp-intro');
  var sections = [];
  var current = null;
  Array.prototype.slice.call(holder.childNodes).forEach(function (node) {
    if (node.nodeType === 1 && node.tagName === 'H2') {
      current = { title: node.textContent.trim(), nodes: [] };
      sections.push(current);
      return;
    }
    if (current) current.nodes.push(node);
    else intro.appendChild(node);
  });
  if (intro.textContent.trim()) body.appendChild(intro);

  sections.forEach(function (sec, i) {
    var box = h('details', 'rp-section');
    sec.box = box;
    if (i === 0) box.open = true; // 只展開第一段（「總結」）
    var head = h('summary', 'rp-section-head');
    head.appendChild(racePlanIcon(sectionIconFor(sec.title), 18, 'rp-section-icon'));
    head.appendChild(h('h3', 'rp-section-title', sec.title));
    box.appendChild(head);
    var content = h('div', 'rp-section-body');
    sec.nodes.forEach(function (n) { content.appendChild(n); });
    box.appendChild(content);
    if (checklistOf) {
      // 清單：還沒勾完的章節全部展開，勾完的收起來
      var progress = makeChecklist(content, checklistOf, sec.title);
      if (progress) {
        head.insertBefore(progress.node, null);
        box.open = !progress.done();
        progress.onChange(function () { if (progress.done()) box.open = false; });
      }
    }
    body.appendChild(box);
  });
  if (sections.length >= TOC_MIN_SECTIONS) body.insertBefore(buildToc(sections), sections[0].box);
  if (!sections.length && !intro.textContent.trim()) body.appendChild(h('p', 'rp-updated', label + '內容是空的'));
}

/**
 * 把章節內 `[ ] 項目`／`[x] 項目` 開頭的清單列換成勾選框。
 * 回傳 {node: 進度文字（放章節標題列）, done(), onChange(fn)}；章節裡沒有勾選項目回傳 null。
 */
function makeChecklist(content, raceName, sectionTitle) {
  var items = [];
  var listeners = [];
  var saved = loadChecklist(raceName);
  Array.prototype.forEach.call(content.querySelectorAll('li'), function (li) {
    var first = li.firstChild;
    // markdown-it 對緊密清單直接放文字；鬆散清單會包一層 <p>
    if (first && first.nodeType === 1 && first.tagName === 'P') first = first.firstChild;
    if (!first || first.nodeType !== 3) return;
    var m = TASK_MARK.exec(first.nodeValue);
    if (!m) return;
    first.nodeValue = first.nodeValue.slice(m[0].length);
    var key = sectionTitle + '|' + li.textContent.trim();
    var box = document.createElement('input');
    box.type = 'checkbox';
    box.className = 'rp-check-box';
    box.checked = Object.prototype.hasOwnProperty.call(saved, key) ? saved[key] : m[1] !== ' ';
    var label = h('label', 'rp-check');
    label.appendChild(box);
    var text = h('span', 'rp-check-text');
    while (li.firstChild) text.appendChild(li.firstChild);
    label.appendChild(text);
    li.appendChild(label);
    li.classList.add('rp-check-item');
    li.classList.toggle('is-done', box.checked);
    box.addEventListener('change', function () {
      li.classList.toggle('is-done', box.checked);
      saveChecklistItem(raceName, key, box.checked);
      refresh();
      listeners.forEach(function (fn) { fn(); });
    });
    var list = li.parentNode;
    if (list) list.classList.add('rp-check-list');
    items.push(box);
  });
  if (!items.length) return null;
  var node = h('span', 'rp-check-progress');
  function doneCount() { return items.filter(function (b) { return b.checked; }).length; }
  function refresh() {
    node.textContent = doneCount() + '/' + items.length;
    node.classList.toggle('is-complete', doneCount() === items.length);
  }
  refresh();
  return {
    node: node,
    done: function () { return doneCount() === items.length; },
    onChange: function (fn) { listeners.push(fn); }
  };
}

function loadChecklist(raceName) {
  try {
    var all = JSON.parse(localStorage.getItem(CHECKLIST_STORAGE_KEY) || '{}');
    var mine = all && typeof all === 'object' ? all[raceName] : null;
    if (mine && typeof mine === 'object') return mine;
  } catch (e) { /* 讀不到或內容壞掉就當作沒勾過 */ }
  return checklistMemory[raceName] || {};
}

function saveChecklistItem(raceName, key, checked) {
  checklistMemory[raceName] = checklistMemory[raceName] || {};
  checklistMemory[raceName][key] = checked;
  try {
    var all = JSON.parse(localStorage.getItem(CHECKLIST_STORAGE_KEY) || '{}');
    if (!all || typeof all !== 'object') all = {};
    all[raceName] = Object.assign(all[raceName] || {}, checklistMemory[raceName]);
    localStorage.setItem(CHECKLIST_STORAGE_KEY, JSON.stringify(all));
  } catch (e) { /* 存不了（手機以檔案開離線快照、私密瀏覽）就只在這次開啟有效 */ }
}

/**
 * 每張表外包一層可左右捲動的容器；短儲存格標記為不換行。
 * 有表頭且每列剛好兩格的表（「項目｜建議」「時刻｜做什麼」）標成 rp-table-kv，手機上改成小卡。
 */
function wrapTables(root) {
  Array.prototype.slice.call(root.querySelectorAll('table')).forEach(function (table) {
    var wrap = h('div', 'rp-table-wrap');
    table.parentNode.insertBefore(wrap, table);
    wrap.appendChild(table);
    if (table.tHead && Array.prototype.every.call(table.rows, function (r) { return r.cells.length === 2; })) {
      wrap.classList.add('rp-table-kv');
    }
    Array.prototype.forEach.call(table.querySelectorAll('th, td'), function (cell) {
      var max = cell.cellIndex === 0 ? NOWRAP_FIRST_CELL_MAX_CHARS : NOWRAP_CELL_MAX_CHARS;
      if (cell.textContent.trim().length <= max) cell.classList.add('rp-nowrap');
    });
  });
}
