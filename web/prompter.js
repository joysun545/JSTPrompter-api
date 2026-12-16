import {displayLetters, layoutDisplayRows, validateUnconfirmedNumbers} from './row-layout.js';
// The reading cursor belongs to the browser. Every display uses the same cue index.
const DEFAULTS = {
  mode: 'auto', fontSize: 32, opacity: 58, lineHeight: 1.55, speed: 230,
  color: '#ffffff', guide: true, mirror: false, loop: false
};
const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
const colorPattern = /^#[0-9a-f]{6}$/i;
// Raw line strings remain lossless for ASR offsets. Render retained Unicode
// separators as one blank so one logical row never creates a hidden extra line.
const renderedRow = value => String(value || '').replace(/[\r\n\u2028\u2029]/gu,' ');
const stops = /[，。！？；!?;]/u;
const closers = /[”’」』】）)\]"']/u;

// Keep punctuation with the spoken phrase, including closing quotation marks.
export function splitAlignmentCues(text) {
  const cues = [];
  const emit = value => {
    const rest = Array.from(value.trim());
    let start = 0;
    while (rest.length - start > 34) {
      const head = rest.slice(start, start + 34);
      let cut = head.length;
      for (let i = head.length - 1; i >= 14; i--) {
        if (/[、\s，,：:]/u.test(head[i])) { cut = i + 1; break; }
      }
      const line = head.slice(0, cut).join('').trim();
      if (line) cues.push(line);
      start += cut;
    }
    const line = rest.slice(start).join('').trim();
    if (line) cues.push(line);
  };
  for (const paragraph of String(text ?? '').split(/\r\n|[\r\n]/u)) {
    const chars = Array.from(paragraph);
    let buf = '';
    for (let i = 0; i < chars.length; i++) {
      const ch = chars[i];
      buf += ch;
      const comma = ch === ',' && !(/\d/.test(chars[i - 1] || '') && /\d/.test(chars[i + 1] || ''));
      const period = ch === '.' && (!chars[i + 1] || /\s/.test(chars[i + 1]));
      if (!stops.test(ch) && !comma && !period) continue;
      while (i + 1 < chars.length && (closers.test(chars[i+1]) || stops.test(chars[i+1]))) buf += chars[++i];
      emit(buf);
      buf = '';
    }
    emit(buf);
  }
  return cues;
}


// Keep the accepted semantic phrases intact; display-only punctuation and
// width boundaries are calculated over their exact concatenated raw text.
const DISPLAY_ROW_LETTERS = 10;
const semanticLetters = value => Array.from(value).filter(char => /[\p{L}\p{N}]/u.test(char.normalize('NFKC'))).length;
function alignmentDocument(text) {
  const lines = [], paragraphEnds = [];
  let pending = '', offset = 0;
  for (const paragraph of String(text ?? '').split(/\r\n|[\r\n]/u)) {
    for (const phrase of splitAlignmentCues(paragraph)) {
      offset += Array.from(phrase).length;
      if (!semanticLetters(phrase)) {
        if (lines.length) lines[lines.length - 1] += phrase;
        else pending += phrase;
      } else { lines.push(pending + phrase); pending = ''; }
    }
    paragraphEnds.push(offset);
  }
  const length = Array.from(lines.join('')).length;
  return {lines, paragraphEnds: paragraphEnds.filter(value => value > 0 && value < length)};
}

export function splitCues(text, options = {}) {
  const doc = alignmentDocument(text);
  return layoutDisplayRows(doc.lines, {...options, hardBreakOffsets: doc.paragraphEnds}).lines;
}

function make(tag, className, label) {
  const el = document.createElement(tag);
  el.className = className;
  if (label) el.textContent = label;
  return el;
}

