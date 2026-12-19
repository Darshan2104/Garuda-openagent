// Site-wide behaviour: a card that holds exactly one link is clickable as a whole.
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

  function init() {
    wireCards(document);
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
