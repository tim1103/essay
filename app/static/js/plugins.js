/* 插件管理：上传安装、启停、卸载、日志 */
(function () {
  'use strict';

  var CSRF = (function () {
    var el = document.getElementById('t-data');
    try { return JSON.parse(el.textContent).csrf; } catch (e) { return ''; }
  })();

  function api(method, url, body) {
    var opt = { method: method, headers: { 'X-CSRF-Token': CSRF } };
    if (body !== undefined) {
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body);
    }
    return fetch(url, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.message || ('请求失败（' + r.status + '）'));
        return j;
      });
    });
  }

  function toast(msg, kind) {
    var box = document.getElementById('toast');
    if (!box) return;
    box.textContent = msg;
    box.className = 'toast show' + (kind ? ' ' + kind : '');
    setTimeout(function () { box.className = 'toast'; }, 2600);
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  /* ---------------- 安装 ---------------- */
  var form = document.getElementById('install-form');
  if (form) {
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var input = document.getElementById('pkg-file');
      var btn = document.getElementById('install-btn');
      var box = document.getElementById('install-result');
      if (!input.files || !input.files.length) { toast('请先选择插件包', 'err'); return; }
      var fd = new FormData();
      fd.append('file', input.files[0]);
      btn.disabled = true;
      btn.textContent = '正在安装…';
      fetch('/api/plugins/install', {
        method: 'POST', headers: { 'X-CSRF-Token': CSRF }, body: fd
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) throw new Error(j.message || '安装失败');
          return j;
        });
      }).then(function (j) {
        var m = j.manifest || {};
        var warn = (j.warnings && j.warnings.length)
          ? '<ul style="margin:6px 0 0 18px">' + j.warnings.map(function (w) {
              return '<li>' + esc(w) + '</li>'; }).join('') + '</ul>' : '';
        box.innerHTML = '<div class="alert ok">已安装 <b>' + esc(m.name) + '</b> v' + esc(m.version)
          + (j.upgraded ? '（由 ' + esc(j.previous_version) + ' 升级）' : '')
          + '，即刻生效，无需重启。' + warn + '</div>';
        box.hidden = false;
        toast('安装成功', 'ok');
        setTimeout(function () { location.reload(); }, 1200);
      }).catch(function (err) {
        box.innerHTML = '<div class="alert error">安装失败：' + esc(err.message) + '</div>';
        box.hidden = false;
        toast(err.message, 'err');
      }).then(function () {
        btn.disabled = false;
        btn.textContent = '上传并安装';
      });
    });
  }

  /* ---------------- 列表操作 ---------------- */
  document.addEventListener('click', function (e) {
    var btn = e.target.closest ? e.target.closest('[data-act]') : null;
    if (!btn) return;
    var tr = btn.closest('tr');
    var pid = tr ? tr.getAttribute('data-pid') : '';
    var act = btn.getAttribute('data-act');

    if (act === 'open') {
      window.open('/plug/' + pid + '/', '_blank');
      return;
    }
    if (act === 'enable' || act === 'disable') {
      api('POST', '/api/plugins/' + pid + '/' + act)
        .then(function () { toast(act === 'enable' ? '已启用' : '已停用', 'ok'); location.reload(); })
        .catch(function (err) { toast(err.message, 'err'); });
      return;
    }
    if (act === 'uninstall') {
      if (!window.confirm('确定卸载插件「' + pid + '」？\n插件代码会被删除，插件自己的数据默认保留。')) return;
      api('POST', '/api/plugins/' + pid + '/uninstall', { purge_data: false })
        .then(function () { toast('已卸载', 'ok'); location.reload(); })
        .catch(function (err) { toast(err.message, 'err'); });
      return;
    }
    if (act === 'log') {
      api('GET', '/api/plugins/' + pid + '/log')
        .then(function (j) {
          var card = document.getElementById('log-card');
          document.getElementById('log-title').textContent = pid;
          document.getElementById('log-body').textContent =
            (j.lines && j.lines.length) ? j.lines.join('\n') : '（暂无日志）';
          card.hidden = false;
          card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        })
        .catch(function (err) { toast(err.message, 'err'); });
    }
  });
})();
