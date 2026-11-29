/* 平台定制脚本（同源，符合 CSP）：侧栏默认收起、清除历史侧栏展开状态。 */
(function () {
  'use strict';

  // 清掉 pdf.js 偏好里可能记录的侧栏展开状态，避免刷新后自动展开
  try {
    var raw = localStorage.getItem('pdfjs.preferences');
    if (raw) {
      var pref = JSON.parse(raw);
      var changed = false;
      Object.keys(pref).forEach(function (k) {
        if (/sidebar/i.test(k)) { delete pref[k]; changed = true; }
      });
      if (changed) localStorage.setItem('pdfjs.preferences', JSON.stringify(pref));
    }
  } catch (e) {}

  function forceCloseSidebar() {
    try {
      var app = window.PDFViewerApplication;
      if (app && app.pdfSidebar && typeof app.pdfSidebar.close === 'function') {
        app.pdfSidebar.close();
        return true;
      }
    } catch (e) {}
    return false;
  }

  // run() 之后 pdfSidebar 才就绪，轮询等待并强制收起一次
  var tries = 0;
  var timer = setInterval(function () {
    if (forceCloseSidebar() || ++tries > 60) clearInterval(timer);
  }, 100);
})();