export class Prompter {
  constructor(host, {onChange = () => {}, onMessage = () => {}, onToggle = null, onRecord = null, fullscreenTarget = null, rowView = null} = {}) {
    this.host = host;
    this.rowView = rowView;
    this.fullscreenTarget = fullscreenTarget || host;
    this.onRecord = onRecord || (() => {});
    this.onChange = onChange;
    this.onMessage = onMessage;
    this.userToggle = onToggle || (() => this.toggle());
    this.options = {...DEFAULTS};
    this.lines = [];
    this.alignmentLines = [];
    this.paragraphEnds = [];
    this.rawStarts = [];
    this.layoutRevision = 0;
    this.documentRevision = 0;
    this.layoutLocks = new Set();
    this.recordingLayoutLease = null;
    this.layoutPending = false;
    this.layoutMeta = {maxChars: DISPLAY_ROW_LETTERS, width: null, effectiveFontSize: this.options.fontSize,
      frozen: false, pending: false, revision: 0};
    this.layoutKey = '';
    this.measureCache = new Map();
    this.layoutDirty = true;
    this.maxWidthCache = new Map();
    this.reflowing = false;
    this.index = 0;
    this.guideRawAnchor = 0;
    this.title = '';
    this.playing = false;
    this.finished = false;
    this.phase = 0;
    this.started = 0;
    this.frame = 0;
    this.timer = 0;
    this.readingProgress = null;
    this.seekRevision = 0;
    this.host.classList.add('js-prompt-host');
    this.screen = make('div','js-prompt-screen');
    this.window = make('div','js-prompt-window');
    this.mover = make('div','js-prompt-mover');
    this.reel = make('div','js-prompt-reel');
    this.marker = make('div','js-prompt-marker');
    this.marker.setAttribute('aria-hidden','true');
    this.empty = make('div','js-prompt-empty','请选择或新建一份台词');
    this.mover.append(this.reel);
    this.window.append(this.mover, this.marker);
    this.fullbar = make('div','js-prompt-fullbar');
    this.fullbar.setAttribute('aria-label','全屏提词控制');
    this.fullTitle = make('span','js-prompt-fulltitle');
    this.fullPos = make('span','js-prompt-fullpos');
    this.fullbar.append(this.fullTitle,this.fullPos);
    const addButton = (label,fn) => {
      const btn = make('button','js-prompt-button',label);
      btn.type = 'button';
      btn.addEventListener('click',fn);
      this.fullbar.append(btn);
      return btn;
    };
    addButton('上一行',() => this.step(-1));
    this.playButton = addButton('开始',() => this.userToggle());
    addButton('下一行',() => this.step(1));
    this.recordButton = addButton('开始录制',() => this.onRecord());
    addButton('退出全屏',() => this.toggleFullscreen().catch(err => this.onMessage(err.message)));
    this.measureLine = make('div','js-prompt-line is-current');
    this.measureLine.setAttribute('aria-hidden','true');
    Object.assign(this.measureLine.style, {position:'fixed', left:'-100000px', top:'0',
      visibility:'hidden', pointerEvents:'none', width:'max-content', margin:'0', padding:'0',
      whiteSpace:'pre', overflowWrap:'normal'});
    this.repairNote=make('span','repair-note');
    this.repairNote.setAttribute('role','status');
    this.repairNote.setAttribute('aria-live','polite');
    this.repairNote.hidden=true;
    this.screen.append(this.window,this.empty,this.fullbar,this.measureLine,this.repairNote);
    this.reel.addEventListener('pointerdown',event=>{
      this.repairDown=this.repairEnabled && event.isPrimary!==false
        ? {line:event.target.closest?.('.js-prompt-line'),x:event.clientX,y:event.clientY,at:performance.now()} : null;
    });
    this.reel.addEventListener('pointercancel',()=>{this.repairDown=null;});
    this.reel.addEventListener('click',event=>this.tapRepair(event));
    this.host.replaceChildren(this.screen);
    this.resize = new ResizeObserver(() => this.refreshLayout());
    this.resize.observe(this.window);
    this.handleFullscreen = () => { this.refreshLayout(); this.emit(); };
    this.handleKey = e => {
      if (!this.isFullscreen() || e.ctrlKey || e.altKey || e.metaKey) return;
      if (this.pageFull && e.key === 'Escape') {
        e.preventDefault();
        this.setPageFull(false);
        return;
      }
      if (e.key === ' ' && e.target.tagName === 'BUTTON') return;
      const actions = {' ':() => this.userToggle(), ArrowLeft:() => this.step(-1), ArrowUp:() => this.step(-1),
        ArrowRight:() => this.step(1), ArrowDown:() => this.step(1), Home:() => this.reset()};
      if (!actions[e.key]) return;
      e.preventDefault();
      e.stopPropagation();
      actions[e.key]();
    };
    document.addEventListener('fullscreenchange',this.handleFullscreen);
    document.addEventListener('keydown',this.handleKey,true);
    this.handleFonts = () => { this.measureCache.clear(); this.maxWidthCache.clear(); this.layoutKey = ''; this.refreshLayout(); };
    document.fonts?.addEventListener?.('loadingdone',this.handleFonts);
    this.render();
  }

  setRecordingState(state = {}) {
    const locked = Boolean(state.recording || state.saving);
    if (locked && !this.recordingLayoutLease) this.recordingLayoutLease = this.acquireLayout('recording');
    if (!locked && this.recordingLayoutLease) {
      const lease = this.recordingLayoutLease; this.recordingLayoutLease = null; this.releaseLayout(lease);
    }
    this.recordingState = state;
    this.paintControls();
  }

