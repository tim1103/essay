/* 通知推送（示例插件③）· 教师端推送台交互脚本
 *
 * 兼容性要求（平板 / 旧内核浏览器基线）：
 *  - 用 var / function 写法，不用可选链 ?.、不用 ??、不用 async-await 顶层
 *  - 不用 eval / new Function
 *  - fetch 用 Promise 链式写法
 *
 * CSP 要求：主站 CSP 为 script-src 'self'，**不允许 inline <script>**，
 * 所以交互全部放在这个外部文件里；csrf 从根节点 data-csrf 读取。
 */
(function () {
  'use strict';

  var root = document.getElementById('nd-root');
  if (!root) return;

  var CSRF = root.getAttribute('data-csrf') || '';
  var send = document.getElementById('send');
  var result = document.getElementById('result');
  if (!send || !result) return;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function val(id) {
    var el = document.getElementById(id);
    return el ? el.value : '';
  }

  send.addEventListener('click', function () {
    send.disabled = true;
    result.textContent = '推送中…';
    fetch('/api/push', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF },
      body: JSON.stringify({
        title: val('title'),
        body: val('body'),
        scope: val('scope'),
        class_name: val('className'),
        student_id: val('studentId'),
        level: val('level'),
        link: val('link')
      })
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.message || '推送失败');
        return j;
      });
    }).then(function (j) {
      result.innerHTML = '<span class="ok">✓ 已推送给 ' + esc(j.target) +
        '，共 ' + esc(j.recipients) + ' 人</span>';
      setTimeout(function () { location.reload(); }, 900);
    }).catch(function (e) {
      result.textContent = '推送失败：' + e.message;
      send.disabled = false;
    });
  });
})();
