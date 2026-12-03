/* 教师端「AI 服务」页：保存配置、测试连接、清空配置 */
(function () {
  'use strict';

  var form = document.getElementById('ai-form');
  if (!form) return;

  var stateEl = document.getElementById('ai-state');
  var testBtn = document.getElementById('ai-test');
  var clearBtn = document.getElementById('ai-clear');

  function badge(text, cls) {
    return '<span class="badge ' + cls + '">' + text + '</span>';
  }

  /* ---------------- 保存 ---------------- */
  form.addEventListener('submit', function (e) {
    e.preventDefault();
    var btn = form.querySelector('[type=submit]');
    if (btn) btn.disabled = true;

    var payload = {
      api_base: form.querySelector('[name=api_base]').value.trim(),
      api_key: form.querySelector('[name=api_key]').value.trim(),
      model: form.querySelector('[name=model]').value.trim(),
      timeout: parseInt(form.querySelector('[name=timeout]').value, 10) || 60,
      enabled: form.querySelector('[name=enabled]').checked
    };

    T.api('PUT', '/api/ai/config', payload)
      .then(function (j) {
        T.toast('已保存 AI 配置', 'ok');
        var cfg = j.config || {};
        if (stateEl) {
          if (cfg.enabled && cfg.has_key) stateEl.innerHTML = '状态：' + badge('已启用', 'green');
          else if (cfg.has_key) stateEl.innerHTML = '状态：' + badge('已配置未启用', 'amber');
          else stateEl.innerHTML = '状态：' + badge('未配置', 'gray');
        }
        // KEY 不回显：清空输入框，避免明文留在页面里
        var keyInput = form.querySelector('[name=api_key]');
        if (keyInput) keyInput.value = '';
        var ph = keyInput ? keyInput.placeholder : '';
        if (keyInput && cfg.has_key) keyInput.placeholder = '已配置（留空表示不修改）';
        if (ph && !cfg.has_key) keyInput.placeholder = '请输入 API KEY';
      })
      .catch(function (err) { T.toast(err.message, 'err'); })
      .then(function () { if (btn) btn.disabled = false; });
  });

  /* ---------------- 测试连接 ---------------- */
  if (testBtn) {
    testBtn.addEventListener('click', function () {
      testBtn.disabled = true;
      testBtn.textContent = '测试中…';
      T.api('POST', '/api/ai/test', {})
        .then(function (j) {
          if (j.ok) T.toast('连接正常（' + (j.elapsed || 0) + ' 秒）：' + String(j.text || '').slice(0, 60), 'ok');
          else T.toast(j.error || '连接失败', 'err');
        })
        .catch(function (err) { T.toast(err.message, 'err'); })
        .then(function () {
          testBtn.disabled = false;
          testBtn.textContent = '测试连接';
        });
    });
  }

  /* ---------------- 清空配置 ---------------- */
  if (clearBtn) {
    clearBtn.addEventListener('click', function () {
      if (!window.confirm('确定清空 AI 配置？已保存的 API KEY 会被抹掉，无法恢复。')) return;
      T.api('DELETE', '/api/ai/config', {})
        .then(function () {
          T.toast('已清空 AI 配置', 'ok');
          setTimeout(function () { location.reload(); }, 500);
        })
        .catch(function (err) { T.toast(err.message, 'err'); });
    });
  }
})();
