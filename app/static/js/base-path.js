/* 子路径部署支持（/battle 这类前缀）。
 *
 * 服务端把前缀放在 <meta name="app-base">，本文件必须在其它脚本之前加载：
 *   - appUrl(path)  给以 "/" 开头的路径补前缀（已带前缀或绝对 URL 原样返回）
 *   - 包装 fetch / sendBeacon / window.open，让业务代码里的 '/api/xxx' 不用改
 *
 * 根路径部署时 base 为空，所有函数退化为直通，行为与之前完全一致。
 */
(function () {
  var meta = document.querySelector('meta[name="app-base"]');
  var base = (meta && meta.getAttribute('content')) || '';
  base = base.replace(/\/+$/, '');
  window.APP_BASE = base;

  function appUrl(u) {
    if (!base || typeof u !== 'string') return u;
    if (u.charAt(0) !== '/' || u.charAt(1) === '/') return u; // 相对路径 / 协议相对 URL 不动
    if (u === base || u.indexOf(base + '/') === 0) return u; // 已经带前缀
    return base + u;
  }
  window.appUrl = appUrl;

  if (window.fetch) {
    var rawFetch = window.fetch;
    window.fetch = function (input, init) {
      try {
        if (typeof input === 'string') {
          input = appUrl(input);
        } else if (input instanceof Request) {
          var fixed = appUrl(input.url);
          if (fixed !== input.url) input = new Request(fixed, input);
        }
      } catch (e) {
        /* 构造 Request 失败就按原样发，不因为前缀逻辑阻断请求 */
      }
      return rawFetch.call(this, input, init);
    };
  }

  if (navigator.sendBeacon) {
    var rawBeacon = navigator.sendBeacon.bind(navigator);
    navigator.sendBeacon = function (u, data) {
      return rawBeacon(appUrl(u), data);
    };
  }

  var rawOpen = window.open;
  window.open = function (u) {
    return rawOpen.call(window, typeof u === 'string' ? appUrl(u) : u);
  };
})();
