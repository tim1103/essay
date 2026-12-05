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
        if (!r.ok) {
          // 把结构化 code 挂在 Error 上：调用方按码分支，不靠匹配错误文案里的字眼
          // （以前用 err.message.indexOf('允许降级')，后端改一个字降级保护就静默失效）。
          var err = new Error(j.message || ('请求失败（' + r.status + '）'));
          err.code = j.code || j.error || '';
          err.status = r.status;
          throw err;
        }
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
          err.code = j.code || j.error || '';
          err.payload = j;
          err.status = r.status;
          throw err;
        }
        return j;
      });
    });
  }

  /* ---------------- 页面内模态框 ----------------
     替代 window.prompt / window.confirm：手册通篇强调平板场景，原生弹窗在触屏上
     体验很差（无法选中文本、键盘遮挡、样式不可控），而且 prompt 在部分平板浏览器
     上直接被禁用。返回 Promise，语义与原生一致（取消 = null / false）。 */
  function modal(opts) {
    return new Promise(function (resolve) {
      var mask = document.createElement('div');
      mask.className = 'modal-mask';
      mask.style.cssText = 'position:fixed;inset:0;background:rgba(20,23,28,.45);'
        + 'display:flex;align-items:center;justify-content:center;z-index:400;padding:16px';
      var card = document.createElement('div');
      card.className = 'card';
      card.style.cssText = 'max-width:480px;width:100%;margin:0;background:var(--surface);'
        + 'border-radius:var(--radius);box-shadow:var(--shadow-lg);padding:20px';
      var body = '<div class="card-title"><h2>' + esc(opts.title) + '</h2></div>'
        + '<div class="hint-text" style="white-space:pre-line;line-height:1.7">'
        + esc(opts.message) + '</div>';
      if (opts.input) {
        body += '<input class="input" type="text" data-modal-input '
          + 'placeholder="' + esc(opts.placeholder || '') + '" '
          + 'style="width:100%;margin-top:12px" autocomplete="off">';
      }
      if (opts.checkbox) {
        body += '<label style="display:flex;gap:8px;align-items:flex-start;margin-top:12px;'
          + 'font-size:13px;line-height:1.6"><input type="checkbox" data-modal-check>'
          + '<span>' + esc(opts.checkbox) + '</span></label>';
      }
      body += '<div class="toolbar" style="margin-top:16px;justify-content:flex-end;gap:8px">'
        + '<button class="btn" type="button" data-modal-cancel>取消</button>'
        + '<button class="btn primary" type="button" data-modal-ok>'
        + esc(opts.okText || '确定') + '</button></div>';
      card.innerHTML = body;
      mask.appendChild(card);
      document.body.appendChild(mask);

      var input = card.querySelector('[data-modal-input]');
      var check = card.querySelector('[data-modal-check]');
      function close(val) {
        document.removeEventListener('keydown', onKey);
        if (mask.parentNode) mask.parentNode.removeChild(mask);
        resolve(val);
      }
      function onKey(ev) {
        if (ev.key === 'Escape') { close(opts.input ? null : false); }
        else if (ev.key === 'Enter' && input) { close(input.value); }
      }
      document.addEventListener('keydown', onKey);
      card.querySelector('[data-modal-cancel]').addEventListener('click', function () {
        close(opts.input ? null : false);
      });
      card.querySelector('[data-modal-ok]').addEventListener('click', function () {
        if (opts.input) { close(input.value); return; }
        if (opts.checkbox) { resolve(check.checked ? 'checked' : 'unchecked'); return; }
        close(true);
      });
      mask.addEventListener('click', function (ev) {
        if (ev.target === mask) close(opts.input ? null : false);
      });
      if (input) { input.focus(); } else {
        var ok = card.querySelector('[data-modal-ok]');
        if (ok) ok.focus();
      }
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
        // 降级保护：按结构化 code 判断（后端返回 code="downgrade_blocked"）。
        // 以前靠 err.message.indexOf('允许降级') 匹配文案，后端改一个字就静默失效。
        if (err.code !== 'downgrade_blocked') throw err;
        return modal({
          title: '确认降级',
          message: err.message + '\n\n确实要降级吗？降级后新版功能会消失。',
          okText: '确认降级'
        }).then(function (ok) {
          if (!ok) throw new Error('已取消降级');
          return attempt({ allow_downgrade: '1' });
        });
      }).then(function (j) {
        var m = j.manifest || {};
        var warn = (j.warnings && j.warnings.length)
          ? '<ul style="margin:6px 0 0 18px">' + j.warnings.map(function (w) {
              return '<li>' + esc(w) + '</li>'; }).join('') + '</ul>' : '';
        var verb = j.downgraded ? ('（由 ' + esc(j.previous_version) + ' 降级）')
          : (j.upgraded ? ('（由 ' + esc(j.previous_version) + ' 升级）')
            : (j.change === 'same' ? '（同版本覆盖）' : ''));
        var keep = j.enabled === false ? '（插件当前处于停用状态，代码已更新但未启用）' : '';
        resultBox('<div class="alert ok">已安装 <b>' + esc(m.name) + '</b> v' + esc(m.version)
          + verb + keep + '，即刻生效，无需重启。' + warn + '</div>');
        toast('安装成功', 'ok');
        // warnings（被跳过的非法 ZIP 条目）不能被 reload 冲掉：老师来不及看。
        // 存进 sessionStorage，reload 后由 restoreWarnings() 重新渲染。
        try {
          if (j.warnings && j.warnings.length) {
            sessionStorage.setItem('essay_plugin_install_warnings',
              JSON.stringify({ name: m.name, version: m.version, warnings: j.warnings }));
          } else {
            sessionStorage.removeItem('essay_plugin_install_warnings');
          }
        } catch (e) { /* 隐私模式下 sessionStorage 可能不可用，忽略 */ }
        setTimeout(function () { location.reload(); }, 1200);
      }).catch(function (err) {
        if (err.message === '已取消降级') { toast('已取消降级', 'err'); return; }
        resultBox('<div class="alert error">安装失败：' + esc(err.message) + '</div>');
        toast(err.message, 'err');
      }).then(function () {
        btn.disabled = false;
        btn.textContent = '上传并安装';
      });
    });
  }

  /* reload 后把上一次的安装 warnings 重新显示出来（只显示一次）。 */
  function restoreWarnings() {
    var raw;
    try { raw = sessionStorage.getItem('essay_plugin_install_warnings'); }
    catch (e) { return; }
    if (!raw) return;
    try { sessionStorage.removeItem('essay_plugin_install_warnings'); } catch (e) { /* ignore */ }
    var data;
    try { data = JSON.parse(raw); } catch (e) { return; }
    if (!data || !data.warnings || !data.warnings.length) return;
    var html = '<div class="alert warn"><b>' + esc(data.name) + ' v' + esc(data.version)
      + ' 安装完成，但有以下条目被跳过：</b><ul style="margin:6px 0 0 18px">'
      + data.warnings.map(function (w) { return '<li>' + esc(w) + '</li>'; }).join('')
      + '</ul></div>';
    resultBox(html);
  }
  restoreWarnings();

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
      // 选中项等于当前版本时是空操作，直接拦掉并说明（以前会弹「切回 v2.0？」
      // 而当前就是 2.0，老师以为做了切换）。
      var curVer = sel ? (sel.getAttribute('data-current') || '') : '';
      if (curVer && ver === curVer) {
        toast('v' + ver + ' 已经是当前版本，请在下拉里选一个更早的版本', 'err');
        return;
      }
      modal({
        title: '切回旧版本',
        message: '确定把「' + pid + '」从 v' + curVer + ' 切回 v' + ver + '？\n插件数据会保留。',
        okText: '确认切回'
      }).then(function (ok) {
        if (!ok) return;
        return api('POST', '/api/plugins/' + pid + '/rollback', { version: ver })
          .then(function () { toast('已切回 v' + ver, 'ok'); location.reload(); })
          .catch(function (err) { toast(err.message, 'err'); });
      });
      return;
    }
    if (act === 'uninstall') {
      // 卸载不可逆：要求把插件 id 原样输入一次，再单独问"要不要连数据一起删"
      modal({
        title: '卸载插件',
        message: '卸载「' + pid + '」会删除插件代码，且无法撤销。\n请输入插件 id 以确认：',
        input: true,
        placeholder: pid,
        okText: '下一步'
      }).then(function (typed) {
        if (typed === null) return;
        if (String(typed).trim() !== pid) { toast('输入的 id 不匹配，已取消', 'err'); return; }
        return modal({
          title: '是否同时删除数据',
          message: '插件的业务数据（plugin.db、日志）要一起删除吗？\n\n'
            + '勾选 = 连数据一起删除（不可恢复）\n不勾选 = 仅删代码，数据保留（将来重装还能用）',
          checkbox: '同时删除插件的全部数据（不可恢复）',
          okText: '确认卸载'
        }).then(function (choice) {
          if (choice === false) return;
          var purge = choice === 'checked';
          return api('POST', '/api/plugins/' + pid + '/uninstall',
              { purge_data: purge, confirm: pid })
            .then(function () {
              toast(purge ? '已卸载（含数据）' : '已卸载（数据保留）', 'ok');
              location.reload();
            })
            .catch(function (err) { toast(err.message, 'err'); });
        });
      });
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
      modal({
        title: '清空日志',
        message: '清空「' + lp + '」的全部日志（含已轮转的 .1/.2/.3）？',
        okText: '清空'
      }).then(function (ok) {
        if (!ok) return;
        return api('DELETE', '/api/plugins/' + lp + '/log')
          .then(function () {
            document.getElementById('log-body').textContent = '（已清空）';
            toast('日志已清空', 'ok');
          })
          .catch(function (err) { toast(err.message, 'err'); });
      });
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
