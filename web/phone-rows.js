import {layoutPhoneRows} from './phone-phrases.js';

// A display-only cursor. The accepted guide, ASR seek revision, audio queues
// and per-character color evidence remain owned by the original prompter.
export class PhoneRows {
  constructor(viewport) {
    this.layoutRows = layoutPhoneRows;
    this.viewport = viewport;
    this.timer = null;
    this.metrics = null;
  }

  get enabled() { return this.viewport.matches; }

  cancel() {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }

  detach(p) {
    if (!this.metrics) return;
    this.cancel();
    this.metrics = null;
    this.lines = null;
    p.renderedLines = null;
    p.reel.style.removeProperty('top');
    p.reel.style.removeProperty('--row-step');
    p.reel.style.removeProperty('--prompt-effective-size');
  }

  render(p, smooth, follow) {
    // ResizeObserver can run in the middle of a queued turn (toolbar,
    // fullscreen, rotation). Keep that turn if the manuscript is unchanged.
    const pending = this.timer !== null && this.lines === p.lines &&
      this.target === p.index && (p.playing || smooth || p.options.mode === 'manual');
    this.cancel();
    const height = p.window.clientHeight;
    const size = p.layoutMeta.effectiveFontSize || p.options.fontSize;
    const leading = p.options.lineHeight + .16;
    // Fit two rows even when the user shrinks the box during a locked take.
    // An integer pitch keeps the baseline independent of the manuscript length.
    const pitch = Math.min(Math.ceil(size * leading), Math.max(1, Math.floor((height - 1) / 2)));
    const fontSize = Math.min(size, pitch / leading);
    const reflow = this.lines !== p.lines || this.pitch !== pitch || this.height !== height;
    const delta = p.index - this.target;
    const turn = pending || (this.lines === p.lines && smooth &&
      (Math.abs(delta) === 1 || (follow && delta !== 0)));
    if (!turn) {
      this.cue = p.index;
      this.nextAt = 0;
    }
    if (reflow) this.nextAt = 0;
    if (this.lines !== p.lines) {
      p.reel.replaceChildren();
      this.lines = p.lines;
      p.renderedLines = p.lines;
    }
    this.pitch = pitch;
    this.height = height;
    if (this.target !== p.index || !turn) this.turnSeq = p.followSeq?.();
    this.target = p.index;
    this.fontSize = fontSize;
    this.count = Math.ceil(height / pitch);
    p.reel.style.setProperty('--prompt-effective-size', fontSize + 'px');
    p.reel.style.setProperty('--row-step', pitch + 'px');
    this.advance(p, turn && !reflow);
  }

  advance(p, turn) {
    this.timer = null;
    if (!this.enabled || this.lines !== p.lines || this.target !== p.index) return;
    const distance = this.target - this.cue;
    const delay = this.nextAt - performance.now();
    if (distance && delay > 0) {
      p.fullPos.textContent = (this.cue + 1) + ' / ' + p.lines.length;
      this.timer = setTimeout(() => this.advance(p, true), Math.ceil(delay));
      return;
    }
    const previousTop = Math.max(0, this.cue - 1);
    this.cue += Math.sign(distance);
    const top = Math.max(0, this.cue - 1);
    const duration = turn && top !== previousTop ? (Math.abs(distance) > 1 ? 65 : 150) : 0;

    // Keep one extra row above and below so the outgoing text stays visible
    // during a slide. The surviving nodes never move in manuscript coordinates.
    const first = Math.max(0, top - 1);
    const last = Math.min(p.lines.length - 1, top + this.count);
    const reel = p.reel;
    while (reel.firstElementChild && reel.firstElementChild.cueIndex < first)
      reel.firstElementChild.remove();
    while (reel.lastElementChild && reel.lastElementChild.cueIndex > last)
      reel.lastElementChild.remove();
    for (let i = (reel.firstElementChild?.cueIndex ?? first) - 1; i >= first; --i)
      reel.prepend(p.makeLine(i));
    for (let i = (reel.lastElementChild?.cueIndex ?? first - 1) + 1; i <= last; ++i)
      reel.append(p.makeLine(i));
    p.first = first;
    p.last = last;
    for (const line of reel.children) {
      line.classList.toggle('is-current', line.cueIndex === this.cue);
      line.classList.toggle('is-before', line.cueIndex < this.cue);
    }
    p.paintReading();
    const above = Math.min(2, p.lines.length);
    const guide = above * this.pitch;
    reel.style.top = first * this.pitch + 'px';
    p.mover.style.transitionDuration = duration + 'ms';
    p.mover.style.transform = 'translateY(' + (-top * this.pitch) + 'px)';
    p.marker.style.top = guide + 'px';
    p.fullPos.textContent = p.lines.length ? (this.cue + 1) + ' / ' + p.lines.length : '0 / 0';
    this.metrics = {firstVisible: top, visibleCue: this.cue, rowHeight: this.pitch,
      guideY: guide, rowsAboveGuide: above, fontSize: this.fontSize, viewportHeight: this.height};
    if (distance && p.playing && p.options.mode === 'speech')
      p.onVisual?.('turn',this.turnSeq,this.cue,duration);
    // If several confirmed rows arrive together, show each in sequence.
    // Never send intermediate seeks or advance on a timer without a target.
    // The first two cues share the same physical top. When separate audio
    // acknowledgements arrive together, give the second cue its own frame.
    const dwell = turn && distance === 1 && top === previousTop &&
      p.playing && p.options.mode === 'speech' ? 34 : 0;
    this.nextAt = performance.now() + Math.max(duration, dwell);
    if (this.cue !== this.target)
      this.timer = setTimeout(() => this.advance(p, true), Math.max(16, duration));
  }
}
