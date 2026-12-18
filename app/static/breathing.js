// A short guided breathing break -- purely client-side, no AI call, no save.
// Deliberately not labeled "exercise"/"CBT"/"therapy" in any visible copy;
// see OPEN_DECISIONS.md on not making clinical claims this build hasn't
// been signed off for.
(function () {
  var toggle = document.getElementById('breathing-toggle');
  if (!toggle) return;
  var panel = document.getElementById('breathing-panel');
  var circle = document.getElementById('breathing-circle');
  var label = document.getElementById('breathing-label');
  var closeBtn = document.getElementById('breathing-close');

  var reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  var PHASES = [
    { text: 'Breathe in...', cls: 'is-inhale', ms: 4000 },
    { text: 'Hold...', cls: 'is-inhale', ms: 4000 },
    { text: 'Breathe out...', cls: 'is-exhale', ms: 4000 },
    { text: 'Hold...', cls: 'is-exhale', ms: 4000 },
  ];
  var idx = 0;
  var timer = null;

  function step() {
    var phase = PHASES[idx];
    label.textContent = phase.text;
    circle.className = 'breathing-circle' + (reducedMotion ? '' : ' ' + phase.cls);
    idx = (idx + 1) % PHASES.length;
    timer = setTimeout(step, phase.ms);
  }

  function start() {
    panel.hidden = false;
    idx = 0;
    step();
  }

  function stop() {
    clearTimeout(timer);
    panel.hidden = true;
  }

  toggle.addEventListener('click', start);
  closeBtn.addEventListener('click', stop);
})();
