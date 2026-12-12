/* 学生端预览：PDF/Word/PPT 用 pdf.js 官方 viewer（iframe + 工具栏）；
   Excel 用类 Office 网格；文本/图片/媒体内联渲染；心跳统计（±5s） */
(function () {
  'use strict';

  var dataEl = document.getElementById('view-data');
  if (!dataEl) return;
  var D = JSON.parse(dataEl.textContent);
  var body = document.getElementById('view-body');
  var tools = document.getElementById('view-tools');
  var csrf = D.csrf;

  var SVG = function (body, size) {
    return '<svg viewBox="0 0 48 48" width="' + (size || 44) + '" height="' + (size || 44) +
      '" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" ' +
      'stroke-linecap="round" aria-hidden="true">' + body + '</svg>';
  };
  var ICON = {
    doc: SVG('<path d="M13 6h14l8 8v28H13z"/><path d="M27 6v8h8"/><path d="M19 24h14M19 30h14M19 36h9"/>'),
    warn: SVG('<path d="M24 8l16 30H8z"/><path d="M24 19v10"/><circle cx="24" cy="33.5" r="1.4" fill="currentColor"/>'),
    chart: SVG('<path d="M8 40V10M8 40h32"/><path d="M15 33V24M23 33V17M31 33V21"/>'),
    clock: SVG('<circle cx="24" cy="24" r="16"/><path d="M24 14v11l8 5"/>'),
    image: SVG('<rect x="8" y="10" width="32" height="28" rx="3"/><circle cx="18" cy="20" r="3"/><path d="M12 34l10-10 8 8 4-3 4 4"/>'),
    audio: SVG('<path d="M20 32V18l14-4v14"/><circle cx="16" cy="33" r="4"/><circle cx="30" cy="29" r="4"/>')
  };
  var sessionId = null;
  var beatTimer = null;
  var visible = true;
  var loaded = false;

  function clientToken() {
    var k = 'view_token';
    var t = null;
    try { t = sessionStorage.getItem(k); } catch (e) { t = null; }
    if (!t) {
      t = 'c' + Date.now() + Math.random().toString(36).slice(2, 10);
      try { sessionStorage.setItem(k, t); } catch (e) {}
    }
    return t;
  }

  function post(url, payload, beacon) {
    if (beacon && navigator.sendBeacon) {
      // sendBeacon 不能带自定义 header，CSRF 只能放 body（服务端已支持从 JSON 取）
      var body = JSON.stringify(Object.assign({}, payload, { _csrf: csrf }));
      try {
        navigator.sendBeacon(url, new Blob([body], { type: 'application/json' }));
        return Promise.resolve(null);
      } catch (e) {}
    }
    var text = JSON.stringify(payload);
    return fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      keepalive: true,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: text
    }).catch(function () { return null; });
  }

  function toast(msg) {
    if (window.appToast) window.appToast(msg);
  }

  function escHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  /* ---------------- 计时与已读 ---------------- */
  function startView() {
    if (sessionId || loaded) return;
    loaded = true;
    // 教师端预览只看不计：不上报 start/beat/stop，避免写入打开次数与时长。
    // loaded 仍置位，保证各格式渲染流程正常继续。
    if (D.track === false) return;
    post('/api/view/start', { file_id: D.id, client_token: clientToken() })
      .then(function (r) { return r && r.json ? r.json() : null; })
      .then(function (j) {
        if (j && j.session_id) {
          sessionId = j.session_id;
          if (!beatTimer) beatTimer = setInterval(beat, 5000);
        }
      });
  }

  function beat() {
    if (!sessionId) return;
    post('/api/view/beat', { session_id: sessionId, visible: visible });
  }

  document.addEventListener('visibilitychange', function () {
    visible = document.visibilityState === 'visible';
    if (!sessionId) return;
    if (!visible) {
      post('/api/view/beat', { session_id: sessionId, visible: false }, true);
      if (beatTimer) { clearInterval(beatTimer); beatTimer = null; }
    } else {
      post('/api/view/beat', { session_id: sessionId, visible: true });
      if (!beatTimer) beatTimer = setInterval(beat, 5000);
    }
  });

  window.addEventListener('pagehide', function () {
    if (sessionId) {
      post('/api/view/stop', { session_id: sessionId }, true);
      sessionId = null;
    }
  });

  /* ---------------- 通用工具条 ---------------- */
  function toolButton(label, title, onClick) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'tool-btn';
    b.textContent = label;
    b.title = title || label;
    b.setAttribute('aria-label', title || label);
    b.addEventListener('click', onClick);
    tools.appendChild(b);
    return b;
  }

  function toolInfo(text) {
    var s = document.createElement('span');
    s.className = 'tool-info';
    s.textContent = text;
    tools.appendChild(s);
    return s;
  }

  function showState(icon, text, hint, retry) {
    body.innerHTML = '';
    var box = document.createElement('div');
    box.className = 'state-box';
    box.innerHTML = '<div class="state-icon">' + icon + '</div><p></p>' +
      (hint ? '<p class="hint"></p>' : '') +
      (retry ? '<button class="btn-ghost" type="button">重试</button>' : '');
    box.querySelector('p').textContent = text;
    if (hint) box.querySelector('.hint').textContent = hint;
    if (retry) box.querySelector('button').addEventListener('click', function () { location.reload(); });
    body.appendChild(box);
  }

  function pollStatus(then) {
    var tries = 0;
    var timer = setInterval(function () {
      tries++;
      fetch('/api/file/' + D.id + '/preview-status', { credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          if (j.status === 'ready' || j.ready) { clearInterval(timer); then(); }
          else if (j.status === 'failed') {
            clearInterval(timer);
            showState(ICON.warn, '转换失败，请联系教师', '', true);
          } else if (tries > 100) {
            clearInterval(timer);
            showState(ICON.clock, '转换时间较长，请稍后重新打开', '', true);
          }
        }).catch(function () {});
    }, 3000);
  }

  function shadowHost(host, css) {
    var root = host.attachShadow ? host.attachShadow({ mode: 'open' }) : host;
    var style = document.createElement('style');
    style.textContent = css;
    root.appendChild(style);
    return root;
  }

  var SHEET_CSS = [
    ':host{display:block;position:relative;background:#FFFFFF;border:1px solid #E2E6EC;border-radius:12px;padding:0;overflow:auto;height:100%;box-sizing:border-box}',
    '.sheet-tabs{display:flex;gap:0;flex-wrap:wrap;position:sticky;top:0;background:#F5F6F8;padding:0 8px;border-bottom:1px solid #D9DEE5;z-index:5;min-height:38px}',
    '.sheet-tab{border:0;border-bottom:2px solid transparent;background:transparent;color:#5F6368;padding:8px 14px;font-size:13px;min-height:38px;cursor:pointer;white-space:nowrap}',
    '.sheet-tab:hover{background:rgba(33,115,70,.06);color:#217346}',
    '.sheet-tab.active{background:#FFFFFF;color:#217346;border-bottom-color:#217346;font-weight:600}',
    '.sheet-pane{display:none;padding:8px}.sheet-pane.active{display:block}',
    '.sheet-tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px;position:sticky;top:38px;background:#FFFFFF;padding:6px 0;z-index:3}',
    '.sheet-search{flex:0 1 220px;height:32px;border:1px solid #D9DEE5;border-radius:6px;padding:0 10px;font-size:13px;color:#3B424B;min-width:140px}',
    '.sheet-search:focus{outline:none;border-color:#217346}',
    '.sheet-count{font-size:12px;color:#6F7783;white-space:nowrap}',
    '.sheet-clear{border:1px solid #D9DEE5;background:#F7F8FA;color:#59616C;border-radius:6px;height:32px;padding:0 12px;font-size:13px;cursor:pointer}',
    '.sheet-clear:hover{border-color:#217346;color:#217346}',
    '.formula-bar{display:flex;align-items:stretch;border:1px solid #D9DEE5;background:#FFFFFF;margin-bottom:8px;height:32px;position:sticky;top:74px;z-index:2}',
    '.formula-name{flex:0 0 92px;border-right:1px solid #D9DEE5;padding:0 8px;display:flex;align-items:center;font-size:12px;color:#217346;font-weight:600;background:#FAFBFC}',
    '.formula-input{flex:1;padding:0 10px;display:flex;align-items:center;font-size:13px;color:#3B424B;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    'table{border-collapse:separate;border-spacing:0;font-size:13px;min-width:100%}',
    'th,td{border-right:1px solid #E1E5EA;border-bottom:1px solid #E1E5EA;padding:6px 9px;white-space:nowrap;text-align:left;color:#3B424B;background:#FFFFFF;min-width:64px}',
    'tr:nth-child(even) td{background:#FAFBFC}',
    'td:hover{background:rgba(33,115,70,.05)}',
    'td.selected{outline:2px solid #217346;outline-offset:-2px;background:rgba(33,115,70,.09);position:relative;z-index:1}',
    '.col-header th,.row-number{background:#F5F6F8 !important;color:#6B7280;font-weight:500;text-align:center !important;padding:4px 6px;min-width:0}',
    '.col-header th{min-width:64px;position:sticky;top:106px;z-index:2}',
    '.col-header .corner{width:44px;min-width:44px;position:sticky;left:0;z-index:4}',
    '.row-number{min-width:44px;width:44px;position:sticky;left:0;z-index:1}',
    'thead tr:not(.col-header) th{background:#F2F4F7;color:#59616C;font-weight:600;position:sticky;top:132px;z-index:2}',
    '.sheet-note{color:#6F7783;font-size:12px;padding:8px 2px}',
    '.sheet-empty{color:#6F7783;font-size:13px;padding:14px 4px}',
    '.col-filter-btn{border:1px solid #D9DEE5;background:#FFF;color:#59616C;border-radius:4px;margin-left:6px;padding:0 5px;font-size:11px;line-height:1.6;vertical-align:middle;cursor:pointer}',
    '.col-filter-btn:hover,.col-filter-btn.on{background:rgba(33,115,70,.12);color:#217346;border-color:#217346}',
    '.col-menu{position:absolute;z-index:9;background:#FFF;border:1px solid #D9DEE5;border-radius:8px;box-shadow:0 10px 30px rgba(20,23,28,.18);padding:10px;min-width:180px;max-width:260px;max-height:280px;overflow:auto;font-size:13px;color:#3B424B}',
    '.col-menu .col-menu-title{font-weight:600;margin-bottom:6px;color:#59616C}',
    '.col-menu label{display:flex;align-items:center;gap:6px;padding:3px 2px;word-break:break-all;cursor:pointer}',
    '.col-menu .col-menu-foot{display:flex;gap:8px;margin-top:8px}',
    '.col-menu .col-menu-foot button{flex:1;height:30px;border-radius:6px;border:1px solid #D9DEE5;background:#F7F8FA;color:#59616C;font-size:13px;cursor:pointer}',
    '.col-menu .col-menu-foot button.primary{background:rgba(33,115,70,.12);color:#217346;border-color:#217346;font-weight:600}'
  ].join('');

  function colLetter(n) {
    var s = '';
    n = n + 1;
    while (n > 0) {
      var m = (n - 1) % 26;
      s = String.fromCharCode(65 + m) + s;
      n = Math.floor((n - 1) / 26);
    }
    return s;
  }

  function rowHasColspan(row) {
    for (var i = 0; i < row.children.length; i++) {
      if ((row.children[i].colSpan || 1) > 1) return true;
    }
    return false;
  }

  /* 把服务端表格增强为 Excel 网格：列标行 + 行号列 + 单元格坐标 */
  function excelifyTable(table) {
    if (table.dataset && table.dataset.excelified) return;
    if (table.dataset) table.dataset.excelified = '1';

    var head = table.tHead;
    var headerRow = null;
    if (head && head.rows.length) {
      for (var i = head.rows.length - 1; i >= 0; i--) {
        if (head.rows[i].classList.contains('col-header')) continue;
        headerRow = head.rows[i];
        break;
      }
    }
    if (!headerRow && table.rows.length) headerRow = table.rows[0];
    var colCount = 0;
    if (headerRow) {
      Array.prototype.forEach.call(headerRow.children, function (c) { colCount += (c.colSpan || 1); });
    }
    if (!colCount) colCount = 1;

    var colHead = document.createElement('tr');
    colHead.className = 'col-header';
    var corner = document.createElement('th');
    corner.className = 'corner';
    colHead.appendChild(corner);
    for (var c = 0; c < colCount; c++) {
      var ch = document.createElement('th');
      ch.className = 'col-letter';
      ch.dataset.col = String(c);
      ch.textContent = colLetter(c);
      colHead.appendChild(ch);
    }
    if (head) {
      head.insertBefore(colHead, head.firstChild);
    } else {
      var thead = document.createElement('thead');
      thead.appendChild(colHead);
      table.insertBefore(thead, table.firstChild);
    }

    var rows = [];
    if (table.tHead) {
      Array.prototype.forEach.call(table.tHead.rows, function (r) {
        if (!r.classList.contains('col-header')) rows.push(r);
      });
    }
    Array.prototype.forEach.call(table.tBodies, function (tb) {
      Array.prototype.forEach.call(tb.rows, function (r) { rows.push(r); });
    });
    rows.forEach(function (row, idx) {
      var rn = document.createElement('th');
      rn.className = 'row-number';
      rn.textContent = String(idx + 1);
      row.insertBefore(rn, row.firstChild);
      var col = 0;
      Array.prototype.forEach.call(row.children, function (cell) {
        if (cell === rn) return;
        var cs = cell.colSpan || 1;
        if (cell.tagName === 'TD' || cell.tagName === 'TH') {
          cell.setAttribute('data-ref', colLetter(col) + rn.textContent);
        }
        col += cs;
      });
    });
  }

  function pickHeaderRow(table) {
    var head = table.tHead;
    if (head) {
      for (var i = head.rows.length - 1; i >= 0; i--) {
        var hr = head.rows[i];
        if (hr.classList.contains('col-header')) continue;
        return hr;
      }
    }
    var body = table.tBodies[0];
    return body && body.rows[0] ? body.rows[0] : (table.rows[0] || null);
  }

  function loadSheet() {
    fetch('/api/file/' + D.id + '/sheet', { credentials: 'same-origin' })
      .then(function (r) {
        if (r.status === 409) { pollStatus(loadSheet); return null; }
        if (!r.ok) throw new Error('sheet failed');
        return r.json();
      })
      .then(function (j) {
        if (!j) return;
        body.innerHTML = '';
        var host = document.createElement('div');
        host.className = 'shadow-host';
        body.appendChild(host);
        var root = shadowHost(host, SHEET_CSS);
        var wrap = document.createElement('div');
        wrap.innerHTML = j.html;
        while (wrap.firstChild) root.appendChild(wrap.firstChild);

        root.addEventListener('click', function (e) {
          var btn = e.target.closest ? e.target.closest('.sheet-tab') : null;
          if (!btn) return;
          root.querySelectorAll('.sheet-tab').forEach(function (b) { b.classList.remove('active'); });
          root.querySelectorAll('.sheet-pane').forEach(function (p) { p.classList.remove('active'); });
          btn.classList.add('active');
          var pane = root.querySelector('.sheet-pane[data-i="' + btn.dataset.i + '"]');
          if (pane) pane.classList.add('active');
        });

        root.querySelectorAll('.sheet-pane').forEach(function (pane) {
          var table = pane.querySelector('table');
          if (table) excelifyTable(table);
          enhanceSheetPane(root, pane);
          addFormulaBar(root, pane);
        });
        startView();
      })
      .catch(function () { showState(ICON.chart, '表格加载失败，请重试', '', true); });
  }

  /* 名称框 + 编辑栏：点击单元格显示坐标与内容 */
  function addFormulaBar(root, pane) {
    var table = pane.querySelector('table');
    if (!table) return;
    var bar = document.createElement('div');
    bar.className = 'formula-bar';
    bar.innerHTML = '<span class="formula-name">名称框</span><span class="formula-input"></span>';
    pane.insertBefore(bar, table);
    var nameEl = bar.querySelector('.formula-name');
    var valEl = bar.querySelector('.formula-input');
    pane.addEventListener('click', function (e) {
      var cell = e.target.closest ? e.target.closest('td') : null;
      if (!cell || !pane.contains(cell)) return;
      root.querySelectorAll('td.selected').forEach(function (c) { c.classList.remove('selected'); });
      cell.classList.add('selected');
      nameEl.textContent = cell.getAttribute('data-ref') || '';
      valEl.textContent = cell.textContent.trim();
    });
  }

  /* ------- Excel 增强：全局搜索 + 按列筛选（已含行号列，索引 +1） ------- */
  function rowCellText(row, colIdx) {
    var td = row.children[colIdx + 1]; // 0 号是行号列
    return td ? td.textContent.trim() : '';
  }

  function enhanceSheetPane(root, pane) {
    var table = pane.querySelector('table');
    if (!table) return;
    var headRow = pickHeaderRow(table);
    if (!headRow) return;

    var tools = document.createElement('div');
    tools.className = 'sheet-tools';
    tools.innerHTML =
      '<input type="search" class="sheet-search" placeholder="搜索表格内容…">' +
      '<button type="button" class="sheet-clear">清除筛选</button>' +
      '<span class="sheet-count"></span>';
    pane.insertBefore(tools, table);

    var search = tools.querySelector('.sheet-search');
    var clearBtn = tools.querySelector('.sheet-clear');
    var countEl = tools.querySelector('.sheet-count');

    var state = { search: '', filters: {} };
    var dataRows = [];
    var startRow = headRow.rowIndex + 1;
    for (var r = startRow; r < table.rows.length; r++) dataRows.push(table.rows[r]);

    function apply() {
      var visible = 0;
      var filterCols = Object.keys(state.filters);
      dataRows.forEach(function (row) {
        var show = true;
        if (state.search) show = row.textContent.toLowerCase().indexOf(state.search) >= 0;
        if (show) {
          for (var i = 0; i < filterCols.length; i++) {
            var col = parseInt(filterCols[i], 10);
            if (!state.filters[col].has(rowCellText(row, col))) { show = false; break; }
          }
        }
        row.style.display = show ? '' : 'none';
        if (show) visible++;
      });
      var parts = [];
      if (state.search) parts.push('搜索');
      if (filterCols.length) parts.push('筛选 ' + filterCols.length + ' 列');
      countEl.textContent = (parts.length ? parts.join(' + ') + '：' : '') +
        '显示 ' + visible + ' / ' + dataRows.length + ' 行';
      clearBtn.hidden = !parts.length;
    }

    search.addEventListener('input', function () {
      state.search = search.value.trim().toLowerCase();
      apply();
    });
    clearBtn.addEventListener('click', function () {
      state.search = '';
      state.filters = {};
      search.value = '';
      root.querySelectorAll('.col-filter-btn.on').forEach(function (b) { b.classList.remove('on'); });
      closeMenu();
      apply();
    });

    if (dataRows.length) {
      Array.prototype.forEach.call(headRow.children, function (th, idx) {
        if (idx === 0) return; // 跳过行号列
        if ((th.colSpan || 1) > 1) return;
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'col-filter-btn';
        btn.textContent = '▾';
        btn.title = '按此列筛选';
        th.appendChild(btn);
        btn.addEventListener('click', function (e) {
          e.stopPropagation();
          openMenu(th, idx - 1, btn);
        });
      });
    }

    function closeMenu() {
      root.querySelectorAll('.col-menu').forEach(function (m) { m.remove(); });
    }

    function openMenu(th, colIdx, btn) {
      closeMenu();
      var values = [];
      var seen = {};
      dataRows.forEach(function (row) {
        var v = rowCellText(row, colIdx);
        if (!seen[v]) { seen[v] = 1; values.push(v); }
      });
      var menu = document.createElement('div');
      menu.className = 'col-menu';
      var html = '<div class="col-menu-title">筛选：' +
        escHtml(th.textContent.replace('▾', '').trim() || ('第 ' + (colIdx + 1) + ' 列')) + '</div>';
      values.forEach(function (v, i) {
        html += '<label><input type="checkbox" value="' + i + '"' +
          (!state.filters[colIdx] || state.filters[colIdx].has(v) ? ' checked' : '') +
          '><span></span></label>';
      });
      html += '<div class="col-menu-foot">' +
        '<button type="button" data-act="clear">清除</button>' +
        '<button type="button" class="primary" data-act="ok">确定</button></div>';
      menu.innerHTML = html;
      var spans = menu.querySelectorAll('label span');
      values.forEach(function (v, i) { spans[i].textContent = v || '（空）'; });

      root.appendChild(menu);
      var hostEl = root.host || root;
      var hostRect = hostEl.getBoundingClientRect();
      var thRect = th.getBoundingClientRect();
      var left = thRect.left - hostRect.left;
      menu.style.top = Math.min(thRect.bottom - hostRect.top + 6, hostRect.height - 200) + 'px';
      menu.style.left = Math.max(4, Math.min(left, hostRect.width - 280)) + 'px';

      menu.addEventListener('click', function (e) { e.stopPropagation(); });
      menu.querySelector('[data-act=ok]').addEventListener('click', function () {
        var boxes = menu.querySelectorAll('input[type=checkbox]');
        var all = boxes.length;
        var checkedCount = 0;
        Array.prototype.forEach.call(boxes, function (b) { if (b.checked) checkedCount++; });
        if (checkedCount === all) {
          delete state.filters[colIdx];
          btn.classList.remove('on');
        } else {
          var set = new Set();
          Array.prototype.forEach.call(boxes, function (b) {
            if (b.checked) set.add(values[parseInt(b.value, 10)]);
          });
          state.filters[colIdx] = set;
          btn.classList.add('on');
        }
        closeMenu();
        apply();
      });
      menu.querySelector('[data-act=clear]').addEventListener('click', function () {
        delete state.filters[colIdx];
        btn.classList.remove('on');
        closeMenu();
        apply();
      });
    }

    document.addEventListener('click', closeMenu);
    apply();
  }

  /* ---------------- 文本 / Markdown / HTML ---------------- */
  var TEXT_CSS = [
    ':host{display:block;background:#FFFFFF;border:1px solid #E2E6EC;border-radius:16px;padding:24px 26px;box-sizing:border-box;min-height:100%}',
    'body{font-size:16px;line-height:1.85;color:#3B424B}',
    'img{max-width:100%;height:auto}',
    'a{color:#0B63C5}',
    'table{border-collapse:collapse;font-size:14px;margin:8px 0}td,th{border:1px solid #E2E6EC;padding:7px 10px}',
    'th{background:#F2F4F7;color:#59616C}',
    'code{background:#EEF1F5;border-radius:4px;padding:1px 5px;font-family:ui-monospace,Consolas,monospace}',
    'blockquote{margin:8px 0;padding:8px 14px;border-left:3px solid #0B7285;background:rgba(11,114,133,.06);color:#59616C}',
    'pre{white-space:pre-wrap;word-break:break-word;font-family:inherit}',
    'h1,h2,h3,h4{color:#14171C}'
  ].join('');

  function loadText() {
    fetch('/api/file/' + D.id + '/text', { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        body.innerHTML = '';
        /* 统一放进可滚动容器：md/txt 长内容可整体上下滚动 */
        var shell = document.createElement('div');
        shell.className = 'text-shell';
        body.appendChild(shell);
        if (j.type === 'text') {
          var wrap = document.createElement('article');
          wrap.className = 'txt-body';
          var pre = document.createElement('pre');
          pre.textContent = j.text || '';
          wrap.appendChild(pre);
          shell.appendChild(wrap);
          var sizes = [14, 16, 18, 20];
          var idx = 1;
          toolButton('A-', '减小字号', function () {
            idx = Math.max(0, idx - 1);
            wrap.style.fontSize = sizes[idx] + 'px';
          });
          toolButton('A+', '增大字号', function () {
            idx = Math.min(sizes.length - 1, idx + 1);
            wrap.style.fontSize = sizes[idx] + 'px';
          });
        } else {
          var host = document.createElement('div');
          host.className = 'shadow-host text-host';
          shell.appendChild(host);
          var root = shadowHost(host, TEXT_CSS);
          var inner = document.createElement('div');
          inner.innerHTML = j.html || '';
          root.appendChild(inner);
        }
        startView();
      })
      .catch(function () { showState(ICON.doc, '内容加载失败，请重试', '', true); });
  }

  /* ---------------- 图片 ---------------- */
  function loadImage() {
    body.innerHTML = '';
    var shell = document.createElement('div');
    shell.className = 'image-shell';
    var img = document.createElement('img');
    img.className = 'zoomable';
    img.alt = D.title;
    img.src = D.stream + '?variant=original';
    shell.appendChild(img);
    body.appendChild(shell);

    var scale = 1, tx = 0, ty = 0, pointers = {}, startDist = 0, startScale = 1, dragging = false, lx = 0, ly = 0;

    function apply() {
      img.style.transform = 'translate(' + tx + 'px,' + ty + 'px) scale(' + scale + ')';
    }
    img.addEventListener('load', startView);
    img.addEventListener('error', function () { showState(ICON.image, '图片加载失败', '', true); });

    shell.addEventListener('pointerdown', function (e) {
      pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
      var ids = Object.keys(pointers);
      if (ids.length === 2) {
        var a = pointers[ids[0]], b = pointers[ids[1]];
        startDist = Math.hypot(a.x - b.x, a.y - b.y);
        startScale = scale;
      } else {
        dragging = true; lx = e.clientX; ly = e.clientY;
      }
    });
    shell.addEventListener('pointermove', function (e) {
      if (!pointers[e.pointerId]) return;
      pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
      var ids = Object.keys(pointers);
      if (ids.length === 2 && startDist > 0) {
        var a = pointers[ids[0]], b = pointers[ids[1]];
        var d = Math.hypot(a.x - b.x, a.y - b.y);
        scale = Math.max(1, Math.min(5, startScale * (d / startDist)));
        apply();
      } else if (dragging && scale > 1) {
        tx += e.clientX - lx; ty += e.clientY - ly;
        lx = e.clientX; ly = e.clientY;
        apply();
      }
    });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach(function (ev) {
      shell.addEventListener(ev, function (e) {
        delete pointers[e.pointerId];
        dragging = false;
      });
    });
    var lastTap = 0;
    shell.addEventListener('click', function () {
      var now = Date.now();
      if (now - lastTap < 300) {
        scale = scale > 1 ? 1 : 2;
        if (scale === 1) { tx = 0; ty = 0; }
        apply();
      }
      lastTap = now;
    });
  }

  /* ---------------- 媒体 ---------------- */
  function loadMedia() {
    var media = document.getElementById('media');
    if (!media) return;
    var fired = false;
    function ok() {
      if (fired) return;
      fired = true;
      startView();
    }
    if (media.readyState >= 1) ok();
    media.addEventListener('loadedmetadata', ok);
    media.addEventListener('playing', ok);
    media.addEventListener('error', function () {
      if (D.fmt === 'video') {
        showState(ICON.warn, '视频加载失败', '该视频暂不支持在线播放。', false);
      } else {
        showState(ICON.audio, '音频加载失败，请联系教师', '', true);
      }
    });
  }

  /* ---------------- 分发 ---------------- */
  function boot() {
    if (D.kind === 'note') { startView(); return; }
    var fmt = D.fmt;
    if (fmt === 'pdf' || fmt === 'word' || fmt === 'ppt') {
      // PDF / Word / PPT 统一由 pdf.js 官方 viewer（iframe + 工具栏）渲染。
      // 页面一打开即计入已读；教师预览 D.track=false 时 startView 内部直接返回。
      startView();
      if (fmt === 'pdf') return;                 // iframe 已在模板中渲染
      if (D.status === 'ready') return;          // 转换完成，iframe 已在模板中渲染
      if (D.status === 'failed') {
        var rb = document.getElementById('retry-btn');
        if (rb) rb.addEventListener('click', function () { location.reload(); });
        return;
      }
      pollStatus(function () { location.replace(location.href.split('#')[0]); });
      return;
    }
    if (fmt === 'excel') { loadSheet(); return; }
    if (fmt === 'txt' || fmt === 'md') { loadText(); return; }
    if (fmt === 'image') { loadImage(); return; }
    if (fmt === 'audio' || fmt === 'video') {
      /* 视频：H.265 会在服务端自动转码为 H.264，转码期间轮询等待 */
      if (fmt === 'video' && D.status === 'pending') {
        showState(ICON.clock, '视频转码中，请稍候…', '高编码视频（如 H.265）会自动转为兼容的 H.264，完成后自动打开');
        pollStatus(function () { location.replace(location.href.split('#')[0]); });
        return;
      }
      loadMedia();
      return;
    }
    showState(ICON.doc, '该格式暂不支持预览', '', false);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
