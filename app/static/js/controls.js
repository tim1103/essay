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

  function rowName(tr) {
    var el = tr.querySelector('.key-name');
    return el ? el.textContent.trim() : (tr.getAttribute('data-key') || '');
  }

  /* 行内"已保存"标记：多项连续改时能分辨刚存的是哪一行（toast 会互相顶掉）。 */
  function markSaved(tr) {
    var host = tr.querySelector('.key-name');
    if (!host) return;
    var flag = host.querySelector('[data-saved-flag]');
    if (!flag) {
      flag = document.createElement('span');
      flag.setAttribute('data-saved-flag', '1');
      flag.style.cssText = 'margin-left:8px;font-size:12px;font-weight:400;color:var(--success)';
      host.appendChild(flag);
    }
    flag.textContent = '✓ 已保存';
    clearTimeout(flag._timer);
    flag._timer = setTimeout(function () {
      if (flag.parentNode) flag.parentNode.removeChild(flag);
    }, 2600);
  }

  function save(tr, value, clear, el) {
    var pid = tr.getAttribute('data-pid');
    var key = tr.getAttribute('data-key');
    var name = rowName(tr);
    var payload = { pid: pid, key: key, value: value };
    if (clear) payload.clear = true;
    T.api('PUT', '/api/plugins/controls', payload)
      .then(function (j) {
        // 服务端是权威：clamp 后的值必须回写输入框。以前丢弃返回值，
        // 界面显示 500 而实际存 100，学生端显示「0 / 100 条」，三处数字互相矛盾。
        if (el && j && j.value !== undefined && j.value !== null) {
          if (el.type === 'checkbox') {
            el.checked = !!j.value;
            var lb = tr.querySelector('[data-switch-label]');
            if (lb) lb.textContent = el.checked ? '开启' : '关闭';
          } else if (el.type !== 'password') {
            el.value = j.value;
          }
        }
        markSaved(tr);
        T.toast((clear ? '已清空「' : '已保存「') + name + '」', 'ok');
        if (clear) {
          // 清空后重新拉取渲染：否则 secret 的「清空」按钮与 placeholder
          // 「已设置，留空表示不修改」都还在，老师以为没清掉。
          return T.api('GET', '/api/plugins/controls')
            .then(function (j2) { render(j2.controls || []); });
        }
      })
      .catch(function (err) { T.toast(err.message, 'err'); });
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest ? e.target.closest('[data-clear]') : null;
    if (!btn) return;
    var tr = btn.closest('tr');
    if (!tr) return;
    save(tr, '', true, null);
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
    if (ctl === 'bool') { save(tr, el.checked, false, el); return; }
    if (ctl === 'int') {
      if (el.value === '') {
        // 清空输入框 = 恢复 manifest 默认值（删键）。
        // 以前 parseInt('') || 0 会传 0 上去，被 clamp 成 min：
        // 老师以为"恢复默认 20"，实际存成了 1。
        save(tr, '', true, el);
        return;
      }
      var n = parseInt(el.value, 10);
      if (isNaN(n)) { T.toast('请输入整数', 'err'); return; }
      // 前端先本地 clamp 并立刻回写：type=number 的 min/max 只在表单提交时
      // 生效，拦不住 change 事件，不自己 clamp 就会出现"界面 500、实际 100"。
      var lo = parseInt(el.min, 10), hi = parseInt(el.max, 10);
      if (!isNaN(lo) && n < lo) n = lo;
      if (!isNaN(hi) && n > hi) n = hi;
      el.value = n;
      save(tr, n, false, el);
      return;
    }
    save(tr, el.value, false, el);
  });

  T.api('GET', '/api/plugins/controls')
    .then(function (j) { render(j.controls || []); })
    .catch(function (err) {
      box.innerHTML = '<p class="hint-text">插件管控加载失败：' + esc(err.message) + '</p>';
    });
})();
