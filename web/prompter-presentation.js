import { Prompter as FrozenPrompter } from './prompter.js';
export * from './prompter.js';

const PROTOCOL = 'resume_presentation_v0438';
const ACTIONS = new Set(['base', 'grant', 'hold', 'base_caught_up', 'epoch_reset', 'fallback_epoch_reset']);
const epochParts = value => {
  const match = /^(.*):(\d+):(\d+)$/u.exec(value || '');
  if (!match) return null;
  const seek = Number(match[2]), rebase = Number(match[3]);
  return Number.isSafeInteger(seek) && Number.isSafeInteger(rebase)
    ? {session: match[1], seek, rebase} : null;
};

/** A guide-only adapter. Reading colors always use frozen followProgress. */
export class Prompter extends FrozenPrompter {
  setScript(...args) {
    this.presentationState = null;
    return super.setScript(...args);
  }

  setPlaying(value) {
    if (value && !this.playing) this.presentationState = null;
    return super.setPlaying(value);
  }

  seek(index, smooth = true, preserveReading = false) {
    if (!preserveReading) this.presentationState = null;
    return super.seek(index, smooth, preserveReading);
  }

  followPresentation(index, frame) {
    if (this.options.mode !== 'speech' || !this.playing ||
        !Number.isInteger(index) || index < 0 || index >= this.lines.length ||
        !frame || frame.protocol !== PROTOCOL || frame.authorized !== true ||
        frame.visible_index !== index || frame.line_count !== this.lines.length ||
        frame.layout_key !== JSON.stringify(this.lines) ||
        !ACTIONS.has(frame.action) || !Number.isSafeInteger(frame.seq) || frame.seq < 0 ||
        !Number.isSafeInteger(frame.cursor) || frame.cursor < 0 ||
        !Number.isInteger(frame.base_line_index) || frame.base_line_index < 0 ||
        frame.base_line_index >= this.lines.length ||
        typeof frame.epoch !== 'string' || frame.epoch !== frame.progress?.epoch ||
        frame.cursor !== frame.progress?.cursor) return false;
    const parts = epochParts(frame.epoch);
    if (!parts || parts.session !== frame.session_id || parts.seek !== frame.seek_count) return false;
    const resetAction = frame.action === 'epoch_reset' || frame.action === 'fallback_epoch_reset';
    if (resetAction && frame.action === 'fallback_epoch_reset' &&
        frame.source !== 'validated_reading_epoch_revoke') return false;
    let old = this.presentationState;
    if (old && epochParts(old.epoch)?.session !== parts.session) {
      if (this.readingProgress || frame.action !== 'base' ||
          frame.progress.reset !== true || index < this.index) return false;
      old = null;
    }
    if (old && (frame.seq < old.seq ||
        (frame.epoch === old.epoch && frame.seq <= old.seq))) return false;
    if (index < this.index && (!resetAction ||
        frame.reset !== true || frame.progress.reset !== true ||
        !this.readingProgress || this.readingProgress.epoch === frame.epoch)) return false;
    if (frame.action === 'grant' && index !== this.index + 1) return false;
    if (frame.action === 'hold' && index !== this.index) return false;
    if (frame.action === 'base_caught_up' && (index !== this.index || frame.base_line_index !== index)) return false;
    if (frame.action === 'base' && (frame.reset || frame.base_line_index !== index || index < this.index)) return false;
    if (resetAction && (!frame.reset ||
        frame.progress.reset !== true || frame.base_line_index !== index ||
        (this.readingProgress && this.readingProgress.epoch === frame.epoch))) return false;
    if (resetAction && this.readingProgress) {
      const before = epochParts(this.readingProgress.epoch);
      if (!before || before.session !== parts.session || parts.seek < before.seek ||
          (parts.seek === before.seek && parts.rebase <= before.rebase)) return false;
    }
    this.presentationState = {epoch: frame.epoch, seq: frame.seq, index};
    if (index === this.index) return false;
    this.phase = 0;
    // No progress frame is assigned here. super.seek(..., true) keeps the
    // accepted reading frame and does not increase the manual-seek revision.
    super.seek(index, true, true);
    return true;
  }
}
