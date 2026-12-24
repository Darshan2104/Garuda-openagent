// Diagram controls: zoom, pan and full screen for Mermaid diagrams.
//
// Material renders each ```mermaid block into a `div.mermaid` whose SVG sits in a
// closed shadow root, so the SVG cannot be reached. Everything here works on that
// host element: it is wrapped in a frame with a toolbar, and zoom and pan are a
// CSS transform on the host. Styles are in ../stylesheets/explainers.css.
//
//   .gd-diagram                 frame (also the full-screen element)
//     .gd-diagram__bar          toolbar: hint, zoom out, zoom level, zoom in, reset, full screen
//     .gd-diagram__viewport     clips the diagram; drag here to pan
//       div.mermaid             the host Material rendered
//
// A plain wheel scrolls the page; Ctrl or Cmd + wheel (and a trackpad pinch) zooms.
// A click without a drag is left alone, so `click` links inside diagrams work.
// With focus on a control: + and - zoom, 0 resets, the arrow keys move the diagram.
(function () {
  "use strict";

  var MIN = 0.4;
  var MAX = 5;
  var STEP = 1.25;
  var NARROW = 720; // full screen below this width starts at a readable size
  var READABLE = 0.85; // that size, as a part of the drawing's natural one (16px text)
  var DRAG_THRESHOLD = 5; // pixels a pointer must move before a press becomes a drag
  var isMac = /Mac|iPhone|iPad/.test(navigator.platform || "");

  // Material colours the arrowheads of sequence diagrams by the id "arrowhead", but
  // Mermaid now puts the diagram's own id in front of it, which leaves them dark
  // grey in dark mode. Add the same rule for the new ids when Material sets Mermaid up.
  if (typeof window.mermaid === "undefined") {
    var library;
    Object.defineProperty(window, "mermaid", {
      configurable: true,
      get: function () { return library; },
      set: function (value) {
        library = value;
        if (!value || typeof value.initialize !== "function") return;
        var initialize = value.initialize;
        value.initialize = function (config) {
          var fill = '[id$="-arrowhead"] path{fill:var(--md-mermaid-sequence-message-line-color);stroke:none}';
          return initialize.call(value, Object.assign({}, config, { themeCSS: (config.themeCSS || "") + fill }));
        };
      }
    });
  }

  function clamp(value, low, high) {
    return Math.min(high, Math.max(low, value));
  }

  function makeButton(label, text, className) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "gd-diagram__button" + (className ? " " + className : "");
    button.setAttribute("aria-label", label);
    button.title = label;
    button.textContent = text;
    return button;
  }

  function wrap(host) {
    var parent = host.parentElement;
    if (!parent || parent.classList.contains("gd-diagram__viewport")) return;

    var frame = document.createElement("div");
    frame.className = "gd-diagram";
    var bar = document.createElement("div");
    bar.className = "gd-diagram__bar";
    bar.setAttribute("role", "toolbar");
    bar.setAttribute("aria-label", "Diagram controls");
    var hint = document.createElement("span");
    hint.className = "gd-diagram__hint";
    hint.textContent = "Drag to move · " + (isMac ? "⌘" : "Ctrl") + " + scroll to zoom";
    var zoomOut = makeButton("Zoom out", "−");
    var level = document.createElement("span");
    level.className = "gd-diagram__level";
    level.setAttribute("aria-live", "polite");
    var zoomIn = makeButton("Zoom in", "+");
    var reset = makeButton("Reset zoom and position", "Reset", "gd-diagram__button--text");
    var full = makeButton("Open full screen", "Full screen", "gd-diagram__button--text");
    full.setAttribute("aria-pressed", "false");
    [hint, zoomOut, level, zoomIn, reset, full].forEach(function (node) {
      bar.appendChild(node);
    });
    var viewport = document.createElement("div");
    viewport.className = "gd-diagram__viewport";

    parent.insertBefore(frame, host);
    frame.appendChild(bar);
    frame.appendChild(viewport);
    viewport.appendChild(host);

    var scale = 1;
    var tx = 0;
    var ty = 0;

    function apply(animate) {
      host.classList.toggle("gd-diagram__host--animate", Boolean(animate));
      host.style.transform =
        scale === 1 && tx === 0 && ty === 0
          ? ""
          : "translate(" + tx + "px, " + ty + "px) scale(" + scale + ")";
      level.textContent = Math.round(scale * 100) + "%";
      frame.classList.toggle("gd-diagram--moved", scale !== 1 || tx !== 0 || ty !== 0);
      zoomOut.disabled = scale <= MIN;
      zoomIn.disabled = scale >= MAX;
    }

    // Zoom so that the point (x, y) of the viewport stays where it is. The host is
    // scaled from its own top left corner, which is not the viewport's: there is
    // padding, and full screen centres the host. (offsetLeft and offsetTop ignore
    // the transform.)
    function zoomAt(x, y, next, animate) {
      next = clamp(next, MIN, MAX);
      if (next === scale) return;
      x -= host.offsetLeft - viewport.offsetLeft;
      y -= host.offsetTop - viewport.offsetTop;
      var ratio = next / scale;
      tx = x - (x - tx) * ratio;
      ty = y - (y - ty) * ratio;
      scale = next;
      apply(animate);
    }

    function zoomCentre(factor) {
      zoomAt(viewport.clientWidth / 2, viewport.clientHeight / 2, scale * factor, true);
    }

    function resetView(animate) {
      scale = 1;
      tx = 0;
      ty = 0;
      apply(animate);
    }

    // Full screen starts with the drawing enlarged to fill the screen; on a narrow
    // screen, where a whole drawing would be too small to read, it starts at a
    // readable size and the reader pans. The SVG is out of reach, so its size is
    // worked out from the host, which is as tall as the drawing plus a fixed gap:
    // its height at two narrow probe widths gives the drawing's proportions and
    // that gap, and its height when nothing limits it gives the natural size.
    function fitView() {
      host.classList.remove("gd-diagram__host--animate");
      host.style.transform = "";
      host.style.flex = "none"; // or the full-screen flex box shrinks the wide probe
      function sizeAt(width) {
        host.style.width = width;
        return host.getBoundingClientRect();
      }
      var box = sizeAt("");
      var low = sizeAt("200px"); // wide enough that the drawing is taller than one text line
      var high = sizeAt("400px");
      var natural = sizeAt("6000px");
      host.style.width = "";
      host.style.flex = "";
      var hostWidth = box.width;
      var boxHeight = box.height;
      var slope = (high.height - low.height) / (high.width - low.width); // height gained per pixel of width
      if (!(slope > 0) || !hostWidth) return resetView(false);
      var gap = Math.max(0, low.height - slope * low.width);
      var height = boxHeight - gap;
      var width = Math.min(hostWidth, height / slope);
      var room = 0.92; // leave a margin around the drawing
      var fit = Math.min((hostWidth * room) / width, (viewport.clientHeight * room) / height);
      if (viewport.clientWidth < NARROW) {
        fit = Math.max(fit, (READABLE * (natural.height - gap)) / slope / width);
      }
      scale = clamp(fit, MIN, MAX);
      tx = (hostWidth - width * scale) / 2;
      ty = (boxHeight - height * scale) / 2;
      // A drawing that no longer fits starts at its beginning: the top, and the
      // left edge too when it is wider than it is tall.
      var margin = 8;
      if (width * scale > viewport.clientWidth && width > height) {
        tx = margin - (host.offsetLeft - viewport.offsetLeft);
      }
      if (height * scale > viewport.clientHeight) {
        ty = margin - (host.offsetTop - viewport.offsetTop);
      }
      apply(false);
    }

    function homeView(animate) {
      if (frame.classList.contains("gd-diagram--full")) fitView();
      else resetView(animate);
    }

    zoomIn.addEventListener("click", function () { zoomCentre(STEP); });
    zoomOut.addEventListener("click", function () { zoomCentre(1 / STEP); });
    reset.addEventListener("click", function () { homeView(true); });

    viewport.addEventListener("wheel", function (event) {
      if (!event.ctrlKey && !event.metaKey) return; // a plain wheel scrolls the page
      event.preventDefault();
      var box = viewport.getBoundingClientRect();
      var factor = Math.exp(-clamp(event.deltaY, -60, 60) * 0.01);
      zoomAt(event.clientX - box.left, event.clientY - box.top, scale * factor, false);
    }, { passive: false });

    // Drag to pan. Nothing is captured or cancelled until the pointer has really
    // moved, so a plain click still reaches a link inside the diagram.
    var press = null;
    var dragged = false;

    function touchPans() {
      return frame.classList.contains("gd-diagram--moved") || frame.classList.contains("gd-diagram--full");
    }

    viewport.addEventListener("pointerdown", function (event) {
      if (event.pointerType === "mouse" && event.button !== 0) return;
      if (event.pointerType === "touch" && !touchPans()) return; // let the page scroll
      press = { id: event.pointerId, x: event.clientX, y: event.clientY, tx: tx, ty: ty, moving: false };
      dragged = false;
    });

    viewport.addEventListener("pointermove", function (event) {
      if (!press || event.pointerId !== press.id) return;
      var dx = event.clientX - press.x;
      var dy = event.clientY - press.y;
      if (!press.moving) {
        if (Math.abs(dx) < DRAG_THRESHOLD && Math.abs(dy) < DRAG_THRESHOLD) return;
        press.moving = true;
        dragged = true;
        frame.classList.add("gd-diagram--dragging");
        try { viewport.setPointerCapture(press.id); } catch (error) { /* pointer already gone */ }
      }
      tx = press.tx + dx;
      ty = press.ty + dy;
      apply(false);
    });

    function endPress(event) {
      if (!press || event.pointerId !== press.id) return;
      press = null;
      frame.classList.remove("gd-diagram--dragging");
    }
    viewport.addEventListener("pointerup", endPress);
    viewport.addEventListener("pointercancel", endPress);

    // The click that ends a drag must not follow a link; any other click passes.
    viewport.addEventListener("click", function (event) {
      if (!dragged) return;
      dragged = false;
      event.preventDefault();
      event.stopPropagation();
    }, true);

    // Full screen: the Fullscreen API where it exists, a fixed overlay elsewhere.
    function isFull() {
      return frame.classList.contains("gd-diagram--full");
    }

    function setFull(on) {
      frame.classList.toggle("gd-diagram--full", on);
      full.setAttribute("aria-pressed", on ? "true" : "false");
      full.setAttribute("aria-label", on ? "Leave full screen" : "Open full screen");
      full.title = on ? "Leave full screen (Esc)" : "Open full screen";
      full.textContent = on ? "Close" : "Full screen";
      homeView(false);
    }

    function onOverlayKey(event) {
      if (event.key === "Escape") overlay(false);
    }

    function overlay(on) {
      frame.classList.toggle("gd-diagram--overlay", on);
      document.documentElement.classList.toggle("gd-diagram-open", on);
      if (on) document.addEventListener("keydown", onOverlayKey);
      else document.removeEventListener("keydown", onOverlayKey);
      setFull(on);
    }

    full.addEventListener("click", function () {
      if (document.fullscreenElement === frame) {
        document.exitFullscreen();
      } else if (isFull()) {
        overlay(false);
      } else if (frame.requestFullscreen && document.fullscreenEnabled) {
        frame.requestFullscreen().catch(function () { overlay(true); });
      } else {
        overlay(true);
      }
    });

    frame.addEventListener("fullscreenchange", function () {
      if (frame.classList.contains("gd-diagram--overlay")) return;
      setFull(document.fullscreenElement === frame);
    });

    // Keys work while focus is on any control of this diagram.
    frame.addEventListener("keydown", function (event) {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      var pan = 40;
      var handled = true;
      // The browser leaves its own full screen on Escape; this covers the rest.
      if (event.key === "Escape" && document.fullscreenElement === frame) document.exitFullscreen();
      else if (event.key === "+" || event.key === "=") zoomCentre(STEP);
      else if (event.key === "-" || event.key === "_") zoomCentre(1 / STEP);
      else if (event.key === "0") homeView(true);
      else if (event.key === "ArrowLeft") { tx += pan; apply(true); }
      else if (event.key === "ArrowRight") { tx -= pan; apply(true); }
      else if (event.key === "ArrowUp") { ty += pan; apply(true); }
      else if (event.key === "ArrowDown") { ty -= pan; apply(true); }
      else handled = false;
      if (handled) event.preventDefault();
    });

    apply(false);
  }

  function scan() {
    document.querySelectorAll("div.mermaid").forEach(wrap);
  }

  // Diagrams are rendered some time after the page is shown, and again after
  // every instant navigation, so watch for new ones instead of guessing when.
  var queued = false;
  var observer = null;

  function queueScan() {
    if (queued) return;
    queued = true;
    window.requestAnimationFrame(function () {
      queued = false;
      scan();
    });
  }

  function start() {
    // An overlay left open must not survive a page swap.
    document.documentElement.classList.remove("gd-diagram-open");
    scan();
    if (window.MutationObserver && !observer) {
      observer = new MutationObserver(queueScan);
      observer.observe(document.body, { childList: true, subtree: true });
    }
  }

  if (window.document$ && typeof window.document$.subscribe === "function") {
    window.document$.subscribe(start);
  } else if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
