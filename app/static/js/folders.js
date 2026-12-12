/* 文件夹：创建 / 重命名 / 删除（级联进回收站） */
(function () {
  'use strict';

  var btnCreate = document.getElementById('btn-create-folder');
  if (btnCreate) {
    btnCreate.addEventListener('click', function () {
      var name = document.getElementById('folder-name').value.trim();
      var parent = document.getElementById('folder-parent').value;
      if (!name) { T.toast('请填写文件夹名称', 'err'); return; }
      T.api('POST', '/api/folders', { name: name, parent_id: parent ? parseInt(parent, 10) : null })
        .then(function () { T.toast('已创建', 'ok'); setTimeout(function () { location.reload(); }, 300); })
        .catch(function (e) { T.toast(e.message, 'err'); });
    });
  }

  var tree = document.getElementById('folder-tree');
  if (!tree) return;
  tree.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-act]');
    if (!btn) return;
    var li = btn.closest('[data-fid]');
    var fid = li.getAttribute('data-fid');
    var name = li.getAttribute('data-name');
    var act = btn.getAttribute('data-act');

    if (act === 'rename') {
      var m = T.modal('<h3>重命名文件夹</h3><label class="field"><span>名称</span>' +
        '<input id="fn" value="' + T.esc(name) + '"></label>' +
        '<div class="modal-foot"><button class="btn" data-act="cancel">取消</button>' +
        '<button class="btn primary" data-act="save">保存</button></div>');
      m.el.querySelector('[data-act=cancel]').addEventListener('click', function () { m.close(); });
      m.el.querySelector('[data-act=save]').addEventListener('click', function () {
        var v = m.el.querySelector('#fn').value.trim();
        if (!v) { T.toast('名称不能为空', 'err'); return; }
        T.api('PATCH', '/api/folders/' + fid, { name: v })
          .then(function () { m.close(); T.toast('已重命名', 'ok'); setTimeout(function () { location.reload(); }, 300); })
          .catch(function (err) { T.toast(err.message, 'err'); });
      });
      return;
    }

    if (act === 'del') {
      T.confirm({
        title: '删除文件夹',
        text: '将删除「' + name + '」及其全部子文件夹，其中所有文件一并进入回收站。',
        note: '回收站不可还原；删除后统计记录仍保留。',
        ok: '删除'
      }).then(function (ok) {
        if (!ok) return;
        T.api('DELETE', '/api/folders/' + fid)
          .then(function (j) {
            T.toast('已删除，' + (j.files || 0) + ' 个文件进入回收站', 'ok');
            setTimeout(function () { location.reload(); }, 600);
          })
          .catch(function (err) { T.toast(err.message, 'err'); });
      });
    }
  });
})();
