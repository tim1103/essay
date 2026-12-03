/* 教师端公告页：AI 拟稿（平台侧功能直接用 AI 服务） */
(function () {
  'use strict';

  var btn = document.getElementById('ai-draft');
  if (!btn) return;

  var promptEl = document.getElementById('ai-draft-prompt');
  var statusEl = document.getElementById('ai-draft-status');
  var contentEl = document.querySelector('form[data-form-api] textarea[name=content]');

  btn.addEventListener('click', function () {
    var prompt = promptEl ? promptEl.value.trim() : '';
    if (!prompt) { T.toast('请先填写想通知的内容', 'err'); return; }
    if (!contentEl) { T.toast('找不到公告输入框', 'err'); return; }

    btn.disabled = true;
    btn.textContent = '生成中…';
    if (statusEl) statusEl.textContent = '正在请求 AI 服务…';

    T.api('POST', '/api/ai/draft', { prompt: prompt })
      .then(function (j) {
        contentEl.value = j.text || '';
        if (statusEl) statusEl.textContent = '初稿已填入上方公告框，可直接修改后发布。';
        T.toast('初稿已生成', 'ok');
      })
      .catch(function (err) {
        if (statusEl) statusEl.textContent = '生成失败：' + err.message;
        T.toast(err.message, 'err');
      })
      .then(function () {
        btn.disabled = false;
        btn.textContent = '生成初稿';
      });
  });
})();
