/* 学生端片段脚本：fetch 调自己的接口，局部更新 DOM（不整页跳、不用内联 script）。
 *
 * 两个关键点：
 * 1) CSRF 由服务端注入到 data-csrf，写请求必须带 X-CSRF-Token；
 * 2) 接口地址由 url_for('add_note') 生成（/plug/<id>/api/note），
 *    不要手拼字符串 —— 子路径部署（base_path）时手拼会指错。
 */
(function () {
  'use strict';

  var root = document.getElementById('hello-note');
  if (!root) return;

  var csrf = root.getAttribute('data-csrf') || '';
  var url = root.getAttribute('data-url') || '';
  var input = document.getElementById('hello-input');
  var btn = document.getElementById('hello-save');
  var tip = document.getElementById('hello-tip');
  if (!input || !btn) return;

  function say(text, ok) {
    if (!tip) return;
    tip.textContent = text;
    tip.style.color = ok ? 'var(--success)' : 'var(--danger)';
  }

  btn.addEventListener('click', function () {
    var body = (input.value || '').trim();
    if (!body) {
      say('先写点什么', false);
      return;
    }
    btn.disabled = true;
    fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify({ body: body })
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok) {
          say(res.j.error || '保存失败', false);
          return;
        }
        input.value = '';
        say('已保存（共 ' + res.j.total + ' 条）', true);
      })
      .catch(function () { say('网络异常，请重试', false); })
      .then(function () { btn.disabled = false; });
  });
})();
