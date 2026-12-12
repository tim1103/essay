/* 学生端通用：toast、离线横幅、收藏、公告展开、置灰提示 */
(function () {
  'use strict';

  var csrf = '';
  var dataEl = document.getElementById('page-data');
  if (dataEl) {
    try { csrf = JSON.parse(dataEl.textContent).csrf || ''; } catch (e) {}
  }
  if (!csrf) {
    var meta = document.querySelector('meta[name="csrf"]');
    if (meta) csrf = meta.getAttribute('content');
  }

  var toastEl = document.getElementById('toast');
  var toastTimer = null;
  window.appToast = function (msg, kind) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.className = 'toast show' + (kind ? ' ' + kind : '');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      toastEl.className = 'toast';
    }, 2500);
  };

  /* ---------------- 离线横幅 ---------------- */
  var banner = document.getElementById('offline-banner');
  var retry = document.getElementById('offline-retry');
  function setOnline(online) {
    if (!banner) return;
    banner.hidden = online;
  }
  window.addEventListener('online', function () { setOnline(true); });
  window.addEventListener('offline', function () { setOnline(false); });
  if (retry) {
    retry.addEventListener('click', function () {
      fetch(location.href, { method: 'HEAD', cache: 'no-store' })
        .then(function () { location.reload(); })
        .catch(function () { window.appToast('仍然无法连接，请检查网络'); });
    });
  }

  /* ---------------- 公告展开 ---------------- */
  var annToggle = document.getElementById('ann-toggle');
  var annPanel = document.getElementById('ann-panel');
  if (annToggle && annPanel) {
    annToggle.addEventListener('click', function () {
      var open = annPanel.hidden;
      annPanel.hidden = !open;
      annToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      var more = annToggle.querySelector('.notice-more');
      if (more) more.textContent = open ? '收起' : '展开';
      annToggle.classList.toggle('open', open);
    });
  }

  /* ---------------- 置灰项 ---------------- */
  Array.prototype.forEach.call(document.querySelectorAll('.row-main.blocked'), function (a) {
    a.addEventListener('click', function (e) {
      e.preventDefault();
      window.appToast(a.getAttribute('data-blocked') || '教师未开放');
    });
  });

  /* ---------------- 收藏 ---------------- */
  Array.prototype.forEach.call(document.querySelectorAll('.star'), function (btn) {
    btn.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      var id = btn.getAttribute('data-fav');
      var on = btn.getAttribute('data-on') === '1';
      var method = on ? 'DELETE' : 'POST';
      btn.disabled = true;
      fetch('/api/favorites/' + id, {
        method: method,
        credentials: 'same-origin',
        headers: { 'X-CSRF-Token': csrf, 'X-Requested-With': 'fetch' }
      }).then(function (r) {
        if (!r.ok) throw new Error('failed');
        return r.json();
      }).then(function (j) {
        btn.setAttribute('data-on', j.favorited ? '1' : '0');
        btn.textContent = j.favorited ? '★' : '☆';
        btn.classList.toggle('on', !!j.favorited);
        window.appToast(j.favorited ? '已收藏' : '已取消收藏');
      }).catch(function () {
        window.appToast('操作失败，请重试');
      }).then(function () { btn.disabled = false; });
    });
  });

  /* ---------------- 消息中心 ---------------- */
  function markMsgRead(id) {
    return fetch('/api/my/messages/' + id + '/read', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-CSRF-Token': csrf, 'X-Requested-With': 'fetch' }
    }).then(function (r) {
      if (!r.ok) throw new Error('failed');
      return r.json();
    });
  }

  // 点「查看」：先记已读，再跳转（keepback 保证页面立刻跳走时请求也不丢）
  Array.prototype.forEach.call(document.querySelectorAll('[data-msg-link]'), function (a) {
    a.addEventListener('click', function (e) {
      var id = a.getAttribute('data-msg-link');
      var item = a.closest('.msg-item');
      var href = a.getAttribute('href');
      e.preventDefault();
      fetch('/api/my/messages/' + id + '/read', {
        method: 'POST',
        credentials: 'same-origin',
        keepalive: true,
        headers: { 'X-CSRF-Token': csrf, 'X-Requested-With': 'fetch' }
      }).then(function () {
        if (item) item.classList.remove('unread');
        window.location.href = window.appUrl ? appUrl(href) : href;
      }).catch(function () {
        window.location.href = window.appUrl ? appUrl(href) : href;
      });
    });
  });

  // 点「知道了」：只标已读
  Array.prototype.forEach.call(document.querySelectorAll('[data-msg-read]'), function (btn) {
    btn.addEventListener('click', function () {
      var id = btn.getAttribute('data-msg-read');
      var item = btn.closest('.msg-item');
      btn.disabled = true;
      markMsgRead(id).then(function () {
        if (item) item.classList.remove('unread');
        window.appToast('已标记为已读');
        setTimeout(function () { location.reload(); }, 500);
      }).catch(function () {
        window.appToast('操作失败，请重试');
        btn.disabled = false;
      });
    });
  });

  // 一键已读
  var readAll = document.getElementById('msg-readall');
  if (readAll) {
    readAll.addEventListener('click', function () {
      readAll.disabled = true;
      fetch('/api/my/messages/read-all', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'X-CSRF-Token': csrf, 'X-Requested-With': 'fetch' }
      }).then(function (r) {
        if (!r.ok) throw new Error('failed');
        return r.json();
      }).then(function () {
        window.appToast('已全部标记为已读');
        setTimeout(function () { location.reload(); }, 500);
      }).catch(function () {
        window.appToast('操作失败，请重试');
        readAll.disabled = false;
      });
    });
  }

  /* ---------------- viewport 高度修正（100dvh 兜底） ---------------- */
  function fixHeight() {
    var h = window.visualViewport ? window.visualViewport.height : window.innerHeight;
    document.documentElement.style.setProperty('--vh', h + 'px');
  }
  fixHeight();
  window.addEventListener('resize', fixHeight);
  if (window.visualViewport) window.visualViewport.addEventListener('resize', fixHeight);
})();
