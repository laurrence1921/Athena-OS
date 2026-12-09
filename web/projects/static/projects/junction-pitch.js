(() => {
  const root = document.body;
  const stageButtons = [...root.querySelectorAll('[data-pitch-select]')];
  const panels = [...root.querySelectorAll('[data-pitch-panel]')];
  const access = root.querySelector('[data-pitch-access]');
  const play = root.querySelector('[data-pitch-play]');
  const previous = root.querySelector('[data-pitch-prev]');
  const next = root.querySelector('[data-pitch-next]');
  const announcement = root.querySelector('[data-pitch-announcement]');
  const fullscreen = root.querySelector('[data-pitch-fullscreen]');
  const lastStage = stageButtons.length - 1;
  const stageDuration = 6500;
  let activeStage = 0;
  let autoplay = null;

  function pause() {
    window.clearInterval(autoplay);
    autoplay = null;
    play.dataset.playing = 'false';
    play.querySelector('span').textContent = activeStage === lastStage ? 'Replay walkthrough' : 'Play walkthrough';
  }

  function showStage(index) {
    activeStage = index;
    const stage = stageButtons[index];
    const panel = panels[index];
    root.dataset.pitchStage = stage.dataset.pitchSelect;
    access.textContent = panel.dataset.access;
    for (const [position, button] of stageButtons.entries()) {
      if (position === index) button.setAttribute('aria-current', 'step');
      else button.removeAttribute('aria-current');
      panels[position].hidden = position !== index;
    }
    previous.disabled = index === 0;
    next.querySelector('span').textContent = index === lastStage ? 'Restart' : 'Next';
    announcement.textContent = panel.querySelector('h2').textContent;
  }

  function chooseStage(index) {
    showStage(index);
    pause();
  }

  previous.addEventListener('click', () => chooseStage(activeStage - 1));
  next.addEventListener('click', () => chooseStage(activeStage === lastStage ? 0 : activeStage + 1));
  for (const [index, button] of stageButtons.entries()) {
    button.addEventListener('click', () => chooseStage(index));
    button.addEventListener('keydown', event => {
      const destinations = {
        ArrowLeft: Math.max(0, index - 1),
        ArrowRight: Math.min(lastStage, index + 1),
        Home: 0,
        End: lastStage,
      };
      if (!Object.hasOwn(destinations, event.key)) return;
      event.preventDefault();
      const destination = destinations[event.key];
      chooseStage(destination);
      stageButtons[destination].focus();
    });
  }

  play.addEventListener('click', () => {
    if (autoplay !== null) {
      pause();
      return;
    }
    if (activeStage === lastStage) showStage(0);
    play.dataset.playing = 'true';
    play.querySelector('span').textContent = 'Pause walkthrough';
    autoplay = window.setInterval(() => {
      showStage(activeStage + 1);
      if (activeStage === lastStage) pause();
    }, stageDuration);
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) pause();
  });

  if (document.fullscreenEnabled) {
    fullscreen.hidden = false;
    fullscreen.addEventListener('click', async () => {
      try {
        if (document.fullscreenElement) await document.exitFullscreen();
        else await document.documentElement.requestFullscreen();
      } catch {
        announcement.textContent = 'Full screen was unavailable.';
      }
    });
    document.addEventListener('fullscreenchange', () => {
      fullscreen.querySelector('span').textContent = document.fullscreenElement ? 'Exit full screen' : 'Full screen';
    });
  }
})();
