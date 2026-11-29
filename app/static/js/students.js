/* 学生名单：新增 / 编辑 / 重置密码 / 停用 / Excel 导入 */
(function () {
  'use strict';

  function formHtml(s) {
    return '' +
      '<h3>' + (s ? '编辑学生' : '新增学生') + '</h3>' +
      '<label class="field"><span>学号（7 位数字，永不复用）</span>' +
      '<input name="id" maxlength="7" inputmode="numeric" value="' + (s ? T.esc(s.id) : '') + '"' + (s ? ' disabled' : '') + '></label>' +
      '<label class="field"><span>姓名</span><input name="name" value="' + (s ? T.esc(s.name) : '') + '"></label>' +
      '<label class="field"><span>班级</span><input name="class_name" value="' + (s ? T.esc(s.class_name) : '') + '"></label>' +
      '<label class="field"><span>考号（可选，成绩匹配用）</span><input name="exam_no" value="' + (s ? T.esc(s.exam_no || '') : '') + '"></label>' +
      '<div class="modal-foot"><button class="btn" data-act="cancel">取消</button>' +
      '<button class="btn primary" data-act="save">保存</button></div>';
  }

  function openForm(s) {
    var m = T.modal(formHtml(s));
    m.el.querySelector('[data-act=cancel]').addEventListener('click', function () { m.close(); });
    m.el.querySelector('[data-act=save]').addEventListener('click', function () {
      var get = function (n) { return m.el.querySelector('[name=' + n + ']').value.trim(); };
      var payload = { id: get('id'), name: get('name'), class_name: get('class_name'), exam_no: get('exam_no') };
      if (!/^\d{7}$/.test(payload.id)) { T.toast('学号必须是 7 位数字', 'err'); return; }
      if (!payload.name) { T.toast('姓名不能为空', 'err'); return; }
      var req = s ? T.api('PATCH', '/api/students/' + s.id, payload) : T.api('POST', '/api/students', payload);
      req.then(function () {
        T.toast('已保存', 'ok');
        setTimeout(function () { location.reload(); }, 300);
      }).catch(function (e) { T.toast(e.message, 'err'); });
    });
  }

  document.getElementById('btn-add').addEventListener('click', function () { openForm(null); });

  document.getElementById('btn-import').addEventListener('click', function () {
    document.getElementById('import-file').click();
  });

  document.getElementById('import-file').addEventListener('change', function (e) {
    var f = e.target.files[0];
    if (!f) return;
    var fd = new FormData();
    fd.append('file', f);
    T.toast('正在导入…', 'ok');
    fetch('/api/students/import', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'X-CSRF-Token': T.csrf, 'X-Requested-With': 'fetch' },
      body: fd
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok) throw new Error(res.j.message || '导入失败');
        var j = res.j;
        var msg = '导入完成：新增 ' + j.created + '，更新 ' + j.updated;
        if (j.errors && j.errors.length) {
          msg += '，' + j.errors.length + ' 行有误（第 ' + j.errors[0].row + ' 行：' + j.errors[0].msg + ' 等）';
        }
        T.toast(msg, 'ok');
        setTimeout(function () { location.reload(); }, 900);
      })
      .catch(function (err) { T.toast(err.message, 'err'); });
  });

  var table = document.getElementById('students-table');
  table.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-act]');
    if (!btn) return;
    var tr = btn.closest('tr');
    var sid = tr.getAttribute('data-sid');
    var act = btn.getAttribute('data-act');
    var s = {
      id: sid, name: tr.getAttribute('data-name'),
      class_name: tr.getAttribute('data-class'), exam_no: tr.getAttribute('data-exam')
    };

    if (act === 'edit') { openForm(s); return; }

    if (act === 'reset') {
      T.confirm({ title: '重置密码', text: '将把 ' + sid + ' ' + s.name + ' 的密码重置为 123456，并强制下次登录改密。',
                  note: '该生当前所有设备的登录会立即失效。' })
        .then(function (ok) {
          if (!ok) return;
          T.api('POST', '/api/students/' + sid + '/reset-password')
            .then(function (j) { T.toast(j.message || '已重置', 'ok'); setTimeout(function () { location.reload(); }, 400); })
            .catch(function (err) { T.toast(err.message, 'err'); });
        });
      return;
    }

    if (act === 'toggle') {
      T.api('POST', '/api/students/' + sid + '/toggle-active')
        .then(function (j) {
          T.toast(j.is_active ? '已启用' : '已停用，会话已全部失效', 'ok');
          setTimeout(function () { location.reload(); }, 400);
        })
        .catch(function (err) { T.toast(err.message, 'err'); });
      return;
    }
  });
})();
