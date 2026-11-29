/* 教师端通用：API 封装、toast、确认弹窗、通用 data-api 动作、权限选择器 */
(function () {
  'use strict';

  var cfg = {};
  var el = document.getElementById('t-data');
  if (el) { try { cfg = JSON.parse(el.textContent) || {}; } catch (e) {} }
  var CSRF = cfg.csrf || '';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function toast(msg, kind) {
    var t = document.getElementById('toast');
    if (!t) return;
    t.textContent = msg;
    t.className = 'toast show' + (kind ? ' ' + kind : '');
    clearTimeout(t._timer);
    t._timer = setTimeout(function () { t.className = 'toast'; }, 2600);
  }

  function api(method, url, body) {
    var opt = {
      method: method,
      credentials: 'same-origin',
      headers: { 'X-CSRF-Token': CSRF, 'X-Requested-With': 'fetch' }
    };
    if (body !== undefined && body !== null) {
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body);
    }
    return fetch(url, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) {
          var err = new Error(j.message || ('请求失败（' + r.status + '）'));
          err.payload = j;
          err.status = r.status;
          throw err;
        }
        return j;
      });
    });
  }

  /* ---------------- 确认弹窗 ---------------- */
  function modal(html, opts) {
    opts = opts || {};
    var mask = document.createElement('div');
    mask.className = 'modal-mask';
    var box = document.createElement('div');
    box.className = 'modal' + (opts.wide ? ' wide' : '');
    box.innerHTML = html;
    mask.appendChild(box);
    document.body.appendChild(mask);

    function close(result) {
      if (mask.parentNode) mask.parentNode.removeChild(mask);
      document.removeEventListener('keydown', onKey);
      if (opts.onClose) opts.onClose(result);
    }
    function onKey(e) { if (e.key === 'Escape') close(null); }
    document.addEventListener('keydown', onKey);
    mask.addEventListener('click', function (e) { if (e.target === mask) close(null); });
    return { el: box, close: close };
  }

  function confirmDialog(o) {
    return new Promise(function (resolve) {
      var html =
        '<h3></h3><p class="msg"></p>' +
        (o.note ? '<p class="danger-note"></p>' : '') +
        '<div class="modal-foot">' +
        '<button class="btn" data-act="cancel">取消</button>' +
        '<button class="btn ' + (o.danger === false ? 'primary' : 'danger') + '" data-act="ok"></button>' +
        '</div>';
      var m = modal(html);
      m.el.querySelector('h3').textContent = o.title || '确认操作';
      m.el.querySelector('.msg').textContent = o.text || '';
      if (o.note) m.el.querySelector('.danger-note').textContent = o.note;
      m.el.querySelector('[data-act="ok"]').textContent = o.ok || '确认';
      m.el.querySelector('[data-act="cancel"]').addEventListener('click', function () { m.close(); resolve(false); });
      m.el.querySelector('[data-act="ok"]').addEventListener('click', function () { m.close(); resolve(true); });
    });
  }

  /* ---------------- 通用动作（data-api） ---------------- */
  document.addEventListener('click', function (e) {
    var btn = e.target.closest ? e.target.closest('[data-api]') : null;
    if (!btn || btn.disabled) return;
    e.preventDefault();

    var method = btn.getAttribute('data-api') || 'POST';
    var url = btn.getAttribute('data-url');
    var confirmRaw = btn.getAttribute('data-confirm');
    var bodyRaw = btn.getAttribute('data-body');
    var successMsg = btn.getAttribute('data-toast');
    var reload = btn.getAttribute('data-reload') !== '0';

    var run = function () {
      var payload;
      if (bodyRaw) { try { payload = JSON.parse(bodyRaw); } catch (err) { payload = undefined; } }
      btn.disabled = true;
      api(method, url, payload).then(function (j) {
        toast(j.message || successMsg || '操作成功', 'ok');
        if (reload) setTimeout(function () { location.reload(); }, 320);
        else if (btn.getAttribute('data-after') === 'event') {
          document.dispatchEvent(new CustomEvent('api-done', { detail: j }));
        }
      }).catch(function (err) {
        toast(err.message || '操作失败', 'err');
      }).then(function () { btn.disabled = false; });
    };

    if (confirmRaw) {
      var parts = confirmRaw.split('::');
      confirmDialog({ title: parts[0], text: parts[1] || '', note: parts[2] || '', ok: parts[3] || '确认' })
        .then(function (ok) { if (ok) run(); });
    } else {
      run();
    }
  });

  /* ---------------- 权限选择器 ---------------- */
  var SCOPES = [
    ['none', '不设置（仅教师）'],
    ['grade', '全年级'],
    ['class', '全班'],
    ['multi_class', '部分班级'],
    ['multi_student', '部分同学'],
    ['single', '一位同学']
  ];

  function option(value, label) {
    var o = document.createElement('option');
    o.value = value;
    o.textContent = label;
    return o;
  }

  function scopePicker(host, initial) {
    if (!host) return;
    var data = window.SCOPE_DATA || { classes: [], students: [] };
    host.innerHTML = '';
    host.classList.add('scope-picker');

    var typeSel = document.createElement('select');
    typeSel.className = 'input sp-type';
    SCOPES.forEach(function (s) { typeSel.appendChild(option(s[0], s[1])); });
    typeSel.value = (initial && initial.type) || 'none';

    var target = document.createElement('div');
    target.className = 'sp-target';
    target.style.marginTop = '8px';

    function rebuild() {
      target.innerHTML = '';
      var t = typeSel.value;
      if (t === 'none' || t === 'grade') return;
      if (t === 'class') {
        var sc = document.createElement('select');
        sc.className = 'input sp-ids';
        sc.appendChild(option('', '请选择班级'));
        data.classes.forEach(function (c) { sc.appendChild(option(c, c)); });
        target.appendChild(sc);
        return;
      }
      if (t === 'multi_class') {
        var sm = document.createElement('select');
        sm.className = 'input sp-ids';
        sm.multiple = true;
        sm.size = Math.min(6, Math.max(3, data.classes.length));
        data.classes.forEach(function (c) { sm.appendChild(option(c, c)); });
        target.appendChild(sm);
        return;
      }
      var ss = document.createElement('select');
      ss.className = 'input sp-ids';
      if (t === 'single') ss.appendChild(option('', '请选择学生'));
      else { ss.multiple = true; ss.size = 8; }
      (data.students || []).forEach(function (s) {
        ss.appendChild(option(s.id, s.id + ' ' + s.name + (s.class_name ? '（' + s.class_name + '）' : '')));
      });
      target.appendChild(ss);
    }

    typeSel.addEventListener('change', rebuild);
    host.appendChild(typeSel);
    host.appendChild(target);
    rebuild();

    function setValue(v) {
      typeSel.value = (v && v.type) || 'none';
      rebuild();
      if (v && v.ids && v.ids.length) {
        var list = host.querySelectorAll('.sp-ids');
        Array.prototype.forEach.call(list, function (sel) {
          if (sel.multiple) {
            Array.prototype.forEach.call(sel.options, function (o) {
              o.selected = v.ids.indexOf(o.value) >= 0;
            });
          } else {
            sel.value = v.ids[0];
          }
        });
      }
    }
    host._setValue = setValue;
    if (initial) setValue(initial);
  }

  function getScope(host) {
    if (!host) return { type: 'none', ids: [] };
    var type = host.querySelector('.sp-type').value;
    var sel = host.querySelector('.sp-ids');
    var ids = [];
    if (sel) {
      if (sel.multiple) {
        Array.prototype.forEach.call(sel.options, function (o) { if (o.selected && o.value) ids.push(o.value); });
      } else if (sel.value) {
        ids.push(sel.value);
      }
    }
    return { type: type, ids: ids };
  }

  function scopeLabel(type) {
    for (var i = 0; i < SCOPES.length; i++) if (SCOPES[i][0] === type) return SCOPES[i][1];
    return type;
  }

  window.T = {
    csrf: CSRF, api: api, toast: toast, confirm: confirmDialog, modal: modal, esc: esc,
    scopePicker: scopePicker, getScope: getScope, scopeLabel: scopeLabel, SCOPES: SCOPES
  };

  /* 表单内联提交（data-form-api） */
  document.addEventListener('submit', function (e) {
    var form = e.target;
    if (!form.hasAttribute || !form.hasAttribute('data-form-api')) return;
    e.preventDefault();
    var btn = form.querySelector('[type=submit]');
    if (btn) btn.disabled = true;
    var payload = {};
    Array.prototype.forEach.call(form.elements, function (f) {
      if (!f.name) return;
      payload[f.name] = f.type === 'checkbox' ? f.checked : f.value;
    });
    api(form.getAttribute('data-method') || 'POST', form.getAttribute('data-form-api'), payload)
      .then(function (j) {
        toast(j.message || '已保存', 'ok');
        if (form.getAttribute('data-reload') !== '0') setTimeout(function () { location.reload(); }, 320);
      })
      .catch(function (err) { toast(err.message || '保存失败', 'err'); })
      .then(function () { if (btn) btn.disabled = false; });
  });
})();
