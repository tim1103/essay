/* 纯文本：撰写 / 编辑 / 权限设置 */
(function () {
  'use strict';

  var cfg = {};
  try { cfg = JSON.parse(document.getElementById('notes-data').textContent) || {}; } catch (e) {}
  window.SCOPE_DATA = { classes: cfg.classes || [], students: cfg.students || [] };

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function openEditor(note) {
    var html = '<h3>' + (note ? '编辑纯文本' : '写纯文本') + '</h3>' +
      '<label class="field"><span>标题</span><input id="note-title" value="' +
      (note ? esc(note.title) : '') + '" placeholder="如：本次作文共性问题"></label>' +
      '<label class="field"><span>正文（纯文本，支持换行）</span><textarea id="note-body" style="min-height:220px">' +
      (note ? esc(note.body || '') : '') + '</textarea></label>' +
      '<div class="panel-title">权限</div><div id="note-scope"></div>' +
      '<div class="panel-title" style="margin-top:12px">文件夹</div>' +
      '<select class="input" id="note-folder" style="width:100%"><option value="">（不放入文件夹）</option>' +
      (cfg.folders || []).map(function (f) {
        return '<option value="' + f.id + '"' + (note && String(f.id) === String(note.folder) ? ' selected' : '') + '>' + esc(f.name) + '</option>';
      }).join('') + '</select>' +
      '<div class="modal-foot"><button class="btn" data-act="cancel">取消</button>' +
      '<button class="btn primary" data-act="save">' + (note ? '保存' : '发布') + '</button></div>';

    var m = T.modal(html, { wide: true });
    var host = m.el.querySelector('#note-scope');
    var ids = ((note && note.targets) || '').split('|').filter(function (x) { return x; });
    if (!ids.length && note && note.bound) ids = [note.bound];
    T.scopePicker(host, { type: note ? note.scope : 'none', ids: ids });

    m.el.querySelector('[data-act=cancel]').addEventListener('click', function () { m.close(); });
    m.el.querySelector('[data-act=save]').addEventListener('click', function () {
      var title = m.el.querySelector('#note-title').value.trim();
      var body = m.el.querySelector('#note-body').value;
      var scope = T.getScope(host);
      var folder = m.el.querySelector('#note-folder').value;
      if (!title) { T.toast('请填写标题', 'err'); return; }
      if (!body.trim()) { T.toast('请填写正文', 'err'); return; }
      if (scope.type !== 'none' && scope.type !== 'grade' && !scope.ids.length) {
        T.toast('请选择权限目标，或改为“不设置（仅教师）”', 'err');
        return;
      }
      var req = note
        ? T.api('PATCH', '/api/notes/' + note.id, { title: title, body: body, scope: scope, folder_id: folder ? parseInt(folder, 10) : null })
        : T.api('POST', '/api/notes', { title: title, body: body, scope: scope, folder_id: folder ? parseInt(folder, 10) : null });
      req.then(function () {
        T.toast(note ? '已保存' : '已发布', 'ok');
        setTimeout(function () { location.reload(); }, 400);
      }).catch(function (e) { T.toast(e.message, 'err'); });
    });
  }

  document.getElementById('btn-new-note').addEventListener('click', function () { openEditor(null); });

  var table = document.getElementById('note-table');
  table.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-edit]');
    if (!btn) return;
    var tr = btn.closest('tr');
    openEditor({
      id: tr.getAttribute('data-id'),
      title: tr.getAttribute('data-title'),
      body: tr.getAttribute('data-body'),
      scope: tr.getAttribute('data-scope'),
      targets: tr.getAttribute('data-targets') || '',
      bound: tr.getAttribute('data-bound') || '',
      folder: tr.getAttribute('data-folder')
    });
  });
})();