  snapshot() {
    return {lines:this.lines, alignmentLines:this.alignmentLines, index:this.index, title:this.title, mode:this.options.mode,
      options:{...this.options}, playing:this.playing,
      fullscreen:this.isFullscreen(), finished:this.finished,
      seekRevision:this.seekRevision, displayMaxChars:DISPLAY_ROW_LETTERS,
      layout:{...this.layoutMeta, ...(this.rowView?.metrics ? {rowViewport:{...this.rowView.metrics}} : {}),
        guideRawAnchor:this.guideRawAnchor, frozen:this.layoutLocks.size > 0, pending:this.layoutPending,
        lockReasons:Array.from(this.layoutLocks, lease => lease.reason)},
      readingProgress:this.readingProgress ? {...this.readingProgress} : null};
  }

  setScript(text, title = '') {
    this.halt();
    this.title = String(title || '');
    const doc = alignmentDocument(text);
    this.documentRevision++;
    this.layoutDirty = true;
    this.maxWidthCache.clear();
    this.alignmentLines = doc.lines;
    this.paragraphEnds = doc.paragraphEnds;
    this.lines = layoutDisplayRows(this.alignmentLines, {hardBreakOffsets:this.paragraphEnds}).lines;
    this.rawStarts = this.lineStarts(this.lines);
    this.layoutKey = '';
    this.index = 0;
    this.guideRawAnchor = 0;
    this.finished = false;
    this.phase = 0;
    this.readingProgress = null;
    this.render();
    this.emit();
  }

  lineStarts(lines = this.lines) {
    let offset = 0;
    return lines.map(line => { const start = offset; offset += Array.from(line).length; return start; });
  }

