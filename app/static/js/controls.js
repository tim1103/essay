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

/* ---------------- 插件管控 ----------------
   插件声明的管控项在主站统一渲染；取值的读写走插件自己的接口，
   值保存在插件自己的库里（不进主库）。 */
(function () {
  'use strict';

  var CSRF = (function () {
    var el = document.getElementById('t-data');
    try { return JSON.parse(el.textContent).csrf; } catch (e) { return ''; }
  })();

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  var box = document.getElementById('plugin-controls-body');
  if (!box) return;

  function render(list) {
    if (!list.length) {
      box.innerHTML = '<p class="hint-text">当前没有已启用的插件。' +
        '到「插件」页上传插件包后，这里会出现插件自带的功能开关。</p>';
      return;
    }
    var groups = {};
    var order = [];
    list.forEach(function (c) {
      if (!groups[c.pid]) { groups[c.pid] = []; order.push(c.pid); }
      groups[c.pid].push(c);
    });
    var html = '<div class="table-wrap"><table class="data matrix"><thead><tr>' +
      '<th>功能</th><th style="width:140px">状态</th></tr></thead><tbody>';
    order.forEach(function (pid) {
      var items = groups[pid];
      html += '<tr class="group-row"><td colspan="2">' + esc(items[0].plugin) + '</td></tr>';
      items.forEach(function (c) {
        html += '<tr data-pid="' + esc(c.pid) + '" data-key="' + esc(c.key) + '">' +
          '<td><div class="key-name">' + esc(c.label) + '</div>' +
          (c.desc ? '<div class="key-desc">' + esc(c.desc) + '</div>' : '') + '</td><td>';
        if (c.type === 'bool') {
          html += '<label class="switch"><input type="checkbox" data-ctl="bool" ' +
            (c.value ? 'checked' : '') + '><span data-switch-label>' +
            (c.value ? '开启' : '关闭') + '</span></label>';
        } else if (c.type === 'int') {
          html += '<input class="input input-sm" type="number" data-ctl="int" ' +
            'min="' + esc(c.min) + '" max="' + esc(c.max) + '" style="width:90px" value="' +
            esc(c.value) + '">';
        } else if (c.type === 'textarea') {
          html += '<textarea class="input input-sm" data-ctl="text" rows="' + esc(c.rows || 4) + '" ' +
            'maxlength="' + esc(c.max_len || 4000) + '" style="width:100%">' +
            esc(c.value) + '</textarea>';
        } else if (c.type === 'select') {
          html += '<select class="input input-sm" data-ctl="text" style="width:100%">';
          (c.options || []).forEach(function (o) {
            html += '<option value="' + esc(o.value) + '"' +
              (String(o.value) === String(c.value) ? ' selected' : '') + '>' + esc(o.label) + '</option>';
          });
          html += '</select>';
        } else if (c.type === 'secret') {
          // 掩码输入：只在教师重新填写时覆盖，留空=保持原值
          html += '<div class="toolbar" style="margin:0;gap:6px;flex-wrap:nowrap">' +
            '<input class="input input-sm" type="password" data-ctl="text" style="flex:1 1 auto" ' +
            'autocomplete="new-password" placeholder="' +
            (c.is_set ? '已设置，留空表示不修改' : '未设置') + '" value="">' +
            (c.is_set ? '<button class="btn sm" type="button" data-clear="1">清空</button>' : '') +
            '</div>';
        } else {
          html += '<input class="input input-sm" type="text" data-ctl="text" maxlength="' +
            esc(c.max_len || 2000) + '" style="width:100%" value="' + esc(c.value) + '">';
        }
        html += '</td></tr>';
      });
    });
    html += '</tbody></table></div>';
    box.innerHTML = html;
  }

  function save(tr, value, clear) {
    var pid = tr.getAttribute('data-pid');
    var key = tr.getAttribute('data-key');
    var payload = { pid: pid, key: key, value: value };
    if (clear) payload.clear = true;
    T.api('PUT', '/api/plugins/controls', payload)
      .then(function () { T.toast(clear ? '已清空' : '已保存', 'ok'); })
      .catch(function (err) { T.toast(err.message, 'err'); });
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest ? e.target.closest('[data-clear]') : null;
    if (!btn) return;
    var tr = btn.closest('tr');
    if (!tr) return;
    save(tr, '', true);
  });

  document.addEventListener('change', function (e) {
    var el = e.target;
    if (!el || !el.getAttribute) return;
    var ctl = el.getAttribute('data-ctl');
    if (!ctl) return;
    var tr = el.closest('tr');
    if (!tr) return;
    var label = tr.querySelector('[data-switch-label]');
    if (label) label.textContent = el.checked ? '开启' : '关闭';
    // 掩码输入留空 = 不修改（避免把已设置的 token 清成空串）
    if (el.type === 'password' && !el.value) return;
    var value = ctl === 'bool' ? el.checked : (ctl === 'int' ? (parseInt(el.value, 10) || 0) : el.value);
    save(tr, value);
  });

  T.api('GET', '/api/plugins/controls')
    .then(function (j) { render(j.controls || []); })
    .catch(function (err) {
      box.innerHTML = '<p class="hint-text">插件管控加载失败：' + esc(err.message) + '</p>';
    });
})();
