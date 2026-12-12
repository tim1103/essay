/* 上传向导：添加文件 → 识别学生 → 确认发布（第 3 步随识别方式变化）
   自动模式：命中即绑本人、不显示发布范围；待确认文件默认公共资料，可改绑学生（搜索+候选）或仅教师暂存。
   公共模式：第 3 步统一选发布范围。确认前仅暂存，离开丢弃（导航拦截 + popstate + sendBeacon + 服务端 TTL）。 */
(function () {
  'use strict';

  var D = {};
  try { D = JSON.parse(document.getElementById('upload-data').textContent) || {}; } catch (e) {}
  var token = D.token;
  var csrf = D.csrf;
  window.SCOPE_DATA = { classes: D.classes || [], students: D.students || [] };

  var items = [];            // 暂存文件（后端 _public_item）
  var mode = 'auto';         // auto / none
  var selected = {};         // 第 2 步勾选
  var decisions = {};        // itemId -> {choice:'public'|'student'|'teacher', studentIds:[]}
  var pubScope = { type: 'grade', ids: [] };  // 公共模式发布范围，默认全班可见
  var dirty = false;
  var done = false;
  var cur = 1;

  var LABEL_CLASS = {
    matched: 'green', unmatched: 'gray', dup_name: 'red',
    multi_match: 'amber', conflict: 'purple', manual_rebound: 'blue'
  };

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function fmtExt(name) { var m = String(name || '').match(/\.([^.]+)$/); return m ? m[1].toUpperCase() : 'FILE'; }
  function isMatched(it) { return it.match_status === 'matched' && it.student_id; }
  function todoItems() { return items.filter(function (it) { return !isMatched(it); }); }
  function matchedItems() { return items.filter(isMatched); }

  /* ---------------- 步骤导航 ---------------- */
  function panelId() { return cur === 3 ? (mode === 'auto' ? '3a' : '3b') : String(cur); }
  function go(n) {
    cur = Math.max(1, Math.min(3, n));
    var pid = panelId();
    var panels = document.querySelectorAll('[data-panel]');
    Array.prototype.forEach.call(panels, function (p) { p.hidden = (p.getAttribute('data-panel') !== pid); });
    var steps = document.querySelectorAll('.up-step');
    var lines = document.querySelectorAll('.up-line');
    Array.prototype.forEach.call(steps, function (s, i) {
      s.classList.toggle('active', i + 1 === cur);
      s.classList.toggle('done', i + 1 < cur);
      s.querySelector('.num').textContent = (i + 1 < cur) ? '✓' : String(i + 1);
    });
    Array.prototype.forEach.call(lines, function (l, i) { l.classList.toggle('done', i + 1 < cur); });
    $('step3title').textContent = mode === 'auto' ? '安置待确认' : '发布范围';
    $('step3sub').textContent = mode === 'auto' ? '仅未命中/冲突' : '谁可以看到';
    $('btn-prev').disabled = cur === 1;
    $('btn-next').textContent = cur === 1 ? '下一步：识别学生' : '下一步：确认发布';
    $('btn-next').hidden = cur === 3;
    $('btn-confirm').hidden = cur !== 3;
    $('btn-confirm').disabled = items.length === 0;
    var state = cur === 1 ? '第 1 步 / 共 3 步 · 点「确认上传」后才发布'
      : (cur === 2 ? '第 2 步 / 共 3 步 · 命中学生的报告将自动绑定本人'
        : (mode === 'auto' ? '第 3 步 / 共 3 步 · 只处理未识别准的文件' : '第 3 步 / 共 3 步 · 选好范围后点「确认上传」'));
    $('state-text').textContent = state;
    if (cur === 3) renderStep3();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  Array.prototype.forEach.call(document.querySelectorAll('.up-step'), function (s) {
    s.addEventListener('click', function () { go(+s.getAttribute('data-go')); });
  });
  $('btn-prev').addEventListener('click', function () { go(cur - 1); });
  $('btn-next').addEventListener('click', function () {
    if (cur === 1 && !items.length) { T.toast('请先添加文件', 'err'); return; }
    go(cur + 1);
  });

  /* ---------------- 渲染：步骤 1 文件列表 ---------------- */
  function renderStage() {
    $('stage-count').textContent = items.length;
    $('btn-confirm').textContent = '确认上传（' + items.length + '）';
    if (!items.length) {
      $('stage-list').innerHTML = '<div class="up-filerow"><div class="up-meta"><span>暂存列表为空，先添加文件</span></div></div>';
      return;
    }
    $('stage-list').innerHTML = items.map(function (it) {
      return '<div class="up-filerow" data-id="' + esc(it.id) + '">' +
        '<div class="up-fico">' + esc(fmtExt(it.orig_name)) + '</div>' +
        '<div class="up-meta"><b title="' + esc(it.orig_name) + '">' + esc(it.orig_name) + '</b>' +
        '<span>' + esc(it.size_text || '') + ' · ' + esc(it.fmt_key || '') + (it.rel_dir ? ' · 目录 ' + esc(it.rel_dir) : '') + '</span></div>' +
        '<span class="up-badge ' + (LABEL_CLASS[it.match_status] || 'gray') + '">' + esc(it.match_label || '') + '</span>' +
        '<button class="up-x" data-del="' + esc(it.id) + '" title="移除">✕</button></div>';
    }).join('');
  }

  /* ---------------- 渲染：步骤 2 识别结果 ---------------- */
  function renderMatch() {
    if (!items.length) {
      $('match-body').innerHTML = '<tr><td colspan="5" class="empty-row">暂无文件</td></tr>';
      return;
    }
    $('match-body').innerHTML = items.map(function (it) {
      var who = it.student_id ? esc(it.student_id + ' ' + (it.student_name || '')) : '—';
      var sel = '<input type="checkbox" data-sel="' + esc(it.id) + '"' + (selected[it.id] ? ' checked' : '') + '>';
      if (mode === 'auto') {
        sel += ' <select class="input input-sm" data-rebind="' + esc(it.id) + '"><option value="">—</option>' +
          (D.students || []).map(function (s) {
            return '<option value="' + esc(s.id) + '"' + (it.student_id === s.id ? ' selected' : '') + '>' +
              esc(s.name + ' · ' + s.id) + '</option>';
          }).join('') + '</select>';
      }
      return '<tr data-id="' + esc(it.id) + '">' +
        '<td>' + sel + '</td>' +
        '<td class="nm" title="' + esc(it.orig_name) + '">' + esc(it.orig_name) + '</td>' +
        '<td>' + who + '</td>' +
        '<td><span class="up-badge ' + (LABEL_CLASS[it.match_status] || 'gray') + '">' + esc(it.match_label || '') + '</span></td>' +
        '<td class="note">' + esc(it.match_note || '') + '</td></tr>';
    }).join('');
  }

  /* ---------------- 渲染：步骤 3 ---------------- */
  function renderStep3() {
    if (mode === 'auto') renderStep3Auto();
    else renderStep3Pub();
  }

  function renderStep3Auto() {
    var mt = matchedItems(), td = todoItems();
    $('sum-matched').textContent = mt.length;
    $('sum-todo').textContent = td.length;
    $('auto-bound').innerHTML = mt.length ? mt.map(function (it) {
      return '<div class="up-autorow"><div class="up-fico">' + esc(fmtExt(it.orig_name)) + '</div>' +
        '<div class="up-meta"><b>' + esc(it.orig_name) + '</b><span>命中单一学生</span></div>' +
        '<span class="up-autotip">✓ 自动发给 ' + esc(it.student_name || it.student_id) + '</span></div>';
    }).join('') : '<div class="up-autorow"><div class="up-meta"><span>没有自动匹配的文件</span></div></div>';

    if (!td.length) {
      $('todo-list').innerHTML = '<div class="up-autorow"><div class="up-meta"><span>没有待确认文件，全部已自动匹配。</span></div></div>';
    } else {
      $('todo-list').innerHTML = td.map(function (it) {
        var d = decisions[it.id] || { choice: 'teacher', studentIds: [] };
        function opt(key, title, sub, sug) {
          return '<div class="up-opt' + (d.choice === key ? ' on' : '') + '" data-opt="' + key + '" data-item="' + esc(it.id) + '">' +
            '<b>' + title + '</b><span>' + sub + '</span>' + (sug ? '<span class="sug">' + sug + '</span>' : '') + '</div>';
        }
        var bound = (d.studentIds || []).map(function (sid) {
          var s = (D.students || []).filter(function (x) { return String(x.id) === String(sid); })[0];
          return s ? s.name : sid;
        }).join('、');
        return '<div class="up-todo" data-item="' + esc(it.id) + '">' +
          '<div class="th"><span class="up-badge ' + (LABEL_CLASS[it.match_status] || 'gray') + '">' + esc(it.match_label || '') + '</span>' +
          '<b title="' + esc(it.orig_name) + '">' + esc(it.orig_name) + '</b>' +
          '<span class="meta">' + esc(it.size_text || '') + '</span></div>' +
          '<div class="up-opts">' +
          opt('public', '设为公共资料', '全年级可见', '') +
          opt('student', '改绑学生', bound ? '→ ' + esc(bound) : '只发给指定同学') +
          opt('teacher', '仅教师可见', '学生暂不可见，可稍后处理', '默认') +
          '</div></div>';
      }).join('');
    }
    syncStudentPicker();
  }

  var pickerFor = null;  // 当前展开「改绑学生」的 itemId
  function syncStudentPicker() {
    var anyStudent = Object.keys(decisions).some(function (k) { return decisions[k].choice === 'student'; });
    $('student-picker').hidden = !anyStudent;
    if (!anyStudent) { pickerFor = null; return; }
    if (!pickerFor || !(decisions[pickerFor] && decisions[pickerFor].choice === 'student')) {
      pickerFor = Object.keys(decisions).filter(function (k) { return decisions[k].choice === 'student'; })[0];
    }
    var cur = items.filter(function (x) { return x.id === pickerFor; })[0];
    var label = $('student-picker').querySelector('label');
    if (label && cur) label.textContent = '为「' + cur.orig_name + '」选择接收学生（可多选）';
    renderStudentChips();
  }
  function renderStudentChips() {
    var kw = (($('student-search').value) || '').trim().toLowerCase();
    var curIds = (decisions[pickerFor] && decisions[pickerFor].studentIds) || [];
    var list = (D.students || []).filter(function (s) {
      return !kw || (String(s.name) + ' ' + String(s.id) + ' ' + (s.class_name || '')).toLowerCase().indexOf(kw) >= 0;
    });
    $('student-chips').innerHTML = list.length ? list.map(function (s) {
      var on = curIds.indexOf(String(s.id)) >= 0;
      return '<span class="up-chip' + (on ? ' on' : '') + '" data-sid="' + esc(s.id) + '">' +
        esc(s.name + ' · ' + s.id + (s.class_name ? ' · ' + s.class_name : '')) + '</span>';
    }).join('') : '<span class="hint-text">没有匹配的学生</span>';
  }

  function renderStep3Pub() {
    $('sum-public').textContent = items.length;
    var label = { none: '仅教师', grade: '全年级', class: '指定班级', multi_student: '指定学生' }[pubScope.type] || '全年级';
    $('scope-current').textContent = '当前范围：' + label;
    Array.prototype.forEach.call(document.querySelectorAll('#scope-cards .up-scope'), function (c) {
      c.classList.toggle('on', c.getAttribute('data-scope') === pubScope.type);
    });
    var host = $('scope-target-host');
    var show = pubScope.type === 'class' || pubScope.type === 'multi_student';
    $('scope-target').hidden = !show;
    if (!show) return;
    if (pubScope.type === 'class') {
      $('scope-target-label').textContent = '选择班级（单选）';
      host.innerHTML = '<select class="input" id="pub-class" style="width:100%"><option value="">请选择班级</option>' +
        (D.classes || []).map(function (c) {
          return '<option value="' + esc(c) + '"' + (pubScope.ids[0] === c ? ' selected' : '') + '>' + esc(c) + '</option>';
        }).join('') + '</select>';
    } else {
      $('scope-target-label').textContent = '选择学生（可多选）';
      host.innerHTML = '<div class="up-chips">' + (D.students || []).map(function (s) {
        var on = pubScope.ids.indexOf(String(s.id)) >= 0;
        return '<span class="up-chip' + (on ? ' on' : '') + '" data-pub-sid="' + esc(s.id) + '">' + esc(s.name + ' · ' + s.id) + '</span>';
      }).join('') + '</div>';
    }
  }

  /* ---------------- 事件：步骤 3A 三选一 / 学生搜索 ---------------- */
  $('todo-list').addEventListener('click', function (e) {
    var o = e.target.closest('[data-opt]');
    if (!o) return;
    var id = o.getAttribute('data-item');
    var choice = o.getAttribute('data-opt');
    var d = decisions[id] || { choice: 'public', studentIds: [] };
    d.choice = choice;
    decisions[id] = d;
    if (choice === 'student') pickerFor = id;
    renderStep3Auto();
  });
  $('student-search').addEventListener('input', renderStudentChips);
  $('student-chips').addEventListener('click', function (e) {
    var c = e.target.closest('[data-sid]');
    if (!c || !pickerFor) return;
    var sid = c.getAttribute('data-sid');
    var d = decisions[pickerFor];
    if (!d) return;
    d.studentIds = d.studentIds || [];
    var i = d.studentIds.indexOf(sid);
    if (i >= 0) d.studentIds.splice(i, 1); else d.studentIds.push(sid);
    renderStep3Auto();
    $('student-picker').hidden = false;
    $('student-search').focus();
  });

  /* ---------------- 事件：步骤 3B 范围选择 ---------------- */
  $('scope-cards').addEventListener('click', function (e) {
    var c = e.target.closest('[data-scope]');
    if (!c) return;
    var t = c.getAttribute('data-scope');
    pubScope = { type: t, ids: [] };
    renderStep3Pub();
  });
  $('scope-target-host').addEventListener('change', function (e) {
    if (e.target.id === 'pub-class') pubScope.ids = e.target.value ? [e.target.value] : [];
  });
  $('scope-target-host').addEventListener('click', function (e) {
    var c = e.target.closest('[data-pub-sid]');
    if (!c) return;
    var sid = c.getAttribute('data-pub-sid');
    var i = pubScope.ids.indexOf(sid);
    if (i >= 0) pubScope.ids.splice(i, 1); else pubScope.ids.push(sid);
    c.classList.toggle('on');
  });

  /* ---------------- 添加文件 ---------------- */
  var busy = 0;
  window.addEventListener('beforeunload', function (e) {
    if (!busy) return undefined;
    e.preventDefault();
    e.returnValue = '文件正在上传，离开会中断上传，确定要离开吗？';
    return e.returnValue;
  });

  function uploadFiles(fileList) {
    if (!fileList || !fileList.length) return;
    var fd = new FormData();
    fd.append('token', token);
    fd.append('mode', mode);
    Array.prototype.forEach.call(fileList, function (f) { fd.append('files', f); });
    T.toast('正在上传 ' + fileList.length + ' 个文件…', 'ok');
    busy++;
    fetch('/api/upload-session/add', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'X-CSRF-Token': csrf, 'X-Requested-With': 'fetch' },
      body: fd
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok) throw new Error(res.j.message || '上传失败');
        (res.j.items || []).forEach(function (it) { items.push(it); });
        dirty = items.length > 0;
        renderStage(); renderMatch();
        $('btn-confirm').disabled = items.length === 0;
        var msg = '已暂存 ' + (res.j.items || []).length + ' 个文件';
        if (res.j.skipped && res.j.skipped.length) {
          msg += '，' + res.j.skipped.length + ' 个被跳过：' + res.j.skipped[0].name + '（' + res.j.skipped[0].reason + '）';
        }
        T.toast(msg, res.j.skipped && res.j.skipped.length ? 'err' : 'ok');
      })
      .catch(function (e) { T.toast(e.message, 'err'); })
      .finally(function () { busy = Math.max(0, busy - 1); });
  }
  var dropzone = $('dropzone'), input = $('file-input');
  dropzone.addEventListener('click', function (e) { if (e.target.tagName !== 'INPUT') input.click(); });
  input.addEventListener('change', function (e) { uploadFiles(e.target.files); input.value = ''; });
  ['dragenter', 'dragover'].forEach(function (ev) {
    dropzone.addEventListener(ev, function (e) { e.preventDefault(); dropzone.classList.add('hot'); });
  });
  ['dragleave', 'drop'].forEach(function (ev) {
    dropzone.addEventListener(ev, function (e) { e.preventDefault(); dropzone.classList.remove('hot'); });
  });
  dropzone.addEventListener('drop', function (e) {
    if (e.dataTransfer && e.dataTransfer.files) uploadFiles(e.dataTransfer.files);
  });

  /* ---------------- 步骤 1：移除 ---------------- */
  $('stage-list').addEventListener('click', function (e) {
    var del = e.target.closest('[data-del]');
    if (!del) return;
    var id = del.getAttribute('data-del');
    T.api('DELETE', '/api/upload-session/' + token + '/item/' + id)
      .then(function () {
        items = items.filter(function (it) { return it.id !== id; });
        delete selected[id]; delete decisions[id];
        dirty = items.length > 0;
        renderStage(); renderMatch();
        $('btn-confirm').disabled = items.length === 0;
      })
      .catch(function (err) { T.toast(err.message, 'err'); });
  });

  /* ---------------- 步骤 2：识别方式切换 ---------------- */
  $('mode-seg').addEventListener('click', function (e) {
    var c = e.target.closest('[data-mode]');
    if (!c) return;
    var m = c.getAttribute('data-mode');
    if (m === mode) return;
    function applyMode() {
      mode = m;
      Array.prototype.forEach.call(document.querySelectorAll('#mode-seg .up-choice'), function (x) {
        x.classList.toggle('on', x.getAttribute('data-mode') === mode);
      });
      T.api('POST', '/api/upload-session/parse', { token: token, mode: mode })
        .then(function (j) {
          items = j.items || [];
          selected = {}; decisions = {}; pickerFor = null;
          renderStage(); renderMatch();
          T.toast(mode === 'auto' ? '已重新自动识别' : '已切换为公共资料模式', 'ok');
        })
        .catch(function (err) { T.toast(err.message, 'err'); });
    }
    if (Object.keys(decisions).length) {
      T.confirm({
        title: '切换识别方式',
        text: '切换后第 3 步已做的全部决定将被清空，需要重新设置。',
        note: '已暂存的文件不会丢失。', ok: '切换'
      }).then(function (ok) { if (ok) applyMode(); });
      return;
    }
    applyMode();
  });

  $('match-body').addEventListener('change', function (e) {
    var box = e.target.closest('[data-sel]');
    if (box) { selected[box.getAttribute('data-sel')] = box.checked; return; }
    var rb = e.target.closest('[data-rebind]');
    if (rb) {
      var id = rb.getAttribute('data-rebind');
      var it = items.filter(function (x) { return x.id === id; })[0];
      if (it) {
        it.student_id = rb.value || null;
        var stu = (D.students || []).filter(function (s) { return String(s.id) === String(rb.value); })[0];
        it.student_name = stu ? stu.name : '';
        if (rb.value) {
          it.match_status = 'manual_rebound';
          it.match_label = '已手动改绑';
          // 改绑必须同步写进 decisions：否则第 3 步仍按「默认」处理，个人报告会被发错范围
          decisions[id] = { choice: 'student', studentIds: [String(rb.value)] };
          pickerFor = id;
        } else {
          it.match_status = 'unmatched';
          it.match_label = '未匹配';
          delete decisions[id];
        }
        renderStage(); renderMatch();
        if (cur === 3) renderStep3();
      }
    }
  });

  $('btn-apply-selected').addEventListener('click', function () {
    var ids = Object.keys(selected).filter(function (k) { return selected[k]; });
    if (!ids.length) { T.toast('请先在上表勾选文件', 'err'); return; }
    ids.forEach(function (id) {
      var it = items.filter(function (x) { return x.id === id; })[0];
      if (!it) return;
      it.match_status = 'unmatched'; it.student_id = null; it.match_label = '公共';
      decisions[id] = { choice: 'public', studentIds: [] };
    });
    renderStage(); renderMatch();
    T.toast('已将 ' + ids.length + ' 个文件设为公共资料（第 3 步可再调整）', 'ok');
  });

  /* ---------------- 新建文件夹（两处共用逻辑） ---------------- */
  function bindNewFolder(btnId, nameId, selId) {
    $(btnId).addEventListener('click', function () {
      var name = $(nameId).value.trim();
      if (!name) { T.toast('请填写文件夹名称', 'err'); return; }
      var parent = $(selId).value;
      T.api('POST', '/api/folders', { name: name, parent_id: parent ? parseInt(parent, 10) : null })
        .then(function (j) {
          [selId === 'folder-select' ? 'folder-select-pub' : 'folder-select'].forEach(function (otherSel) {
            var opt = document.createElement('option');
            opt.value = j.id; opt.textContent = name;
            $(otherSel).appendChild(opt);
          });
          var opt2 = document.createElement('option');
          opt2.value = j.id; opt2.textContent = name;
          $(selId).appendChild(opt2);
          $(selId).value = String(j.id);
          $(nameId).value = '';
          T.toast('已创建并选中文件夹', 'ok');
        })
        .catch(function (err) { T.toast(err.message, 'err'); });
    });
  }
  bindNewFolder('btn-new-folder', 'new-folder-name', 'folder-select');
  bindNewFolder('btn-new-folder-pub', 'new-folder-name-pub', 'folder-select-pub');

  /* ---------------- 确认上传 ---------------- */
  $('btn-confirm').addEventListener('click', function () {
    if (!items.length) return;
    var payload = { token: token, mode: mode, folder_id: null, per_item: {} };

    if (mode === 'auto') {
      payload.scope = { type: 'none', ids: [] };  // 兜底：matched 由后端自动绑本人
      var bad = null;
      todoItems().forEach(function (it) {
        // 只发送教师明确选择过的项；未决定的项交给后端按「仅教师可见」处理，
        // 避免前端替老师默认「公共资料」而把个人报告发全年级。
        var d = decisions[it.id];
        if (!d) return;
        if (d.choice === 'public') {
          payload.per_item[it.id] = { scope: { type: 'grade', ids: [] } };
        } else if (d.choice === 'student') {
          var sids = (d.studentIds || []).map(String);
          if (!sids.length) { bad = bad || it.orig_name; return; }
          payload.per_item[it.id] = { scope: { type: sids.length === 1 ? 'single' : 'multi_student', ids: sids } };
        } else { // teacher
          payload.per_item[it.id] = { scope: { type: 'none', ids: [] } };
        }
      });
      if (bad) { T.toast('「' + bad + '」选择了改绑学生，请先搜索并选中接收人', 'err'); return; }
      payload.folder_id = $('folder-select').value ? parseInt($('folder-select').value, 10) : null;
    } else {
      if ((pubScope.type === 'class' || pubScope.type === 'multi_student') && !pubScope.ids.length) {
        T.toast('请选择发布范围的目标（班级/学生）', 'err'); return;
      }
      payload.scope = { type: pubScope.type, ids: pubScope.ids.map(String) };
      payload.folder_id = $('folder-select-pub').value ? parseInt($('folder-select-pub').value, 10) : null;
    }

    $('btn-confirm').disabled = true;
    T.api('POST', '/api/upload-session/confirm', payload)
      .then(function (j) {
        done = true; dirty = false;
        T.toast(j.message || '已发布', 'ok');
        setTimeout(function () { location.href = appUrl('/teacher/files'); }, 700);
      })
      .catch(function (err) { $('btn-confirm').disabled = false; T.toast(err.message || '确认失败', 'err'); });
  });

  /* ---------------- 取消并丢弃 ---------------- */
  $('btn-cancel').addEventListener('click', function () {
    T.confirm({
      title: '取消并丢弃', text: '将丢弃已暂存的 ' + items.length + ' 个文件，且不可恢复。',
      note: '确认后暂存文件立即删除。', ok: '丢弃并离开'
    }).then(function (ok) {
      if (!ok) return;
      T.api('POST', '/api/upload-session/abort', { token: token }).then(function () {
        done = true; dirty = false;
        location.href = appUrl('/teacher/files');
      });
    });
  });

  /* ---------------- 离开拦截 ---------------- */
  function guardThen(go) {
    if (!dirty || done) { go(); return; }
    T.confirm({
      title: '离开将丢弃已上传的文件',
      text: '当前有 ' + items.length + ' 个文件仅存在于暂存区，离开后会被立即删除。',
      note: '需要保留请先点击「确认上传」。', ok: '离开并丢弃'
    }).then(function (ok) {
      if (!ok) return;
      done = true;
      var fd = new Blob([JSON.stringify({ token: token, _csrf: csrf })], { type: 'application/json' });
      if (navigator.sendBeacon) navigator.sendBeacon('/api/upload-session/abort', fd);
      go();
    });
  }
  document.addEventListener('click', function (e) {
    var a = e.target.closest ? e.target.closest('a[href]') : null;
    if (!a) return;
    var href = a.getAttribute('href');
    if (!href || href.charAt(0) === '#' || a.target === '_blank') return;
    if (!dirty || done) return;
    e.preventDefault();
    guardThen(function () { location.href = appUrl(href); });
  }, true);
  history.pushState({ uploadGuard: 1 }, '', location.href);
  window.addEventListener('popstate', function () {
    if (!dirty || done) return;
    history.pushState({ uploadGuard: 1 }, '', location.href);
    guardThen(function () { location.href = appUrl('/teacher/files'); });
  });
  window.addEventListener('pagehide', function () {
    if (!dirty || done) return;
    var fd = new Blob([JSON.stringify({ token: token, _csrf: csrf })], { type: 'application/json' });
    if (navigator.sendBeacon) navigator.sendBeacon('/api/upload-session/abort', fd);
  });

  go(1);
})();
