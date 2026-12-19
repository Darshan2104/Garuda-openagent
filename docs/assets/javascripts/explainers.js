// Interactive explainers.
//
// Each explainer is plain HTML in docs/_snippets/<name>.md, marked with
// data-gd-explainer="<name>". All of its text is in that HTML, so it reads
// correctly with scripts off; this file only adds the interaction (showing one
// part at a time, highlighting, stepping). Styles: ../stylesheets/explainers.css.
//
// Shared markup contract:
//   [data-gd-controls]            buttons and inputs; `hidden` in the HTML, shown here
//   [data-gd-live]                region announced when its content changes
//   [data-gd-group="g"]           a single-choice group of button[data-gd-value="v"]
//   [data-gd-when="g:v|w h:x"]    shown only while group g is v or w, and h is x
//   [data-gd-lit="g:v|w"]         gets .is-on / .is-off instead of being hidden
// The flow stepper and the path chooser add a few attributes of their own,
// described above their functions.
(function () {
  "use strict";

  function all(root, selector) {
    return Array.prototype.slice.call(root.querySelectorAll(selector));
  }

  function reveal(root) {
    root.classList.add("gd-ex--js");
    all(root, "[data-gd-controls]").forEach(function (element) {
      element.hidden = false;
    });
    all(root, "[data-gd-live]").forEach(function (element) {
      element.setAttribute("aria-live", "polite");
    });
  }

  // Single-choice button groups. Returns the state object, {group: value}.
  function choices(root, onChange) {
    var state = {};

    function matches(spec) {
      return spec.split(/\s+/).every(function (term) {
        var parts = term.split(":");
        return !parts[1] || parts[1].split("|").indexOf(state[parts[0]]) !== -1;
      });
    }

    function render() {
      all(root, "[data-gd-when]").forEach(function (element) {
        element.hidden = !matches(element.dataset.gdWhen);
      });
      all(root, "[data-gd-lit]").forEach(function (element) {
        var on = matches(element.dataset.gdLit);
        element.classList.toggle("is-on", on);
        element.classList.toggle("is-off", !on);
      });
      if (onChange) onChange(state);
    }

    all(root, "[data-gd-group]").forEach(function (group) {
      var buttons = all(group, "button[data-gd-value]");
      function pick(button) {
        state[group.dataset.gdGroup] = button.dataset.gdValue;
        buttons.forEach(function (other) {
          other.setAttribute("aria-pressed", other === button ? "true" : "false");
        });
      }
      if (buttons.length) pick(buttons[0]);
      buttons.forEach(function (button) {
        button.addEventListener("click", function () {
          pick(button);
          render();
        });
      });
    });

    render();
    return state;
  }

  // "How Garuda fits together": one group, `path`.
  function fitTogether(root) {
    reveal(root);
    choices(root);
  }

  // "How a tool call is screened": groups `call` and `mode`. The result that is
  // shown carries data-gd-outcome (allow | ask | deny) and data-gd-stage (the
  // stage that decided: tool | args | none); the stage list is marked from them.
  function toolCallScreening(root) {
    reveal(root);
    var stages = all(root, ".gd-screen__stages li");
    var outs = all(root, "[data-gd-out]");
    choices(root, function () {
      var result = all(root, ".gd-screen__result").filter(function (element) {
        return !element.hidden;
      })[0];
      if (!result) return;
      var outcome = result.dataset.gdOutcome;
      var decided = { tool: 0, args: 1 }[result.dataset.gdStage];
      root.dataset.gdOutcome = outcome;
      stages.forEach(function (stage, index) {
        var last = index === stages.length - 1;
        stage.classList.toggle("is-pass", !last && (decided === undefined || index < decided || (decided === 1 && index === 2)));
        stage.classList.toggle("is-decide", !last && index === decided);
        stage.classList.toggle("is-skip", !last && decided === 0 && index > 0);
      });
      outs.forEach(function (out) {
        out.classList.toggle("is-on", out.dataset.gdOut === outcome);
      });
    });
  }

  // "Which path is for me?".
  //   input[data-gd-have="x"]            checkbox: something the reader has
  //   input[data-gd-want="y"]            radio: what the reader wants
  //   .gd-path__card[data-gd-have="x z"][data-gd-want="y"]
  //                                      shown when y is chosen and x or z is ticked;
  //                                      the card with an empty data-gd-have is shown
  //                                      while nothing is ticked
  //   [data-gd-count]                    line above the cards; its texts are the
  //                                      data-gd-template-none / -one / -many attributes
  function pathChooser(root) {
    reveal(root);
    var haves = all(root, "input[data-gd-have]");
    var wants = all(root, "input[data-gd-want]");
    var cards = all(root, ".gd-path__card");
    var count = root.querySelector("[data-gd-count]");

    function render() {
      var have = haves.filter(function (input) { return input.checked; })
        .map(function (input) { return input.dataset.gdHave; });
      var want = (wants.filter(function (input) { return input.checked; })[0] || wants[0]).dataset.gdWant;
      var shown = 0;
      cards.forEach(function (card) {
        var needs = card.dataset.gdHave.split(/\s+/).filter(Boolean);
        var show = needs.length
          ? card.dataset.gdWant === want && needs.some(function (need) { return have.indexOf(need) !== -1; })
          : have.length === 0;
        card.hidden = !show;
        if (show && needs.length) shown += 1;
      });
      if (count) {
        var template = shown === 0 ? count.dataset.gdTemplateNone
          : shown === 1 ? count.dataset.gdTemplateOne : count.dataset.gdTemplateMany;
        count.textContent = template.replace("{n}", String(shown));
        count.hidden = false;
      }
    }

    haves.concat(wants).forEach(function (input) {
      input.addEventListener("change", render);
    });
    render();
  }

  // "A flow, step by step".
  //   [data-gd-step="id"][data-gd-node="n"]   one panel per step; n is the track node it lights
  //   button[data-gd-goto="id"]               track node: jump to that step
  //   [data-gd-loop]                          the "changes requested" branch on the track
  //   button[data-gd-action]                  back | next | play | approve | changes
  //   [data-gd-status][data-gd-template]      round counter, "Review round {n} of {max}"
  //   data-gd-max-rounds on the root          how often the reviewer may send the work back
  function flowStepper(root) {
    reveal(root);
    var maxRounds = parseInt(root.dataset.gdMaxRounds, 10) || 1;
    var NEXT = { plan: "build", build: "review", rework: "review", review: "checks", checks: "done" };
    var PLAY_MS = 2800;

    var panels = {};
    all(root, "[data-gd-step]").forEach(function (panel) {
      panels[panel.dataset.gdStep] = panel;
    });
    var nodes = all(root, "button[data-gd-goto]");
    var order = nodes.map(function (node) { return node.dataset.gdGoto; });
    var loop = root.querySelector("[data-gd-loop]");
    var status = root.querySelector("[data-gd-status]");
    var buttons = {};
    all(root, "button[data-gd-action]").forEach(function (button) {
      buttons[button.dataset.gdAction] = button;
    });
    var playLabel = buttons.play ? buttons.play.textContent : "";

    var state = { step: "plan", round: 0 };
    var history = [];
    var timer = null;
    var loopShown = false; // Play takes the "changes requested" branch once

    function render() {
      Object.keys(panels).forEach(function (id) {
        panels[id].hidden = id !== state.step;
      });
      var current = panels[state.step].dataset.gdNode;
      nodes.forEach(function (node) {
        var id = node.dataset.gdGoto;
        if (id === current) node.setAttribute("aria-current", "step");
        else node.removeAttribute("aria-current");
        node.classList.toggle("is-done", order.indexOf(id) < order.indexOf(current));
      });
      root.dataset.gdState = state.step;
      if (loop) loop.classList.toggle("is-on", state.step === "rework");
      if (status) {
        status.textContent = state.round
          ? status.dataset.gdTemplate.replace("{n}", String(state.round)).replace("{max}", String(maxRounds))
          : "";
      }
      if (buttons.back) buttons.back.disabled = history.length === 0;
      if (buttons.next) buttons.next.disabled = !NEXT[state.step];
    }

    function go(step, round) {
      history.push(state);
      state = { step: step, round: round === undefined ? state.round : round };
      render();
    }

    function advance() {
      if (!NEXT[state.step]) return false;
      go(NEXT[state.step]);
      return true;
    }

    function requestChanges() {
      if (state.round < maxRounds) go("rework", state.round + 1);
      else go("stopped");
    }

    function stop() {
      if (timer) window.clearInterval(timer);
      timer = null;
      if (buttons.play) {
        buttons.play.setAttribute("aria-pressed", "false");
        buttons.play.textContent = playLabel;
      }
    }

    function tick() {
      if (!document.body.contains(root)) return stop(); // the page was swapped
      if (state.step === "review" && !loopShown) {
        loopShown = true;
        requestChanges();
      } else if (!advance()) {
        stop();
      }
      if (!NEXT[state.step]) stop();
    }

    function play() {
      if (!NEXT[state.step]) { // at an end: start again
        history = [];
        state = { step: "plan", round: 0 };
        render();
      }
      loopShown = state.round > 0;
      buttons.play.setAttribute("aria-pressed", "true");
      if (buttons.play.dataset.gdLabelOn) buttons.play.textContent = buttons.play.dataset.gdLabelOn;
      timer = window.setInterval(tick, PLAY_MS);
    }

    function on(name, handler) {
      if (!buttons[name]) return;
      buttons[name].addEventListener("click", function () {
        stop();
        handler();
      });
    }

    on("next", advance);
    on("approve", advance);
    on("changes", requestChanges);
    on("back", function () {
      if (!history.length) return;
      state = history.pop();
      render();
    });
    if (buttons.play) {
      buttons.play.addEventListener("click", function () {
        if (timer) stop();
        else play();
      });
    }
    nodes.forEach(function (node) {
      node.addEventListener("click", function () {
        stop();
        var id = node.dataset.gdGoto;
        go(id, id === "plan" || id === "build" ? 0 : state.round);
      });
    });

    render();
  }

  var SETUP = {
    "fit-together": fitTogether,
    "flow-stepper": flowStepper,
    "path-chooser": pathChooser,
    "tool-call-screening": toolCallScreening,
  };

  function init() {
    all(document, "[data-gd-explainer]").forEach(function (root) {
      var setup = SETUP[root.dataset.gdExplainer];
      if (!setup || root.dataset.gdReady) return;
      root.dataset.gdReady = "true";
      setup(root);
    });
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
