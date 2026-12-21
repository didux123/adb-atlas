// Refresh the page content when the server reports a change (SSE, no dependency).
(function () {
  var dot = document.getElementById("live");
  var timer = null;
  function openIds() {
    return Array.prototype.map.call(
      document.querySelectorAll("details[data-id]:not([open])"), function (d) { return d.dataset.id; });
  }
  function refresh() {
    var closed = openIds();
    fetch(location.href, { headers: { "X-Requested-With": "live" } })
      .then(function (r) { return r.ok ? r.text() : null; })
      .then(function (html) {
        if (!html) return;
        var doc = new DOMParser().parseFromString(html, "text/html");
        var fresh = doc.getElementById("content");
        if (!fresh) return;
        closed.forEach(function (id) {
          var d = fresh.querySelector('details[data-id="' + id + '"]');
          if (d) d.removeAttribute("open");
        });
        document.getElementById("content").replaceWith(fresh);
      });
  }
  var es = new EventSource("/events");
  es.onopen = function () { if (dot) dot.classList.add("on"); };
  es.onerror = function () { if (dot) dot.classList.remove("on"); };
  es.addEventListener("change", function () {
    clearTimeout(timer);
    timer = setTimeout(refresh, 300);
  });
})();
