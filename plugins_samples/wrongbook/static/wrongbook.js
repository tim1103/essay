/* 错题本 · 学生端交互脚本
 *
 * 兼容性要求（平板浏览器基线）：
 *  - 用 var / function 写法，不用可选链 ?.、不用 ??、不用 async-await 顶层
 *  - 不用 ResizeObserver / IntersectionObserver
 *  - 不用 eval / new Function
 *  - fetch 用 Promise 链式写法（老内核 fetch 有时不支持 async/await 语法糖）
 *
 * 交互原则：一律 fetch 调插件自己的接口，拿 JSON 后局部更新 DOM，不整页刷新。
 */
(function () {
  'use strict';

  var root = document.getElementById('wb-root');
  if (!root) return;

  var CSRF = root.getAttribute('data-csrf') || '';
  if (!CSRF) {
    // 兜底：主站学生端把 csrf 放在 #page-data 里
    var pd = document.getElementById('page-data');
    if (pd) {
      try { CSRF = (JSON.parse(pd.textContent) || {}).csrf || ''; } catch (e) { CSRF = ''; }
    }
  }

  var API = '/plug/wrongbook/api/items';
  var form = document.getElementById('wb-form');
  var msg = document.getElementById('wb-msg');
  var list = document.getElementById('wb-list');
  var search = document.getElementById('wb-search');

  var LEVELS = { 1: '没思路', 2: '粗心', 3: '完全不会' };

  function esc(s) {
    return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function say(text, kind) {
    if (!msg) return;
    msg.textContent = text || '';
    msg.className = 'wb-msg' + (kind ? ' is-' + kind : '');
  }

  function request(method, url, body) {
    var opt = { method: method, headers: { 'X-CSRF-Token': CSRF } };
    if (body !== undefined) {
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body);
    }
    return fetch(url, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) {
          var err = new Error(j.message || ('请求失败（' + r.status + '）'));
          err.code = j.error;
          throw err;
        }
        return j;
      });
    });
  }

  function renderItems(items) {
    if (!list) return;
    if (!items.length) {
      list.innerHTML = '<p class="wb-empty">没有匹配的错题。</p>';
      return;
    }
    var html = '';
    for (var i = 0; i < items.length; i++) {
      var it = items[i] || {};
      var meta = LEVELS[it.level] || '';
      if (it.reason) meta += ' · ' + it.reason;
      html += '<div class="wb-item' + (it.mastered ? ' is-done' : '') + '" data-id="' + esc(it.id) + '">' +
        '<div class="wb-item-main">' +
          '<div class="wb-item-title">' +
            (it.subject ? '<span class="wb-tag">' + esc(it.subject) + '</span>' : '') +
            esc(it.knowledge || it.subject || '(未命名)') +
          '</div>' +
          '<div class="wb-item-meta">' + esc(meta) + '</div>' +
        '</div>' +
        '<button type="button" class="wb-toggle" data-id="' + esc(it.id) + '">' +
          (it.mastered ? '已掌握' : '标记已掌握') +
        '</button>' +
      '</div>';
    }
    list.innerHTML = html;
  }

  function reload() {
    var url = API;
    if (search && search.value) url += '?q=' + encodeURIComponent(search.value);
    return request('GET', url).then(function (j) {
      renderItems(j.items || []);
    }).catch(function (e) {
      say(e.message, 'err');
    });
  }

  function field(name) {
    var el = form ? form.querySelector('[name="' + name + '"]') : null;
    return el ? String(el.value || '').trim() : '';
  }

  // ---- 新增错题 ----
  if (form) {
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      // 不用 FormData（老 WebView 的 FormData.get 支持不稳），直接按 name 取值
      var payload = {
        subject: field('subject'),
        knowledge: field('knowledge'),
        reason: field('reason'),
        level: parseInt(field('level') || '1', 10)
      };
      if (!payload.subject && !payload.knowledge) {
        say('科目或知识点至少填一项', 'err');
        return;
      }
      request('POST', API, payload).then(function (j) {
        say('已保存。今日已记录 ' + j.today + ' / ' + j.limit + ' 条', 'ok');
        form.reset();
        return reload();
      }).catch(function (e) {
        say(e.message, 'err');
      });
    });
  }

  // ---- 标记 / 取消「已掌握」（事件委托，避免重绘后监听器失效） ----
  if (list) {
    list.addEventListener('click', function (ev) {
      var btn = ev.target;
      if (!btn || !btn.getAttribute) return;
      // 不用 classList（老 WebView 支持不稳），直接看 class 字符串
      if (String(btn.className || '').indexOf('wb-toggle') < 0) return;
      var id = btn.getAttribute('data-id');
      if (!id) return;
      request('POST', API + '/' + id + '/mastered').then(function (j) {
        say(j.mastered ? '已标记为掌握 👍' : '已取消标记', 'ok');
        return reload();
      }).catch(function (e) {
        say(e.message, 'err');
      });
    });
  }

  // ---- 搜索（平台关掉搜索时这个输入框根本不存在） ----
  if (search) {
    var timer = null;
    search.addEventListener('input', function () {
      if (timer) clearTimeout(timer);
      timer = setTimeout(reload, 250);
    });
  }
})();
