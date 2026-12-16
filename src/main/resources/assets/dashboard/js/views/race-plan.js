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
  doc: '<path d="M6 3.5h8.5l3.5 3.5v13.5H6z"/><path d="M14.5 3.5V7H18"/><path d="M9 12h6M9 15.5h6M9 19h3.5"/>'
};

// 章節標題關鍵字 → 圖示（PLAN §15.4 的對應表；單一真實來源）。依序比對，第一個命中的為準，
// 都對不到用文件圖示。
var SECTION_ICON_RULES = [
  { keywords: ['總結'], icon: 'clipboardCheck' },
  { keywords: ['體能', '狀況'], icon: 'pulse' },
  { keywords: ['配速'], icon: 'stopwatch' },
  { keywords: ['關門'], icon: 'clock' },
  { keywords: ['補給', '水站'], icon: 'droplet' },
  { keywords: ['肝醣', '飲食'], icon: 'bowl' },
  { keywords: ['睡眠'], icon: 'moon' },
  { keywords: ['確認'], icon: 'helpCircle' },
  { keywords: ['建議', '提醒'], icon: 'bulb' }
];
var DEFAULT_SECTION_ICON = 'doc';

// 短儲存格（時刻、距離、「約 43 分」）不換行的字數上限，避免手機上被擠成直排
var NOWRAP_CELL_MAX_CHARS = 8;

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

function render(body, data, raceName) {
  body.textContent = '';
  if (!data.checklist) {
    renderDoc(body, data, '計畫');
    return;
  }
  var tabs = h('div', 'slog-tabs rp-tabs');
  tabs.setAttribute('role', 'tablist');
  var panels = [];
  [['計畫', data, null], ['清單', data.checklist, raceName]].forEach(function (t, i) {
    var panel = h('div', 'rp-tab-panel');
    panel.setAttribute('role', 'tabpanel');
    panel.hidden = i !== 0;
    renderDoc(panel, t[1], t[0], t[2]);
    var btn = h('button', 'slog-tab' + (i === 0 ? ' is-active' : ''), t[0]);
    btn.type = 'button';
    btn.setAttribute('role', 'tab');
    btn.setAttribute('aria-selected', i === 0 ? 'true' : 'false');
    btn.addEventListener('click', function () {
      Array.prototype.forEach.call(tabs.children, function (b, j) {
        var on = j === i;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-selected', on ? 'true' : 'false');
        panels[j].hidden = !on;
      });
    });
    tabs.appendChild(btn);
    panels.push(panel);
  });
  body.appendChild(tabs);
  panels.forEach(function (p) { body.appendChild(p); });
}

/**
 * 畫一份文件（計畫或清單）。
 * @param {string} label 「計畫」或「清單」，用在更新時間那一行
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

/** 每張表外包一層可左右捲動的容器；短儲存格標記為不換行。 */
function wrapTables(root) {
  Array.prototype.slice.call(root.querySelectorAll('table')).forEach(function (table) {
    var wrap = h('div', 'rp-table-wrap');
    table.parentNode.insertBefore(wrap, table);
    wrap.appendChild(table);
    Array.prototype.forEach.call(table.querySelectorAll('th, td'), function (cell) {
      if (cell.textContent.trim().length <= NOWRAP_CELL_MAX_CHARS) cell.classList.add('rp-nowrap');
    });
  });
}
