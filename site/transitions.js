// Page transitions for the home page, the contact page and the demo.
// Leaving: the page lifts and fades out, then the next page loads.
// Arriving: the new page rises in (CSS, see .page-in).
// "How it works" and other links within the page glide there instead of jumping.
(function () {
  "use strict";
  var calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var root = document.documentElement;
  // Browsers with native cross-page transitions (CSS @view-transition) animate the change themselves.
  // Opening the site as files (file://) never gets them, so it always uses the fallback below.
  var native = "onpagereveal" in window && location.protocol !== "file:";
  if (!native) root.classList.add("page-in");
  setTimeout(function () { root.classList.remove("page-in"); }, 1200);

  // The header turns solid once the page has scrolled under it.
  var header = document.querySelector("header");
  if (header) {
    var mark = function () { header.classList.toggle("scrolled", scrollY > 8); };
    window.addEventListener("scroll", mark, { passive: true });
    mark();
  }

  // Coming back with the browser's Back button can restore a faded-out page; show it again.
  window.addEventListener("pageshow", function () { root.classList.remove("page-out"); });

  document.addEventListener("click", function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest ? e.target.closest("a[href]") : null;
    if (!a || a.target || a.hasAttribute("download")) return;
    var href = a.getAttribute("href");
    if (/^(mailto:|tel:)/.test(href)) return;
    var url = new URL(a.href, location.href);
    if (url.origin !== location.origin && location.protocol !== "file:") return;
    if (/^https?:/.test(href) && url.host !== location.host) return;    // other websites open normally

    // A link to a place on this page: glide there.
    if (url.pathname === location.pathname && url.hash && !/^#\//.test(url.hash)) {
      var spot = document.querySelector(url.hash);
      if (!spot) return;
      e.preventDefault();
      spot.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
      history.pushState(null, "", url.hash);
      return;
    }
    if (url.pathname === location.pathname) return;                      // e.g. the demo's own #/ routes

    // Another page on this site: the browser animates it natively, or we fade this one out first.
    if (calm || native) return;
    e.preventDefault();
    root.classList.add("page-out");
    setTimeout(function () { location.href = url.href; }, 220);
  });
})();
