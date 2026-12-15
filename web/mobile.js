// The same live controls move between the desktop columns and the phone.
// Do not recreate the video, speech follower, prompt, inputs or form handlers.
export const compactQuery = '(max-width: 760px), (max-width: 1024px) and (pointer: coarse)';

export function mountWorkspace(compact, refresh) {
  const $ = id => document.getElementById(id);
  const find = selector => document.querySelector(selector);
  const stage = $('stage'), settings = $('settingsSheet'), cues = $('cueSheet');
  const mode = $('modes'), tools = find('.quickTools');
  const slots = [];
  function slot(element, destination, before = null) {
    const origin = document.createComment('desktop');
    element.before(origin);
    const restore = () => origin.after(element);
    slots.push({show: () => destination.insertBefore(element, before), restore});
    return restore;
  }
  slot(find('.scriptPanel'), cues);
  slot(find('.inspector'), settings);
  slot($('changeScript'), find('.takeHead'));
  slot($('fullBtn'), find('.takeHead'));
  slot($('camQuick'), find('.signalbar'), $('cameraState'));
  slot($('formatSummary'), find('.signalbar'));
  const restoreModes = slot(mode, tools, $('openSettings'));
  function apply() {
    if (!compact.matches) {
      settings.close();
      cues.close();
    }
    for (const move of slots) compact.matches ? move.show() : move.restore();
    document.body.classList.toggle('phone', compact.matches);
  }
  apply();
  compact.addEventListener('change', () => { apply(); refresh(); });

  $('openCues').addEventListener('click', () => {
    cues.showModal();
    const current = find('#cueList .active');
    if (current) $('cueList').scrollTop += current.getBoundingClientRect().top -
      $('cueList').getBoundingClientRect().top - 8;
  });
  $('cueList').addEventListener('click', e => {
    if (cues.open && e.target.closest('button')) cues.close();
  });
  $('openSettings').addEventListener('click', () => {
    restoreModes();
    settings.showModal();
  });
  settings.addEventListener('close', () => {
    if (!settings.open && compact.matches) tools.insertBefore(mode, $('openSettings'));
  });
  for (const sheet of [settings, cues]) {
    sheet.addEventListener('click', event => {
      if (event.target === sheet) sheet.close();
    });
  }

  // A keyboard may shrink only the visual viewport, leaving the dialog behind it.
  function fitDialog() {
    const viewport = window.visualViewport;
    const style = document.documentElement.style;
    style.setProperty('--visible-height', (viewport?.height || window.innerHeight) + 'px');
    style.setProperty('--visible-top', (viewport?.offsetTop || 0) + 'px');
  }
  fitDialog();
  window.visualViewport?.addEventListener('resize', fitDialog);
  window.visualViewport?.addEventListener('scroll', fitDialog);

  // Fullscreen occupies a separate top layer. Notices must remain readable there.
  function placeNotice() {
    const parent = document.fullscreenElement === stage || stage.classList.contains('page-full')
      ? stage : find('dialog[open]') || document.body;
    if ($('toast').parentNode !== parent) parent.append($('toast'));
  }
  document.addEventListener('fullscreenchange', placeNotice);
  document.addEventListener('pagefullchange', placeNotice);
  document.addEventListener('close', placeNotice, true);

  // Keep the last few actual stage sizes even when the export is made after
  // exiting full screen. No extra media, identifiers or script text are logged.
  const history = [];
  const dimensions = el => [el.clientWidth, el.clientHeight];
  function geometry() {
    const fullscreen = document.fullscreenElement === stage ? 'native' :
      stage.classList.contains('page-full') ? 'page' : 'off';
    const sample = {
      layout: compact.matches ? 'phone' : 'desktop',
      viewport: [window.innerWidth, window.innerHeight],
      stage: dimensions(stage), promptBox: dimensions($('promptBox')), fullscreen,
    };
    if (!compact.matches || !stage.clientWidth) return sample;
    // Keep fullscreen geometry available after returning to the workbench.
    // Record distances only. No manuscript text or camera frames are sampled.
    const view = find('.js-prompt-window'), marker = find('.js-prompt-marker');
    if (view && marker) {
      const bounds = view.getBoundingClientRect();
      const edge = (fullscreen === 'off' ? $('promptBox') : stage).getBoundingClientRect().top;
      sample.promptTopInset = Math.round(bounds.top - edge);
      sample.promptHeight = Math.round(bounds.height);
      sample.guideY = marker.hidden ? null : Math.round(marker.getBoundingClientRect().top - bounds.top);
    }
    const controls = fullscreen === 'off'
      ? ['exportDiagnostics', 'changeScript', 'fullBtn', 'openSettings', 'play', 'record'].map($)
      : Array.from(stage.querySelectorAll('.js-prompt-button'));
    // Measure rendered bounds on resize/export, never in the audio loop.
    sample.controls = controls.map((el, i) => {
      const r = el.getBoundingClientRect();
      return {
        id: el.id || 'full-' + i,
        bounds: [r.left, r.top, r.width, r.height].map(Math.round),
        overflow: el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1,
      };
    });
    return sample;
  }
  let prior = '';
  function captureLayout() {
    if (!stage.clientWidth || !stage.clientHeight) return;
    const sample = geometry(), key = JSON.stringify(sample);
    if (key === prior) return;
    prior = key;
    history.push({time: Date.now(), ...sample});
    if (history.length > 24) history.shift();
  }
  // Collect only after the prompter has applied its resized row height.
  const observe = new ResizeObserver(() => requestAnimationFrame(captureLayout));
  observe.observe(stage);
  observe.observe($('promptBox'));

  return {
    placeNotice,
    diagnostics: () => ({revision: 'M1.2', ...geometry(), history: history.slice()}),
  };
}
