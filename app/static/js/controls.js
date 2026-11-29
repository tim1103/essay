/* 功能管控：全局设置保存、开关文案随勾选实时切换 */
(function () {
  'use strict';

  /* 开关文案随勾选实时切换（避免“关闭”状态仍显示“开启”） */
  document.addEventListener('change', function (e) {
    var box = e.target;
    if (!box || box.type !== 'checkbox') return;
    var label = box.parentNode ? box.parentNode.querySelector('[data-switch-label]') : null;
    if (label) label.textContent = box.checked ? '开启' : '关闭';
  });

  /* 全局设置 */
  var globalForm = document.getElementById('global-form');
  if (globalForm) {
    globalForm.addEventListener('submit', function (e) {
      e.preventDefault();
      var values = {};
      Array.prototype.forEach.call(globalForm.querySelectorAll('[data-key]'), function (el) {
        var key = el.getAttribute('data-key');
        if (el.type === 'checkbox') values[key] = el.checked;
        else {
          var n = parseInt(el.value, 10);
          values[key] = isNaN(n) ? 0 : n;
        }
      });
      T.api('PUT', '/api/settings', { scope: 'global', scope_id: '', values: values })
        .then(function (j) { T.toast('已保存 ' + (j.changed || 0) + ' 项', 'ok'); })
        .catch(function (err) { T.toast(err.message, 'err'); });
    });
  }
})();
