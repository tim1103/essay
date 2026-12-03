/* AI 学情点评插件：教师端生成点评 + 学生端片段样式
   兼容性红线：不写 inline <script>、不写 on* 事件属性、不用外部资源。 */
(function () {
  'use strict';

  function toast(msg, kind) {
    var t = document.getElementById('toast');
    if (!t) return;
    t.textContent = msg;
    t.className = 'toast show' + (kind ? ' ' + kind : '');
    clearTimeout(t._timer);
    t._timer = setTimeout(function () { t.className = 'toast'; }, 2600);
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  var go = document.getElementById('go');
  if (go) {
    go.addEventListener('click', function () {
      var sel = document.getElementById('student');
      var extra = document.getElementById('extra');
      var result = document.getElementById('result');
      if (!sel || !sel.value) { toast('请选择学生', 'err'); return; }

      go.disabled = true;
      go.textContent = '生成中…';
      if (result) { result.hidden = true; }

      fetch('/api/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          student_id: sel.value,
          extra: extra ? extra.value : ''
        })
      })
        .then(function (r) {
          return r.json().then(function (j) {
            if (!r.ok) throw new Error(j.message || '生成失败');
            return j;
          });
        })
        .then(function (j) {
          if (result) {
            result.hidden = false;
            result.textContent = j.text || '';
          }
          toast(j.pushed ? '已生成并推送给学生' : '已生成', 'ok');
          setTimeout(function () { location.reload(); }, 1200);
        })
        .catch(function (e) {
          toast(e.message, 'err');
        })
        .then(function () {
          go.disabled = false;
          go.textContent = '生成点评';
        });
    });
  }
})();
