// Reads a reflection aloud via the browser's built-in TTS (no API key, no
// backend cost). Each persona gets its own rate/pitch so Admiral, Comma and
// Skipper don't all sound identical on devices with only one system voice.
(function () {
  if (!('speechSynthesis' in window)) return;

  var PERSONA_TUNING = {
    admiral: { rate: 0.92, pitch: 0.82 },
    comma: { rate: 1.05, pitch: 1.05 },
    skipper: { rate: 1.15, pitch: 1.2 },
  };

  var englishVoices = [];
  function loadVoices() {
    englishVoices = window.speechSynthesis.getVoices().filter(function (v) {
      return v.lang.indexOf('en') === 0;
    });
  }
  loadVoices();
  if ('onvoiceschanged' in window.speechSynthesis) {
    window.speechSynthesis.onvoiceschanged = loadVoices;
  }

  // A stable, cheap string hash so the same persona always lands on the same
  // voice index for a given browser's voice list, without hardcoding names
  // that vary across OS/browser.
  function hashString(s) {
    var h = 0;
    for (var i = 0; i < s.length; i++) {
      h = (h << 5) - h + s.charCodeAt(i);
      h |= 0;
    }
    return Math.abs(h);
  }

  var current = null; // { button }

  function reset(button) {
    button.textContent = '\uD83D\uDD0A Listen';
    button.classList.remove('speaking');
    button.setAttribute('aria-pressed', 'false');
  }

  function stop() {
    window.speechSynthesis.cancel();
    if (current) reset(current.button);
    current = null;
  }

  function speak(button) {
    var target = document.getElementById(button.dataset.targetId);
    if (!target) return;
    var text = target.textContent.trim();
    if (!text) return;
    var tuning = PERSONA_TUNING[button.dataset.persona] || { rate: 1, pitch: 1 };

    window.speechSynthesis.cancel();

    var utterance = new SpeechSynthesisUtterance(text);
    utterance.rate = tuning.rate;
    utterance.pitch = tuning.pitch;
    if (englishVoices.length) {
      utterance.voice = englishVoices[hashString(button.dataset.persona) % englishVoices.length];
    }
    utterance.onend = function () {
      if (current && current.button === button) stop();
    };
    utterance.onerror = function () {
      if (current && current.button === button) stop();
    };

    current = { button: button };
    button.textContent = '\u23F9 Stop';
    button.classList.add('speaking');
    button.setAttribute('aria-pressed', 'true');
    window.speechSynthesis.speak(utterance);
  }

  document.addEventListener('click', function (e) {
    var button = e.target.closest('.btn-listen');
    if (!button) return;
    if (current && current.button === button) {
      stop();
    } else {
      speak(button);
    }
  });

  window.addEventListener('beforeunload', stop);
})();