  rowAtRaw(offset, starts = this.rawStarts, lines = this.lines) {
    let lo = 0, hi = starts.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (starts[mid] <= offset) lo = mid + 1; else hi = mid; }
    return clamp(lo - 1, 0, Math.max(0, lines.length - 1));
  }

  acquireLayout(reason = 'speech') {
    if (!this.layoutLocks.size) this.refreshLayout();
    const lease = {reason};
    this.layoutLocks.add(lease);
    this.layoutMeta = {...this.layoutMeta, frozen:true};
    return lease;
  }

  releaseLayout(lease) {
    if (!lease || !this.layoutLocks.delete(lease)) return;
    if (!this.layoutLocks.size) this.refreshLayout();
  }

  measureGeometry() {
    if (!this.measureLine || typeof getComputedStyle !== 'function') return null;
    this.screen.style.removeProperty('--prompt-effective-size');
    const font = getComputedStyle(this.measureLine), reel = getComputedStyle(this.reel);
    const width = Math.floor((this.reel.clientWidth || this.window.clientWidth || 0) -
      (parseFloat(reel.paddingLeft) || 0) - (parseFloat(reel.paddingRight) || 0) - 2);
    if (!(width > 0)) return null; // A hidden workspace must not force one-letter rows.
    const size = parseFloat(font.fontSize) || this.options.fontSize;
    const profile = this.measureProfile(font);
    return {width, size, profile};
  }

  measureProfile(style = getComputedStyle(this.measureLine)) {
    return {key:[style.fontSize,style.fontFamily,style.fontWeight,style.letterSpacing].join('|'),
      family:style.fontFamily, weight:style.fontWeight, spacing:style.letterSpacing};
  }

  measuredText(value, fallbackSize, profile = this.measureProfile()) {
    const cacheKey = profile.key + '\u0000' + value;
    if (this.measureCache.has(cacheKey)) return this.measureCache.get(cacheKey);
    this.measureLine.textContent = renderedRow(value);
    let width = this.measureLine.getBoundingClientRect().width;
    if (!(width > 0) && value) width = Array.from(value).length * fallbackSize;
    if (this.measureCache.size > 4096) this.measureCache.delete(this.measureCache.keys().next().value);
    this.measureCache.set(cacheKey, width);
    return width;
  }

  maxRowWidth(profile, size) {
    const cached = this.maxWidthCache.get(profile.key);
    if (cached?.lines === this.lines) return cached.width;
    let width = 0;
    for (const line of this.lines) width = Math.max(width,this.measuredText(line,size,profile));
    if (this.maxWidthCache.size > 4) this.maxWidthCache.delete(this.maxWidthCache.keys().next().value);
    this.maxWidthCache.set(profile.key,{lines:this.lines,width});
    return width;
  }

  refreshLayout() {
    if (this.reflowing) return;
    this.layoutDirty = true;
    const oldLines = this.lines;
    const oldLayout = this.layoutMeta;
    this.render(false);
    if (oldLines !== this.lines || oldLayout.width !== this.layoutMeta.width ||
        oldLayout.effectiveFontSize !== this.layoutMeta.effectiveFontSize ||
        oldLayout.frozen !== this.layoutMeta.frozen || oldLayout.pending !== this.layoutMeta.pending) this.emit();
  }

  updateResponsiveLayout() {
    const geometry = this.measureGeometry();
    if (!geometry) return;
    const {width, size, profile} = geometry;
    const compactRows = this.rowView?.enabled === true;
    const key = [width, profile.key, this.documentRevision, compactRows].join('|');
    const locked = this.layoutLocks.size > 0;
    if (!locked && key !== this.layoutKey) {
      const oldStarts = this.rawStarts, oldLines = this.lines;
      if (this.playing && this.options.mode === 'auto') this.pauseClock();
      const oldLength = Array.from(oldLines[this.index] || '').length;
      const anchor = this.options.mode === 'auto' ? (oldStarts[this.index] || 0) + Math.min(oldLength, oldLength * this.phase) :
        (Number.isFinite(this.guideRawAnchor) ? this.guideRawAnchor : (oldStarts[this.index] || 0));
      this.guideRawAnchor = anchor;
      const reading = this.readingProgress;
      const readRaw = reading ? (oldStarts[reading.line_index] || 0) + reading.raw_char_count : null;
      const layout = compactRows && this.rowView.layoutRows ? this.rowView.layoutRows : layoutDisplayRows;
      const result = layout(this.alignmentLines, {maxChars:DISPLAY_ROW_LETTERS,
        maxWidth:width, measureText:value => this.measuredText(value, size, profile), hardBreakOffsets:this.paragraphEnds});
      const changed = result.lines.length !== oldLines.length || result.lines.some((line,i) => line !== oldLines[i]);
      if (changed) {
        this.lines = result.lines;
        this.rawStarts = result.rawStarts;
        this.index = this.rowAtRaw(anchor);
        const length = Array.from(this.lines[this.index] || '').length;
        if (this.options.mode === 'auto') this.phase = length ? clamp((anchor-(this.rawStarts[this.index] || 0))/length,0,1) : 0;
        if (reading && readRaw !== null && this.lines.length) {
          const row = this.rowAtRaw(readRaw);
          this.readingProgress = {...reading, line_index:row,
            raw_char_count:clamp(readRaw-this.rawStarts[row],0,Array.from(this.lines[row]).length),
            raw_line_length:Array.from(this.lines[row]).length};
          // Releasing a recording lock may reflow an already stopped script.
          // Remap the immutable gaps with the same raw anchor as the color.
          if (reading.unconfirmed_numbers) {
            this.readingProgress.unconfirmed_numbers = Object.freeze(reading.unconfirmed_numbers.map(item => {
              const raw = oldStarts[item.line_index] + item.start;
              const line_index = this.rowAtRaw(raw), start = raw-this.rawStarts[line_index];
              return Object.freeze({line_index,start,end:start+item.end-item.start});
            }));
          }
        }
        this.layoutRevision++;
      }
      this.layoutKey = key;
      this.layoutPending = false;
      this.layoutMeta = {...this.layoutMeta, layoutWidth:width, rebalanceEvents:result.rebalanceEvents,
        observedMaxChars:Math.max(0,...result.lines.map(displayLetters)), revision:this.layoutRevision};
      if (this.playing && this.options.mode === 'auto') this.runClock();
    } else if (locked) this.layoutPending = key !== this.layoutKey;
    if (!locked) this.layoutPending = false;
    // During ASR/recording the exact row array remains pinned. Font fitting
    // keeps every pinned row on one physical line, so no stale server row map
    // or geometry-only seek is introduced by a phone rotation/fullscreen.
    let effective = size;
    let maxWidth = this.maxRowWidth(profile,size);
    if (maxWidth > width) {
      effective = Math.max(.1, size * width / maxWidth);
      this.screen.style.setProperty('--prompt-effective-size', effective + 'px');
      maxWidth = this.maxRowWidth(this.measureProfile(),effective);
      if (maxWidth > width + .1) {
        effective *= width / maxWidth;
        this.screen.style.setProperty('--prompt-effective-size', effective + 'px');
      }
    }
    this.layoutMeta = {...this.layoutMeta, maxChars:DISPLAY_ROW_LETTERS, width,
      requestedFontSize:this.options.fontSize, baseFontSize:size, effectiveFontSize:effective,
      frozen:locked, pending:this.layoutPending, revision:this.layoutRevision};
    this.layoutDirty = false;
  }

  setOptions(patch = {}) {
    const next = {...this.options};
    for (const [key, min, max] of [['fontSize',12,140],['opacity',0,100],['speed',30,800],['lineHeight',1,3]]) {
      if (patch[key] !== undefined && Number.isFinite(Number(patch[key]))) next[key] = clamp(Number(patch[key]),min,max);
    }
    if (colorPattern.test(patch.color)) next.color = patch.color;
    for (const key of ['guide','mirror','loop']) {
      if (typeof patch[key] === 'boolean') next[key] = patch[key];
    }
    if (['manual','speech','auto'].includes(patch.mode)) next.mode = patch.mode;
    if (Object.keys(next).every(key => next[key] === this.options[key])) return;
    if (next.fontSize !== this.options.fontSize) this.layoutDirty = true;
    const modeChanged = next.mode !== this.options.mode;
    if (modeChanged) { this.halt(); this.phase = 0; this.readingProgress = null; }
    else if (this.playing && next.speed !== this.options.speed) this.pauseClock();
    this.options = next;
    if (this.playing && this.options.mode === 'auto') this.runClock();
    this.render();
    this.emit();
  }

  setPlaying(value) {
    const want = Boolean(value) && this.lines.length > 0;
    if (want === this.playing) return;
    if (want && this.finished) { this.index = 0; this.guideRawAnchor = 0; this.phase = 0; this.finished = false; }
    if (want) {
      if (this.options.mode === 'speech') this.readingProgress = null;
      this.playing = true;
      if (this.options.mode === 'auto') this.runClock();
    } else this.halt();
    this.render();
    this.emit();
  }

  toggle() { this.setPlaying(!this.playing); }
  reset() { this.halt(); this.seek(0); }

  seek(index, smooth = true, preserveReading = false) {
    if (!Number.isFinite(Number(index))) return;
    this.index = clamp(Math.trunc(index),0,Math.max(0,this.lines.length - 1));
    this.guideRawAnchor = this.rawStarts[this.index] || 0;
    this.phase = 0;
    this.finished = false;
    if (!preserveReading) { this.setRepair(false); this.cancelPaint(); this.readingProgress = null; this.seekRevision++; }
    this.cancelClock();
    if (this.playing && this.options.mode === 'auto') this.runClock();
    this.render(smooth, preserveReading);
    this.emit();
  }

  step(amount) {
    if (!this.lines.length) return;
    const next = this.index + Math.trunc(amount);
    if (this.options.loop) this.seek((next % this.lines.length + this.lines.length) % this.lines.length);
    else this.seek(next);
  }

  follow(index) {
    // Stable snap mode: hold the current cue in place until the matcher
    // confirms the next cue, then move directly to its guide-line position.
    if (this.options.mode === 'speech' && this.playing && Number.isInteger(index) && index >= this.index && index < this.lines.length && index !== this.index) {
      this.phase = 0;
      this.seek(index, true, true);
    }
  }

  followProgress(progress) {
    if (this.options.mode !== 'speech' || !this.playing || !progress || typeof progress !== 'object') return false;
    const {epoch,cursor,line_index:line,raw_char_count:count,raw_line_length:length,source} = progress;
    if (typeof epoch !== 'string' || !epoch || !Number.isSafeInteger(cursor) || cursor < 0 ||
        !Number.isInteger(line) || line < 0 || line >= this.lines.length ||
        !Number.isInteger(count) || !Number.isInteger(length) || count < 0 || count > length ||
        length !== Array.from(this.lines[line]).length ||
        typeof progress.advanced !== 'boolean' || typeof progress.fresh !== 'boolean' ||
        typeof progress.reset !== 'boolean' ||
        !['committed','exact_prefix','hold'].includes(source)) return false;
    const old = this.readingProgress;
    if (old?.epoch === epoch) {
      if (cursor < old.cursor || line < old.line_index ||
          (line === old.line_index && count < old.raw_char_count)) return false;
      const advances = cursor > old.cursor || line !== old.line_index || count !== old.raw_char_count;
      if (advances && (source === 'hold' || !progress.fresh || !progress.advanced)) return false;
    } else if (old && progress.reset !== true) return false;
    const numbers = validateUnconfirmedNumbers(this.lines,progress,old);
    if (!numbers) return false;
    const changed = !old || old.epoch !== epoch || old.cursor !== cursor ||
      old.line_index !== line || old.raw_char_count !== count;
    this.readingProgress = {...progress};
    if (numbers.length) this.readingProgress.unconfirmed_numbers = numbers;
    else delete this.readingProgress.unconfirmed_numbers;
    if (changed) {
      this.stageConfirmed(old);
      this.paintReading();
    }
    // Character feedback never changes the cue, emits an onChange/seek, or
    // moves the guide. Only the controller's onMatch authorizes a cue turn.
    return changed;
  }

  cancelPaint() {
    clearTimeout(this.paintTimer);
    this.paintTimer = null;
    this.paintLimit = Infinity;
  }

  // Only split already authorized evidence. The logical cursor remains
  // synchronous for the controller, seeks, layout remaps and validation.
  stageConfirmed(old) {
    this.cancelPaint();
    this.paintSeq = this.followSeq?.();
    const frame = this.readingProgress;
    if (!this.rowView?.enabled || !old || old.epoch !== frame.epoch ||
        frame.reset || !frame.fresh || frame.source === 'hold' ||
        globalThis.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches) return;
    const first = this.rawStarts[old.line_index] + old.raw_char_count;
    const end = this.rawStarts[frame.line_index] + frame.raw_char_count;
    if (end-first < 2 || end-first > 16) return;
    const stops = [];
    for (let row=old.line_index; row<=frame.line_index; row++) {
      const chars = Array.from(this.lines[row]);
      for (let i=0; i<chars.length; i++) {
        const raw = this.rawStarts[row] + i;
        if (raw < first || raw >= end || !/[\p{L}\p{N}]/u.test(chars[i])) continue;
        // Keep quantities and Latin runs atomic. Masked gaps cannot be
        // repainted by a timer, even when a new response interleaves.
        if (/[\p{N}零一二三四五六七八九十百千万亿两〇]/u.test(chars[i]) ||
            frame.unconfirmed_spans?.some(([a,b])=>a<=raw && raw<b) ||
            frame.unconfirmed_numbers?.some(x=>x.line_index===row && x.start<=i && i<x.end)) return;
        if (raw>first && i && /[A-Za-z]/.test(chars[i-1]) && /[A-Za-z]/.test(chars[i])) continue;
        stops.push(raw);
      }
    }
    if (stops.length < 2) return;
    const start = performance.now(), step = Math.min(46, 132/(stops.length-1));
    const advance = () => {
      const n = 1 + Math.floor((performance.now()-start)/step);
      if (n >= stops.length || !this.rowView?.enabled) this.cancelPaint();
      else {
        this.paintLimit = stops[n];
        this.paintTimer = setTimeout(advance, Math.max(1,Math.ceil(start+n*step-performance.now())));
      }
      this.paintReading();
    };
    this.paintLimit = stops[1];
    this.paintTimer = setTimeout(advance, Math.ceil(step));
  }

  paintReading() {
    if (!this.rowView?.enabled && this.paintTimer != null) this.cancelPaint();
    const progress = this.options.mode === 'speech' ? this.readingProgress : null;
    const trace = this.onVisual && this.rowView?.enabled && progress && this.playing;
    let last = -1, newLetters = 0;
    const comparable = trace && !progress.reset && this.tracedEpoch === progress.epoch;
    for (const line of this.reel.children) {
      const row = line.cueIndex;
      const count = progress ? (row < progress.line_index ? line.children.length :
        row === progress.line_index ? progress.raw_char_count : 0) : 0;
      const skipped = progress?.unconfirmed_numbers?.filter(item => item.line_index === row);
      for (let i = 0; i < line.children.length; i++) {
        const character = line.children[i];
        const gap = progress?.unconfirmed_spans?.some(([a,b]) => {
          const raw = this.rawStarts[row] + i;
          return raw >= a && raw < b;
        });
        const raw = this.rawStarts[row]+i;
        const read = i < count && raw < (this.paintLimit ?? Infinity) && !gap &&
          !skipped?.some(item => i >= item.start && i < item.end);
        character.classList.toggle('is-read',read);
        if (trace && read) {
          last = raw;
          if (comparable && raw >= this.tracedEnd && /[\p{L}\p{N}]/u.test(character.textContent)) newLetters++;
        }
        // Read evidence has one color. No unspoken character is highlighted.
      }
    }
    // A DOM write timestamp, not a claim about actual screen rasterization.
    if (trace && (this.tracedEnd !== last+1 || this.tracedEpoch !== progress.epoch)) {
      this.tracedEpoch = progress.epoch;
      this.tracedEnd = last+1;
      this.onVisual('paint', this.paintSeq, this.tracedEnd, progress.cursor, newLetters);
    } else if (!trace) this.tracedEpoch = null;
  }

  duration(index = this.index) {
    const cue = this.lines[index] || '';
    const count = (cue.match(/[\p{L}\p{N}]/gu) || []).length;
    return Math.max(400, Math.max(1,count) * 60000 / this.options.speed);
  }

  cancelClock() {
    cancelAnimationFrame(this.frame);
    clearTimeout(this.timer);
    this.frame = 0;
    this.timer = 0;
    this.started = 0;
  }

  pauseClock() {
    if (this.started) this.phase = clamp((performance.now() - this.started) / this.duration(),0,1);
    if (this.options.mode === 'auto') this.guideRawAnchor = (this.rawStarts[this.index] || 0) + Array.from(this.lines[this.index] || '').length * this.phase;
    this.cancelClock();
  }

  setRepair(active,repeat=false) {
    active=Boolean(active && this.rowView?.enabled && this.playing && this.options.mode==='speech');
    if(!this.repairNote)return;
    if(active===Boolean(this.repairEnabled)) {
      if(active && repeat)this.repairNote.textContent='正在重读，点行回读';
      return;
    }
    this.repairEnabled=active;
    this.repairDown=null;
    this.screen.classList.toggle('follow-repair',active);
    this.host?.closest?.('#promptBox')?.classList.toggle('repair-targets',active);
    this.repairNote.hidden=!active;
    this.repairNote.textContent=active?'跟读定位中，点行接读':'';
  }

  tapRepair(event) {
    const down=this.repairDown;
    this.repairDown=null;
    if(!this.repairEnabled || !this.rowView?.enabled || !this.playing ||
       this.options.mode!=='speech' || event.detail>1 || event.defaultPrevented)return;
    const line=event.target.closest?.('.js-prompt-line');
    if(!line || line.parentElement!==this.reel || !Number.isInteger(line.cueIndex) ||
       line.cueIndex<0 || line.cueIndex>=this.lines.length)return;
    if((event.detail>0 && !down && globalThis.PointerEvent) ||
       (down && (down.line!==line || performance.now()-down.at>650 ||
        Math.hypot(event.clientX-down.x,event.clientY-down.y)>12)))return;
    this.setRepair(false);
    this.seek(line.cueIndex,false);
  }

  halt() {
    this.setRepair(false);
    this.cancelPaint();
    this.pauseClock();
    this.playing = false;
  }

  runClock() {
    if (this.timer || !this.playing || this.options.mode !== 'auto' || !this.lines.length) return;
    this.started = performance.now() - this.phase * this.duration();
    const advance = () => {
      this.timer = 0;
      if (!this.playing || this.options.mode !== 'auto') return;
      let elapsed = performance.now() - this.started;
      let duration = this.duration();
      // A browser in the background can wake up late, especially during a recording.
      while (elapsed + 1 >= duration) {
        elapsed = Math.max(0,elapsed - duration);
        if (this.index + 1 < this.lines.length) this.index++;
        else if (this.options.loop) this.index = 0;
        else {
          this.halt();
          this.finished = true;
          this.phase = 0;
          this.render();
          this.emit();
          return;
        }
        duration = this.duration();
        // A late phone timer must not consume a whole paragraph on wake-up.
        if (this.rowView?.enabled) {
          if (elapsed + 1 >= duration) elapsed = 0;
          break;
        }
      }
      this.phase = Math.min(1,elapsed / duration);
      this.started = performance.now() - elapsed;
      this.render(Boolean(this.rowView?.enabled));
      this.emit();
      this.timer = setTimeout(advance,Math.max(8,duration - elapsed));
    };
    const animate = () => {
      if (!this.playing || this.options.mode !== 'auto') return;
      this.phase = clamp((performance.now() - this.started) / this.duration(),0,1);
      if (!this.rowView?.enabled) this.layout(false);
      this.frame = requestAnimationFrame(animate);
    };
    this.timer = setTimeout(advance,Math.max(8,this.duration() * (1 - this.phase)));
    this.frame = requestAnimationFrame(animate);
  }

  makeLine(index) {
    const line = make('div','js-prompt-line');
    line.cueIndex = index;
    for (const character of Array.from(this.lines[index]))
      line.append(make('span','js-prompt-char',renderedRow(character)));
    return line;
  }

  render(smooth = false, follow = false) {
    const opt = this.options;
    this.screen.style.setProperty('--prompt-size',opt.fontSize + 'px');
    this.screen.style.setProperty('--prompt-alpha',String(opt.opacity / 100));
    this.screen.style.setProperty('--prompt-leading',String(opt.lineHeight));
    this.screen.style.setProperty('--prompt-color',opt.color);
    this.reflowing = true;
    try { if (this.layoutDirty) this.updateResponsiveLayout(); } finally { this.reflowing = false; }
    this.reel.classList.toggle('is-mirrored',opt.mirror);
    this.marker.hidden = !opt.guide || !this.lines.length;
    this.empty.hidden = !!this.lines.length;
    this.fullPos.textContent = this.lines.length ? `${this.index + 1} / ${this.lines.length}` : '0 / 0';
    this.paintControls();
    this.fullTitle.textContent = this.title;
    if (this.rowView?.enabled) {
      this.rowView.render(this, smooth, follow);
      return;
    }
    this.rowView?.detach(this);
    // Rebuild only a small window around the cursor for long scripts.
    const first = Math.max(0,this.index - 3);
    const last = Math.min(this.lines.length - 1,this.index + 5);
    // Keep an existing bounded window while it still contains the reading
    // neighborhood. This preserves nodes and measured geometry for a short
    // cue transition; a true virtual-window rebuild still snaps safely.
    const windowMissing = this.first === undefined || this.last === undefined ||
      this.index < this.first || this.index > this.last ||
      (this.index > 0 && this.index - 1 < this.first) ||
      (this.index + 2 < this.lines.length && this.index + 2 > this.last);
    if (this.renderedLines !== this.lines || windowMissing) {
      this.renderedLines = this.lines;
      this.first = first;
      this.last = last;
      this.reel.replaceChildren();
      for (let i = first; i <= last; i++) this.reel.append(this.makeLine(i));
      smooth = false;
    }
    Array.from(this.reel.children).forEach((el,i) => {
      el.classList.toggle('is-current',this.first + i === this.index);
      el.classList.toggle('is-before',this.first + i < this.index);
    });
    this.paintReading();
    this.layout(smooth);
  }

  layout(smooth) {
    const current = this.reel.children[this.index - this.first];
    if (!current) return;
    const next = current.nextElementSibling;
    const center = current.offsetTop + current.offsetHeight / 2;
    const nextCenter = next ? next.offsetTop + next.offsetHeight / 2 : center;
    const offset = center + (nextCenter - center) * (this.options.mode === 'auto' ? this.phase : 0);
    this.marker.style.top = `calc(40% + ${Math.min(current.offsetHeight / 2, this.window.clientHeight * .28)}px)`;
    this.mover.style.transitionDuration = smooth && !(this.playing && this.options.mode === 'auto') ? '180ms' : '0ms';
    this.mover.style.transform = `translateY(${this.window.clientHeight * 0.40 - offset}px)`;
  }

  emit() {
    this.onChange(this.snapshot());
  }

  setFullscreenControls(controls) {
    this.transport = controls;
    this.paintControls();
  }

  paintControls() {
    const recording = Boolean(this.recordingState?.recording);
    const controls = this.transport;
    this.recordButton.textContent = controls?.record || (recording ? '停止录制' : '开始录制');
    this.recordButton.disabled = Boolean(this.recordingState?.saving || controls?.recordDisabled);
    this.recordButton.classList.toggle('is-recording', recording);
    this.playButton.textContent = controls?.play || (this.playing ? '暂停' : '开始');
    this.playButton.disabled = Boolean(controls?.playDisabled);
  }

  isFullscreen() {
    return Boolean(this.pageFull || document.fullscreenElement === this.fullscreenTarget);
  }

  // An in-page fallback also works on phones that can only fullscreen a
  // video element. Keep the whole stage mounted so media and row locks survive.
  setPageFull(value) {
    const stage = this.fullscreenTarget;
    this.pageFull = value;
    stage.classList.toggle('page-full', value);
    if (value) {
      this.previousFocus = document.activeElement;
      this.inertSiblings = [];
      for (let node = stage; node && node !== document.body; node = node.parentElement) {
        for (const sibling of node.parentElement.children) {
          if (sibling !== node && !sibling.inert && sibling.id !== 'toast') {
            this.inertSiblings.push(sibling);
            sibling.inert = true;
          }
        }
      }
      this.playButton.focus({preventScroll:true});
    } else {
      for (const el of this.inertSiblings) el.inert = false;
      this.inertSiblings = [];
      this.previousFocus?.focus?.({preventScroll:true});
    }
    document.dispatchEvent(new Event('pagefullchange'));
    this.handleFullscreen();
  }

  async toggleFullscreen() {
    if (this.fullscreenPending) return;
    this.fullscreenPending = true;
    try {
      if (this.pageFull) return this.setPageFull(false);
      if (document.fullscreenElement === this.fullscreenTarget) return await document.exitFullscreen();
      if (this.fullscreenTarget?.requestFullscreen && document.fullscreenEnabled !== false) {
        try { return await this.fullscreenTarget.requestFullscreen(); }
        catch { /* Native stage fullscreen unavailable, use the current viewport. */ }
      }
      if (this.fullscreenTarget?.isConnected && this.fullscreenTarget.clientWidth) this.setPageFull(true);
    } finally {
      this.fullscreenPending = false;
    }
  }

  dispose() {
    if (this.pageFull) this.setPageFull(false);
    this.halt();
    this.rowView?.detach(this);
    this.layoutLocks.clear();
    this.resize.disconnect();
    document.fonts?.removeEventListener?.('loadingdone',this.handleFonts);
    document.removeEventListener('fullscreenchange',this.handleFullscreen);
    document.removeEventListener('keydown',this.handleKey,true);
  }
}
