// Site-wide behaviour: a card that holds exactly one link is clickable as a whole,
// and long keys in tables break at sensible places.
(function () {
  "use strict";

  function wireCards(root) {
    root.querySelectorAll(".md-typeset .grid.cards > ul > li, .md-typeset .grid.cards > ol > li").forEach(function (card) {
      if (card.dataset.gdCard) return;
      card.dataset.gdCard = "1";
      var links = card.querySelectorAll("a[href]");
      if (links.length !== 1) return;
      card.classList.add("gd-card-link");
      card.addEventListener("click", function (event) {
        if (event.target.closest("a, button, input, summary")) return;
        if (window.getSelection && String(window.getSelection())) return;
        links[0].click();
      });
    });
  }

  // A long code or key in the first column of a table may break after a dot or a
  // slash, never in the middle of a word (see "Tables" in theme.css). A <wbr> is
  // not text, so copying and searching are unaffected.
  function wireKeys(root) {
    root.querySelectorAll(".md-typeset table:not([class]) td:first-child code").forEach(function (code) {
      if (code.children.length || !/[./]./.test(code.textContent)) return;
      var parts = code.textContent.split(/(?<=[./])(?=[^./])/);
      code.textContent = "";
      parts.forEach(function (part, index) {
        if (index) code.appendChild(document.createElement("wbr"));
        code.appendChild(document.createTextNode(part));
      });
    });
  }

  function init() {
    wireCards(document);
    wireKeys(document);
  }

  // Material's instant navigation swaps the page without a reload; document$ fires on every page.
  if (window.document$ && typeof window.document$.subscribe === "function") {
    window.document$.subscribe(init);
  } else if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
