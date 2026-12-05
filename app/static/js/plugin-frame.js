/* 教师端插件页面：让承载插件整页的 iframe 高度跟随内容自适应。
 *
 * 为什么需要：插件页面是独立整页（自带 CSS/JS），用 iframe 承载才能让插件
 * 零改动就留在教师端的导航与框架里；但 iframe 默认高度固定，插件内容长了会被
 * 截断，短了又留一大片空白。iframe 与主站同源，因此可以直接读 contentDocument
 * 的实际高度并回写。
 */
(function () {
  var frame = document.getElementById('plug-frame');
  if (!frame) return;

  function measure() {
    try {
      var doc = frame.contentDocument;
      if (!doc || !doc.body) return 0;
      return Math.max(
        doc.body.scrollHeight,
        doc.body.offsetHeight,
        doc.documentElement.scrollHeight
      );
    } catch (e) {
      return 0; // 读不到就保持原高度，不做破坏性改动
    }
  }

  function fit() {
    var h = measure();
    if (!h) return;
    var next = h + 8; // 留一点余量，避免最后一行贴着边框
    if (Math.abs(frame.getBoundingClientRect().height - next) > 2) {
      frame.style.height = next + 'px';
    }
  }

  frame.addEventListener('load', fit);

  // 插件页面常有异步渲染（列表拉取完才变高），开头轮询几次
  var tries = 0;
  var timer = setInterval(function () {
    fit();
    if (++tries >= 12) clearInterval(timer);
  }, 500);

  window.addEventListener('resize', fit);
})();
