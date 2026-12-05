/* 插件管理：上传安装 / 预检 / 启停 / 回滚 / 卸载 / 日志 */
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
    setTimeout(function () { box.className = 'toast'; }, 3200);
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function resultBox(html) {
    var box = document.getElementById('install-result');
    box.innerHTML = html;
    box.hidden = false;
  }

  function postPackage(url, file, extra) {
    var fd = new FormData();
    fd.append('file', file);
    if (extra) {
      Object.keys(extra).forEach(function (k) { fd.append(k, extra[k]); });
    }
    return fetch(url, {
      method: 'POST', headers: { 'X-CSRF-Token': CSRF }, body: fd
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) {
          var err = new Error(j.message || ('请求失败（' + r.status + '）'));
          err.payload = j;
          throw err;
        }
        return j;
      });
    });
  }

  /* ---------------- 预检（不安装） ---------------- */
  var inspectBtn = document.getElementById('inspect-btn');
  if (inspectBtn) {
    inspectBtn.addEventListener('click', function () {
      var input = document.getElementById('pkg-file');
      if (!input.files || !input.files.length) { toast('请先选择插件包', 'err'); return; }
      inspectBtn.disabled = true;
      inspectBtn.textContent = '检查中…';
      postPackage('/api/plugins/inspect', input.files[0]).then(function (j) {
        var list = (j.problems || []).map(function (p) {
          return '<li>' + esc(p) + '</li>'; }).join('');
        var warn = (j.warnings || []).map(function (w) {
          return '<li>' + esc(w) + '</li>'; }).join('');
        resultBox('<div class="alert ' + (j.ok ? 'ok' : 'error') + '">'
          + (j.ok ? '检查通过，可以安装。' : '检查发现问题：') + ' '
          + '插件 ' + esc((j.manifest || {}).name || '') + ' v' + esc((j.manifest || {}).version || '')
          + '，共 ' + (j.entries || 0) + ' 个文件。'
          + (list ? '<ul style="margin:6px 0 0 18px">' + list + '</ul>' : '')
          + (warn ? '<div class="hint-text" style="margin-top:6px">提示：</div>'
              + '<ul style="margin:0 0 0 18px">' + warn + '</ul>' : '')
          + '</div>');
      }).catch(function (err) {
        resultBox('<div class="alert error">检查失败：' + esc(err.message) + '</div>');
      }).then(function () {
        inspectBtn.disabled = false;
        inspectBtn.textContent = '先检查（不安装）';
      });
    });
  }

  /* ---------------- 安装（含降级确认） ---------------- */
  var form = document.getElementById('install-form');
  if (form) {
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var input = document.getElementById('pkg-file');
      var btn = document.getElementById('install-btn');
      if (!input.files || !input.files.length) { toast('请先选择插件包', 'err'); return; }
      btn.disabled = true;
      btn.textContent = '正在安装…';

      function attempt(extra) {
        return postPackage('/api/plugins/install', input.files[0], extra);
      }

      attempt(null).catch(function (err) {
        // 降级保护：服务端要求显式确认时，这里弹一次确认再重试
        if (err.message && err.message.indexOf('允许降级') >= 0
            && window.confirm(err.message + '\n\n确实要降级吗？降级后新版功能会消失。')) {
          return attempt({ allow_downgrade: '1' });
        }
        throw err;
      }).then(function (j) {
        var m = j.manifest || {};
        var warn = (j.warnings && j.warnings.length)
          ? '<ul style="margin:6px 0 0 18px">' + j.warnings.map(function (w) {
              return '<li>' + esc(w) + '</li>'; }).join('') + '</ul>' : '';
        var verb = j.downgraded ? ('（由 ' + esc(j.previous_version) + ' 降级）')
          : (j.upgraded ? ('（由 ' + esc(j.previous_version) + ' 升级）')
            : (j.change === 'same' ? '（同版本覆盖）' : ''));
        resultBox('<div class="alert ok">已安装 <b>' + esc(m.name) + '</b> v' + esc(m.version)
          + verb + '，即刻生效，无需重启。' + warn + '</div>');
        toast('安装成功', 'ok');
        setTimeout(function () { location.reload(); }, 1200);
      }).catch(function (err) {
        resultBox('<div class="alert error">安装失败：' + esc(err.message) + '</div>');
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
      // 打开教师端集成视图（与左侧导航「插件面板」是同一个入口）。
      // 没有 teacher_views 时不再退回 /plug/<id>/ —— 那条路径十有八九是 404，
      // 正是 v1.8.0 更新日志里说"已修掉"的那个坑，这里直接说清楚。
      var keys = (tr.getAttribute('data-tkeys') || '').split(',').filter(Boolean);
      if (!keys.length) {
        toast('该插件没有声明教师端页面（可能只提供学生端入口）', 'err');
        return;
      }
      window.open('/teacher/plug/' + pid + '/' + keys[0], '_blank');
      return;
    }
    if (act === 'enable' || act === 'disable') {
      api('POST', '/api/plugins/' + pid + '/' + act)
        .then(function () { toast(act === 'enable' ? '已启用' : '已停用', 'ok'); location.reload(); })
        .catch(function (err) { toast(err.message, 'err'); });
      return;
    }
    if (act === 'rollback') {
      var sel = tr ? tr.querySelector('[data-ver]') : null;
      var ver = sel ? sel.value : '';
      if (!ver) { toast('请选择要切回的版本', 'err'); return; }
      if (!window.confirm('确定把「' + pid + '」切回 v' + ver + '？\n插件数据会保留。')) return;
      api('POST', '/api/plugins/' + pid + '/rollback', { version: ver })
        .then(function () { toast('已切回 v' + ver, 'ok'); location.reload(); })
        .catch(function (err) { toast(err.message, 'err'); });
      return;
    }
    if (act === 'uninstall') {
      // 卸载不可逆：要求把插件 id 原样输入一次，再单独问"要不要连数据一起删"
      var typed = window.prompt(
        '卸载「' + pid + '」会删除插件代码，且无法撤销。\n请输入插件 id 以确认：', '');
      if (typed === null) return;
      if (String(typed).trim() !== pid) { toast('输入的 id 不匹配，已取消', 'err'); return; }
      var purge = window.confirm(
        '是否同时删除插件的全部数据（plugin.db、日志）？\n\n' +
        '确定 = 连数据一起删除（不可恢复）\n取消 = 仅删代码，数据保留（将来重装还能用）');
      api('POST', '/api/plugins/' + pid + '/uninstall',
          { purge_data: purge, confirm: pid })
        .then(function () {
          toast(purge ? '已卸载（含数据）' : '已卸载（数据保留）', 'ok');
          location.reload();
        })
        .catch(function (err) { toast(err.message, 'err'); });
      return;
    }
    if (act === 'log') {
      api('GET', '/api/plugins/' + pid + '/log')
        .then(function (j) {
          var card = document.getElementById('log-card');
          var title = document.getElementById('log-title');
          title.textContent = pid;
          title.setAttribute('data-pid', pid);
          document.getElementById('log-body').textContent =
            (j.lines && j.lines.length) ? j.lines.join('\n') : '（暂无日志）';
          card.hidden = false;
          card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        })
        .catch(function (err) { toast(err.message, 'err'); });
      return;
    }
    if (act === 'log-clear') {
      var lp = document.getElementById('log-title').getAttribute('data-pid');
      if (!lp) return;
      if (!window.confirm('清空「' + lp + '」的日志？')) return;
      api('DELETE', '/api/plugins/' + lp + '/log')
        .then(function () {
          document.getElementById('log-body').textContent = '（已清空）';
          toast('日志已清空', 'ok');
        })
        .catch(function (err) { toast(err.message, 'err'); });
      return;
    }
  });

  /* ---------------- 插件推送记录 ---------------- */
  var pushBody = document.getElementById('push-body');
  if (pushBody) {
    api('GET', '/api/plugins/messages?limit=50')
      .then(function (j) {
        var rows = j.messages || [];
        if (!rows.length) {
          pushBody.innerHTML = '<p class="hint-text">还没有插件推送过消息。插件调用 '
            + '<code>ctx.notify.push()</code> 后，这里会出现推送记录（收件人数 / 已读人数）。</p>';
          return;
        }
        var html = '<div class="table-wrap"><table class="data"><thead><tr>'
          + '<th>插件</th><th>标题</th><th style="width:90px">收件人</th>'
          + '<th style="width:90px">已读</th><th style="width:150px">时间</th>'
          + '</tr></thead><tbody>';
        rows.forEach(function (m) {
          var read = (m.recipients || 0) - (m.unread || 0);
          html += '<tr>'
            + '<td><div class="key-name">' + esc(m.source_name || m.source_id || m.source) + '</div>'
            + '<div class="key-desc">' + esc(m.source_id || '') + '</div></td>'
            + '<td><div class="key-name">' + esc(m.title) + '</div>'
            + (m.body ? '<div class="key-desc">' + esc(m.body) + '</div>' : '') + '</td>'
            + '<td>' + (m.recipients || 0) + ' 人</td>'
            + '<td>' + read + ' / ' + (m.recipients || 0) + '</td>'
            + '<td><span class="key-desc">' + esc(m.created_at || '') + '</span></td>'
            + '</tr>';
        });
        html += '</tbody></table></div>';
        pushBody.innerHTML = html;
      })
      .catch(function (err) {
        pushBody.innerHTML = '<p class="hint-text">加载失败：' + esc(err.message) + '</p>';
      });
  }
})();
