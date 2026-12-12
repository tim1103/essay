/* 成绩下发向导：上传 → 结构 → 匹配（逐行改绑） → 按行绑定发布 */
(function () {
  'use strict';

  var D = {};
  try { D = JSON.parse(document.getElementById('wizard-data').textContent) || {}; } catch (e) {}
  window.SCOPE_DATA = { classes: D.classes || [], students: D.students || [] };

  var gid = D.gradeId ? parseInt(D.gradeId, 10) : null;
  var header = [];
  var rows = [];
  var step = 1;

  var LABEL_CLASS = { matched: 'green', unmatched: 'gray', dup_name: 'red', multi_match: 'amber', conflict: 'purple', manual_rebound: 'blue' };

  function goto(n) {
    step = n;
    Array.prototype.forEach.call(document.querySelectorAll('.wiz-pane'), function (p) {
      p.classList.toggle('active', parseInt(p.getAttribute('data-pane'), 10) === n);
    });
    Array.prototype.forEach.call(document.querySelectorAll('.step'), function (s) {
      var k = parseInt(s.getAttribute('data-step'), 10);
      s.classList.toggle('active', k === n);
      s.classList.toggle('done', k < n);
    });
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  /* ---------------- 第一步：上传 ---------------- */
  var fileInput = document.getElementById('grade-file');
  var fileLabel = document.getElementById('grade-file-name');
  if (fileInput && fileLabel) {
    fileInput.addEventListener('change', function () {
      var f = fileInput.files && fileInput.files[0];
      fileLabel.textContent = f ? f.name : '未选择文件';
      fileLabel.classList.toggle('has', !!f);
    });
  }

  document.getElementById('btn-upload').addEventListener('click', function () {
    var f = document.getElementById('grade-file').files[0];
    if (!f) { T.toast('请选择 Excel 文件', 'err'); return; }
    var fd = new FormData();
    fd.append('file', f);
    var btn = this;
    btn.disabled = true;
    fetch('/api/grades/upload', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'X-CSRF-Token': T.csrf, 'X-Requested-With': 'fetch' },
      body: fd
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok) throw new Error(res.j.message || '上传失败');
        gid = res.j.grade_id;
        fillSheets(res.j.sheets, null);
        T.toast('已上传：' + res.j.title, 'ok');
        goto(2);
      })
      .catch(function (e) { T.toast(e.message, 'err'); })
      .then(function () { btn.disabled = false; });
  });

  function fillSheets(sheets, current) {
    var sel = document.getElementById('sheet-select');
    sel.innerHTML = '';
    (sheets || []).forEach(function (name) {
      var o = document.createElement('option');
      o.value = name;
      o.textContent = name;
      if (current && name === current) o.selected = true;
      sel.appendChild(o);
    });
  }

  /* ---------------- 第二步：结构 ---------------- */
  var identSelects = {
    no: document.getElementById('ident-no'),
    exam: document.getElementById('ident-exam'),
    name: document.getElementById('ident-name'),
    class: document.getElementById('ident-class')
  };

  function fillIdent(head) {
    Object.keys(identSelects).forEach(function (key) {
      var sel = identSelects[key];
      sel.innerHTML = '<option value="">（不使用）</option>';
      head.forEach(function (h, i) {
        var o = document.createElement('option');
        o.value = String(i);
        o.textContent = (i + 1) + '. ' + (h || '（空）');
        sel.appendChild(o);
      });
    });
  }

  function identPayload() {
    var out = {};
    Object.keys(identSelects).forEach(function (k) {
      var v = identSelects[k].value;
      if (v !== '') out[k] = parseInt(v, 10);
    });
    return out;
  }

  function parse(thenGoto) {
    if (!gid) { T.toast('请先上传成绩表', 'err'); return; }
    var payload = {
      grade_id: gid,
      sheet: document.getElementById('sheet-select').value,
      header_rows: parseInt(document.getElementById('header-rows').value, 10),
      ident_columns: identPayload()
    };
    var usable = Object.keys(payload.ident_columns).length > 0;
    if (!usable) delete payload.ident_columns;

    T.api('POST', '/api/grades/parse', payload).then(function (j) {
      header = j.header || [];
      rows = j.rows || [];
      fillIdent(header);
      var ident = j.ident || {};
      Object.keys(identSelects).forEach(function (k) {
        identSelects[k].value = ident[k] === undefined ? '' : String(ident[k]);
      });
      renderPreview();
      document.getElementById('match-summary').textContent =
        '共 ' + j.total + ' 行，已匹配 ' + j.matched + ' 行';
      if (thenGoto !== false) goto(3);
    }).catch(function (e) { T.toast(e.message, 'err'); });
  }

  document.getElementById('btn-parse').addEventListener('click', function () { parse(true); });

  /* ---------------- 第三步：预览 ---------------- */
  function renderPreview() {
    var head = document.getElementById('preview-head');
    var body = document.getElementById('preview-body');
    var html = '';
    header.forEach(function (h) { html += '<th>' + esc(h) + '</th>'; });
    html += '<th style="width:90px">状态</th><th style="width:160px">匹配学生</th><th style="width:80px">操作</th>';
    head.innerHTML = html;

    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="' + (header.length + 3) + '" class="empty-row">没有数据行</td></tr>';
      return;
    }
    var out = '';
    rows.forEach(function (r) {
      out += '<tr data-rid="' + r.id + '">';
      r.cells.forEach(function (c) { out += '<td class="nowrap">' + esc(c) + '</td>'; });
      out += '<td><span class="badge ' + (LABEL_CLASS[r.match_status] || 'gray') + '">' +
        esc(r.match_label || r.match_status) + '</span></td>';
      out += '<td class="nowrap">' + (r.student_id ? esc(r.student_id) : '<span class="hint-text">未绑定</span>') + '</td>';
      out += '<td><button class="btn sm" data-bind="' + r.id + '">改绑</button></td></tr>';
    });
    body.innerHTML = out;
  }

  document.getElementById('preview-body').addEventListener('click', function (e) {
    var btn = e.target.closest('[data-bind]');
    if (!btn) return;
    var rid = btn.getAttribute('data-bind');
    var html = '<h3>改绑学生</h3>' +
      '<input class="input" id="bind-filter" placeholder="按学号/姓名/班级筛选" style="margin-bottom:8px">' +
      '<select class="input" id="bind-select" size="10" style="width:100%">' +
      (D.students || []).map(function (s) {
        return '<option value="' + esc(s.id) + '">' + esc(s.id + ' ' + s.name + '（' + (s.class_name || '—') + '）') + '</option>';
      }).join('') + '</select>' +
      '<div class="modal-foot"><button class="btn" data-act="cancel">取消</button>' +
      '<button class="btn primary" data-act="save">确认改绑</button></div>';
    var m = T.modal(html, { wide: true });
    m.el.querySelector('#bind-filter').addEventListener('input', function (e2) {
      var q = e2.target.value.trim().toLowerCase();
      Array.prototype.forEach.call(m.el.querySelectorAll('#bind-select option'), function (o) {
        o.hidden = q && o.textContent.toLowerCase().indexOf(q) < 0;
      });
    });
    m.el.querySelector('[data-act=cancel]').addEventListener('click', function () { m.close(); });
    m.el.querySelector('[data-act=save]').addEventListener('click', function () {
      var sid = m.el.querySelector('#bind-select').value;
      if (!sid) { T.toast('请选择学生', 'err'); return; }
      T.api('PATCH', '/api/grade-rows/' + rid + '/bind', { student_id: sid }).then(function () {
        m.close();
        T.toast('已改绑', 'ok');
        // 局部更新而不是重新 parse：全量解析会重建 grade_rows，把手工改绑冲掉
        rows.forEach(function (r) {
          if (String(r.id) === String(rid)) {
            r.student_id = sid;
            r.match_status = 'manual_rebound';
            r.match_label = '已手动改绑';
          }
        });
        renderPreview();
      }).catch(function (err) { T.toast(err.message, 'err'); });
    });
  });

  document.getElementById('btn-refresh').addEventListener('click', function () { parse(false); });

  /* ---------------- 第三步：按行绑定发布 ---------------- */
  // 权限由匹配结果决定，不再让教师选全局范围：匹配到的行按学生本人绑定，
  // 未匹配 / 同名冲突 / 改绑失败的行没有学生身份，自动跳过、不发布。
  document.getElementById('btn-publish').addEventListener('click', function () {
    if (!gid) { T.toast('请先上传成绩表', 'err'); return; }
    if (!rows.length) { T.toast('请先解析成绩表', 'err'); return; }
    var matched = rows.filter(function (r) { return !!r.student_id; }).length;
    if (!matched) { T.toast('没有匹配到任何学生，无法发布', 'err'); return; }
    var skipped = rows.length - matched;
    T.confirm({
      title: '确认发布成绩',
      text: '确认后，' + matched + ' 名匹配学生可查看本人成绩（每人仅本人一行）。',
      note: skipped ? ('另有 ' + skipped + ' 行未匹配，将自动跳过、不发布。') : '所有行均已匹配。',
      ok: '确认发布', danger: false
    }).then(function (ok) {
      if (!ok) return;
      var btn = document.getElementById('btn-publish');
      btn.disabled = true;
      T.api('POST', '/api/grades/' + gid + '/confirm', {})
        .then(function (j) {
          T.toast(j.message || '已发布', 'ok');
          setTimeout(function () { location.href = appUrl('/teacher/grades'); }, 700);
        })
        .catch(function (e) { T.toast(e.message, 'err'); btn.disabled = false; });
    });
  });

  /* ---------------- 恢复草稿 ---------------- */
  if (gid) {
    T.api('GET', '/api/grades/' + gid + '/sheets').then(function (j) {
      fillSheets(j.sheets, j.sheet_name);
      document.getElementById('header-rows').value = String(j.header_rows || 1);
      document.getElementById('upload-note').textContent = '草稿：' + j.title + '（已上传，继续指定结构）';
      goto(2);
    }).catch(function () { /* 忽略 */ });
  }
})();
