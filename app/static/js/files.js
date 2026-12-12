/* 文件管理：明细抽屉（查看逐学生打开 + 就地改权限）+ 行内编辑权限/改绑/换文件夹 */
(function () {
  'use strict';

  var cfg = {};
  try { cfg = JSON.parse(document.getElementById('files-data').textContent) || {}; } catch (e) {}
  window.SCOPE_DATA = { classes: cfg.classes || [], students: cfg.students || [] };

  var table = document.getElementById('file-table');
  if (!table) return;

  /* ---------------- 编辑弹窗（表格与抽屉共用） ---------------- */
  function openEdit(id, title, scope, bound, folder, fmt, match, targets) {
    var initialIds = (targets || '').split('|').filter(function (x) { return x; });
    if (!initialIds.length && bound) initialIds = [bound];
    var html = '<h3>编辑 · ' + T.esc(title) + '</h3>' +
      '<p class="hint-text">权限改变立即生效；改为非“一位同学”会自动清除绑定，文件从“我的报告”移入“班级资料”。</p>' +
      '<div class="panel-title" style="margin-top:10px">权限</div>' +
      '<div id="edit-scope"></div>' +
      '<div class="panel-title" style="margin-top:14px">文件夹</div>' +
      '<select class="input" id="edit-folder" style="width:100%"><option value="">（不放入文件夹）</option>' +
      (cfg.folders || []).map(function (f) {
        return '<option value="' + f.id + '"' + (String(f.id) === String(folder) ? ' selected' : '') + '>' + T.esc(f.name) + '</option>';
      }).join('') + '</select>' +
      '<p class="danger-note" style="margin-top:10px">注意：若该文件发送日期已超出当前 N 天窗口，学生端会显示为置灰项。</p>' +
      '<div class="modal-foot"><button class="btn" data-act="cancel">取消</button>' +
      '<button class="btn primary" data-act="save">保存</button></div>';

    var m = T.modal(html, { wide: true });
    var host = m.el.querySelector('#edit-scope');
    T.scopePicker(host, { type: scope, ids: initialIds });

    if (fmt === 'word' || fmt === 'ppt' || fmt === 'excel') {
      var retry = document.createElement('button');
      retry.className = 'btn sm';
      retry.textContent = '重新转换';
      retry.style.marginTop = '10px';
      retry.addEventListener('click', function () {
        T.api('POST', '/api/files/' + id + '/retry-convert')
          .then(function () { T.toast('已重新加入转换队列', 'ok'); })
          .catch(function (err) { T.toast(err.message, 'err'); });
      });
      m.el.querySelector('#edit-folder').after(retry);
    }
    if (match && match !== 'matched' && match !== 'manual_rebound') {
      var LABELS = { unmatched: '未匹配', dup_name: '重名', multi_match: '多匹配', conflict: '冲突' };
      var tip = document.createElement('p');
      tip.className = 'hint-text';
      tip.textContent = '识别状态：' + (LABELS[match] || match) + '（待处理）。改绑到具体学生后学生即可见。';
      host.parentNode.insertBefore(tip, host);
    }

    m.el.querySelector('[data-act=cancel]').addEventListener('click', function () { m.close(); });
    m.el.querySelector('[data-act=save]').addEventListener('click', function () {
      var s = T.getScope(host);
      if (s.type !== 'none' && s.type !== 'grade' && !s.ids.length) {
        T.toast('请选择权限目标，或改为“不设置（仅教师）”', 'err');
        return;
      }
      var folderVal = m.el.querySelector('#edit-folder').value;
      T.api('PATCH', '/api/files/' + id, {
        scope: s,
        folder_id: folderVal ? parseInt(folderVal, 10) : null
      }).then(function (j) {
        m.close();
        T.toast(j.message || '已保存', 'ok');
        setTimeout(function () { location.reload(); }, 500);
      }).catch(function (err) { T.toast(err.message, 'err'); });
    });
    return m;
  }

  /* ---------------- 明细抽屉 ---------------- */
  var fdId = null, fdData = null, fdFilterMode = 'all';

  function openDetail(id, title) {
    fdId = id; fdFilterMode = 'all';
    document.getElementById('fd-title').textContent = title;
    document.getElementById('fd-meta').textContent = '加载中…';
    document.getElementById('fd-rows').innerHTML = '<tr><td colspan="5" class="empty-row">加载中…</td></tr>';
    document.getElementById('fd-mask').classList.add('on');
    document.getElementById('fd-drawer').classList.add('on');
    T.api('GET', '/api/files/' + id + '/detail').then(function (j) {
      fdData = j;
      document.getElementById('fd-title').textContent = j.title || title;
      document.getElementById('fd-meta').textContent =
        (j.total + ' 名学生可见 · 打开率按人数统计');
      document.getElementById('fd-opened').textContent = j.opened;
      document.getElementById('fd-unopened').textContent = j.unopened;
      document.getElementById('fd-rate').textContent = j.rate + '%';
      // 抽屉里就地编辑：用当前行数据构造 scopePicker 初值
      var tr = table.querySelector('tr[data-id="' + id + '"]');
      document.getElementById('fd-edit').onclick = function () {
        openEdit(
          id, j.title || title,
          tr ? (tr.getAttribute('data-scope') || 'none') : (j.scope_type || 'none'),
          tr ? (tr.getAttribute('data-bound') || '') : (j.bound_student_id || ''),
          tr ? (tr.getAttribute('data-folder') || '') : '',
          tr ? (tr.getAttribute('data-fmt') || '') : '',
          tr ? (tr.getAttribute('data-match') || '') : '',
          tr ? (tr.getAttribute('data-targets') || '') : ''
        );
      };
      renderFdRows();
    }).catch(function (err) {
      document.getElementById('fd-rows').innerHTML =
        '<tr><td colspan="5" class="empty-row">' + T.esc(err.message || '加载失败') + '</td></tr>';
    });
  }

  function renderFdRows() {
    var rows = (fdData && fdData.items) || [];
    var shown = rows.filter(function (r) {
      if (fdFilterMode === 'open') return r.opened;
      if (fdFilterMode === 'unopen') return !r.opened;
      return true;
    });
    if (!shown.length) {
      document.getElementById('fd-rows').innerHTML = '<tr><td colspan="5" class="empty-row">没有符合条件的学生</td></tr>';
      return;
    }
    document.getElementById('fd-rows').innerHTML = shown.map(function (r) {
      var st = r.opened ? '<span class="badge green">已打开</span>' : '<span class="badge gray">未打开</span>';
      var last = r.last_open ? String(r.last_open).replace('T', ' ').slice(0, 16) : '—';
      return '<tr><td>' + T.esc(r.name) + '</td><td>' + T.esc(r.class_name || '—') + '</td>' +
        '<td>' + st + '</td><td class="mono">' + (r.count || '—') + '</td><td class="nowrap">' + last + '</td></tr>';
    }).join('');
  }

  function fdFilter(mode, el) {
    fdFilterMode = mode;
    var btns = document.querySelectorAll('.fd-tools .btn');
    for (var i = 0; i < btns.length; i++) btns[i].classList.remove('on');
    el.classList.add('on');
    renderFdRows();
  }

  function closeDetail() {
    document.getElementById('fd-mask').classList.remove('on');
    document.getElementById('fd-drawer').classList.remove('on');
  }

  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeDetail(); });

  // 同批报告分组展开/收起
  function toggleBatch(batch) {
    var head = document.querySelector('[data-batch-head="' + batch + '"]');
    if (!head) return;
    var collapsed = head.classList.toggle('collapsed');
    document.querySelectorAll('[data-batch-child="' + batch + '"]').forEach(function (r) {
      r.classList.toggle('collapsed', collapsed);
    });
  }

  /* ---------------- 视图切换：文件列表 / 班级汇总 ---------------- */
  var fdTabs = document.getElementById('fd-tabs');
  if (fdTabs) {
    fdTabs.addEventListener('click', function (e) {
      var b = e.target.closest('[data-view]');
      if (!b) return;
      var v = b.getAttribute('data-view');
      Array.prototype.forEach.call(fdTabs.querySelectorAll('button'), function (x) {
        x.classList.toggle('on', x === b);
      });
      Array.prototype.forEach.call(document.querySelectorAll('.fd-view'), function (s) {
        s.hidden = (s.getAttribute('data-view') !== v);
      });
    });
  }

  /* ---------------- 文档级事件委托（CSP 禁止 inline onclick，全部走 data 属性） ---------------- */
  document.addEventListener('click', function (e) {
    // 文件名链接 / 阅读进度都带 data-detail，交给表格委托前先拦截文件名链接的跳转
    var nameLink = e.target.closest('.file-name-link');
    if (nameLink) e.preventDefault();
    var tg = e.target.closest('[data-toggle-batch]');
    if (tg) { toggleBatch(tg.getAttribute('data-toggle-batch')); return; }
    if (e.target.closest('#fd-close')) { closeDetail(); return; }
    if (e.target.id === 'fd-mask') { closeDetail(); return; }
    var ff = e.target.closest('[data-fd-filter]');
    if (ff) { fdFilter(ff.getAttribute('data-fd-filter'), ff); return; }
  });

  /* ---------------- 表格事件委托 ---------------- */
  table.addEventListener('click', function (e) {
    var det = e.target.closest('[data-detail]');
    if (det) {
      openDetail(det.getAttribute('data-detail'), det.getAttribute('data-title') || '文件明细');
      return;
    }
    var btn = e.target.closest('[data-edit]');
    if (!btn) return;
    var tr = btn.closest('tr');
    openEdit(
      tr.getAttribute('data-id'), tr.getAttribute('data-title'),
      tr.getAttribute('data-scope') || 'none',
      tr.getAttribute('data-bound') || '', tr.getAttribute('data-folder') || '',
      tr.getAttribute('data-fmt'), tr.getAttribute('data-match') || '',
      tr.getAttribute('data-targets') || ''
    );
  });
})();
