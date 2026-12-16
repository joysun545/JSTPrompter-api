import { SpeechFollower as FrozenSpeechFollower } from './speech.js';

export const PRESENTATION_PROTOCOL = 'resume_presentation_v0438';
const HASH = /^[0-9a-f]{64}$/u;
const ACTIONS = new Set(['base', 'grant', 'hold', 'base_caught_up', 'epoch_reset']);
const eventKey = value => JSON.stringify(value);
const epochParts = value => {
  const match = /^(.*):(\d+):(\d+)$/u.exec(value || '');
  if (!match) return null;
  const seek = Number(match[2]), rebase = Number(match[3]);
  return match[1] && Number.isSafeInteger(seek) && Number.isSafeInteger(rebase)
    ? {session: match[1], seek, rebase} : null;
};

const COMPLETE_ROW = 'verified_next_row_v1';

// A complete row ends at the following row's cursor zero. Display only the
// row just read. The progress validator and character painting are unchanged.
function acceptsCompleteRow(value, result, previous, previousProgress, lines, samples = 9600) {
  const receipt = result.follow_recovery?.complete_row_handoff;
  const proof = receipt?.last_application;
  const h = value.handoff, identity = value.event_id, cue = result.controller;
  const before = previousProgress?.value, progress = result.reading_progress;
  if (!h || h.kind !== COMPLETE_ROW || !proof || proof.kind !== COMPLETE_ROW ||
      receipt.enabled !== true || receipt.failure !== null ||
      !Number.isSafeInteger(receipt.applied_count) || receipt.applied_count < 1 ||
      proof.proof_id !== value.proof_id || h.proof_id !== proof.proof_id ||
      eventKey(proof.event_id) !== eventKey(identity) ||
      !Array.isArray(h.prior_event_id) || h.prior_event_id.length !== 5 ||
      eventKey(h.prior_event_id) !== eventKey(proof.prior_event_id) ||
      h.prior_event_id.some((v, i) => i !== 3 && v !== identity[i]) ||
      !Number.isSafeInteger(h.prior_event_id[3]) || h.prior_event_id[3] < 0 ||
      identity[3] - h.prior_event_id[3] !== 3 ||
      proof.capture_time_sec !== result.capture_time_sec ||
      !Number.isFinite(proof.capture_time_sec) || !Number.isFinite(proof.prior_capture_time_sec) ||
      proof.prior_capture_time_sec < 0 ||
      Math.abs(proof.capture_time_sec - proof.prior_capture_time_sec - samples/16000) > 1e-6 ||
      proof.guide !== value.base_line_index || proof.read_row !== value.visible_index ||
      proof.epoch !== value.epoch || proof.layout_hash !== value.layout_hash ||
      !previous || previous.leading || previous.epoch !== value.epoch ||
      previous.seq !== result.seq - 1 || previous.visible_index !== proof.guide ||
      before?.line_index !== proof.read_row || before.cursor !== h.prefix_cursor ||
      proof.prefix_cursor !== h.prefix_cursor || progress.source !== 'committed' || progress.reset !== false ||
      progress.line_index !== proof.read_row + 1 || progress.raw_char_count !== 0 ||
      proof.reading_cursor !== value.cursor || h.boundary !== value.cursor ||
      proof.boundary !== h.boundary || !Number.isSafeInteger(proof.start) || proof.start < 0 ||
      proof.support !== h.boundary - proof.start || proof.support < 5 || proof.support > 7 ||
      h.prefix_cursor - proof.start < 4 || before.raw_char_count !== h.prefix_cursor - proof.start ||
      !Number.isSafeInteger(proof.witnesses) || proof.witnesses < 3 || proof.witnesses > proof.support)
    return false;
  const delta = result.asr_delta, event = result.asr_events[0];
  const row = /^([\u3400-\u9fff]{5,7})[\p{P}\s]*$/u.exec(lines[proof.read_row])?.[1];
  if (result.final !== false || result.endpoint !== false || result.asr_events.length !== 1 ||
      result.controller_evidence_suppressed !== false ||
      event.captured_samples !== samples || event.input_samples !== samples || event.padding_samples !== 0 ||
      event.capture_time_sec !== result.capture_time_sec || event.window_rms !== result.window_rms ||
      typeof delta !== 'string' || !/^[\u3400-\u9fff]{1,3}$/u.test(delta) ||
      delta !== event.asr_delta || delta.length !== h.boundary - h.prefix_cursor ||
      !row || row.length !== proof.support || !row.endsWith(delta) ||
      !Number.isFinite(proof.prior_audio_rms) || proof.prior_audio_rms < .012 || proof.prior_audio_rms > 1 ||
      !Number.isFinite(proof.prior_window_rms) || proof.prior_window_rms < .012 || proof.prior_window_rms > 1 ||
      !Number.isFinite(result.audio_rms) || result.audio_rms <= 0 || result.audio_rms > 1 ||
      !Number.isFinite(result.window_rms) || result.window_rms <= 0 || result.window_rms > 1 ||
      !Number.isFinite(cue.pause_duration_sec) || cue.pause_duration_sec < 0 ||
      cue.pause_duration_sec >= samples/16000 || cue.pause_transition !== null) return false;
  // A quiet trailing packet can only complete one exact final character
  // after at least two independent windows established the prefix.
  const quiet = result.audio_rms <= .007 || result.window_rms <= .007 || cue.pause_duration_sec > 0;
  if (quiet && (delta.length !== 1 || result.window_rms <= result.audio_rms)) return false;
  return cue.display_line_index === proof.guide && cue.preparing_line_index === proof.read_row &&
    cue.resume_confirmation_count === 2 && cue.resume_reacquire_match === true &&
    cue.recovery_status === 'recovered' && cue.cue_state === 'PREPARE_NEXT' &&
    cue.reason === 'reject_low_confidence_or_evidence' && cue.switch_candidate === true &&
    cue.transition_count_this_update === 1 && cue.state_transition === 'FOLLOW_CURRENT->PREPARE_NEXT';
}

// Only a guarded row handoff may coincide with entering PREPARE_NEXT.
// The frozen controller still reports its one state change and no row switch.
function acceptsGrantTransition(value, result, previous, previousProgress, lines, samples = 9600) {
  const complete = result.follow_recovery?.complete_row_handoff?.last_application;
  if (value.handoff?.kind === COMPLETE_ROW || (complete &&
      (complete.proof_id === value.proof_id || eventKey(complete.event_id) === eventKey(value.event_id))))
    return acceptsCompleteRow(value, result, previous, previousProgress, lines, samples);
  const cue = result.controller;
  const receipt = result.follow_recovery?.resume_handoff_v04310;
  const proof = receipt?.last_application;
  if (!Object.hasOwn(value, 'handoff')) {
    return cue.transition_count_this_update === 0 && !(
      proof && proof.proof_id === value.proof_id);
  }
  const h = value.handoff, identity = value.event_id;
  if (!h || h.kind !== 'verified_resume_row_v04310' || !proof ||
      !receipt.enabled || receipt.failure != null || proof.kind !== h.kind ||
      proof.proof_id !== value.proof_id || h.proof_id !== proof.proof_id ||
      eventKey(proof.event_id) !== eventKey(identity) ||
      !Array.isArray(h.prior_event_id) || h.prior_event_id.length !== 5 ||
      eventKey(h.prior_event_id) !== eventKey(proof.prior_event_id) ||
      h.prior_event_id.some((v, i) => i !== 3 && v !== identity[i]) ||
      !Number.isSafeInteger(h.prior_event_id[3]) || h.prior_event_id[3] < 0 ||
      identity[3] - h.prior_event_id[3] !== 3 ||
      proof.guide !== value.base_line_index || proof.read_row !== value.visible_index ||
      proof.epoch !== value.epoch || proof.layout_hash !== value.layout_hash ||
      proof.reading_cursor !== value.cursor || proof.capture_time_sec !== result.capture_time_sec ||
      !Number.isSafeInteger(h.boundary) || proof.boundary !== h.boundary ||
      ![2, 3].includes(value.cursor - h.boundary) ||
      !Number.isSafeInteger(h.ordinary_prefix) || h.ordinary_prefix !== proof.ordinary_prefix ||
      h.ordinary_prefix < value.cursor - h.boundary - 1 || h.ordinary_prefix > value.cursor - h.boundary ||
      !Number.isSafeInteger(proof.witnesses) || proof.witnesses < (h.ordinary_prefix === 1 ? 3 : 2) ||
      !Number.isSafeInteger(proof.support) || proof.support < 4 ||
      !previous || previous.leading || previous.epoch !== value.epoch ||
      previous.seq !== result.seq - 1 || previous.visible_index !== value.base_line_index ||
      previousProgress?.value.cursor !== h.boundary || result.reading_progress.line_index !== proof.read_row ||
      cue.display_line_index !== proof.guide || cue.preparing_line_index !== proof.read_row ||
      cue.resume_confirmation_count !== 2 || cue.resume_reacquire_match !== true ||
      cue.recovery_status !== 'recovered' || cue.cue_state !== 'PREPARE_NEXT' ||
      cue.reason !== 'reject_low_confidence_or_evidence' || cue.switch_candidate !== true) return false;
  return (cue.transition_count_this_update === 1 &&
          cue.state_transition === 'FOLLOW_CURRENT->PREPARE_NEXT') ||
         (cue.transition_count_this_update === 0 && cue.state_transition == null);
}

/** Only the separate presentation channel can select a projected guide.
 * The inherited progress validator and every audio/start/seek/stop method are
 * unchanged. A rejected optional frame falls back to the old monotone guide.
 */
export class SpeechFollower extends FrozenSpeechFollower {
  presentationFrame(session, result, progress, previousProgress) {
    const value = result.presentation;
    const previous = session.presentationState;
    if (!value || typeof value !== 'object' || !progress ||
        value.protocol !== PRESENTATION_PROTOCOL || value.session_id !== session.id ||
        !Number.isSafeInteger(result.seq) || result.seq < 0 || value.seq !== result.seq ||
        (Number.isSafeInteger(session.seq) && result.seq !== session.seq - 1) ||
        value.epoch !== progress.epoch || value.cursor !== progress.cursor ||
        value.line_count !== session.lineCount ||
        value.layout_key !== JSON.stringify(session.lines) ||
        typeof value.layout_hash !== 'string' || !HASH.test(value.layout_hash) ||
        !Number.isInteger(value.base_line_index) ||
        value.base_line_index !== result.display_line_index ||
        value.base_line_index < 0 || value.base_line_index >= session.lineCount ||
        !Number.isInteger(value.visible_index) || value.visible_index < 0 ||
        value.visible_index >= session.lineCount || typeof value.reset !== 'boolean' ||
        !ACTIONS.has(value.action)) return null;
    const epoch = epochParts(value.epoch);
    if (!epoch || epoch.session !== session.id || value.seek_count !== epoch.seek) return null;
    const epochChanged = Boolean(previousProgress && previousProgress.value.epoch !== progress.epoch);
    const resetAuthorized = epochChanged && progress.reset === true;
    if (previous) {
      if (value.seq < previous.seq ||
          (value.seq === previous.seq && !resetAuthorized) ||
          (value.epoch === previous.epoch && value.layout_hash !== previous.layout_hash)) return null;
    }
    const visible = value.visible_index, base = value.base_line_index;
    const isProof = typeof value.proof_id === 'string' && HASH.test(value.proof_id);
    if (value.action === 'grant') {
      const identity = value.event_id;
      const matching = Array.isArray(identity) && identity.length === 5 &&
        identity[0] === session.id && identity[1] === epoch.seek &&
        Number.isSafeInteger(identity[2]) && identity[2] >= 0 &&
        identity[3] === result.seq && identity[4] === 'window' &&
        Array.isArray(result.asr_events) && result.asr_events.some(event =>
          event && eventKey(event.event_id) === eventKey(identity) &&
          event.kind === 'window' && event.is_final === false &&
          (event.text_mode === undefined || event.text_mode === 'delta') &&
          typeof event.asr_delta === 'string' && event.asr_delta.length > 0);
      const cue = result.controller;
      if (!isProof || !matching || value.enabled !== true || value.grant_enabled !== true ||
          value.failure != null || result.text_mode !== 'delta' ||
          value.reset || epochChanged ||
          visible !== base + 1 || visible !== session.displayIndex + 1 ||
          visible > progress.line_index || progress.cursor !== result.reading_cursor ||
          progress.advanced !== true || progress.fresh !== true ||
          result.controller_tick !== true || result.inference_update !== true ||
          result.endpoint === true || result.controller_evidence_suppressed === true ||
          !cue || cue.speech_active !== true || cue.resume_guard !== false ||
          cue.fresh_match !== true || cue.trusted_match !== false || cue.switched !== false ||
          !acceptsGrantTransition(value, result, previous, previousProgress, session.lines, session.windowSamples) || cue.cue_state === 'SHOW_NEXT' ||
          session.presentationProofs?.has(value.proof_id)) return null;
    } else if (value.action === 'hold') {
      if (!previous || previous.epoch !== value.epoch || value.reset || !isProof ||
          !previous.leading || value.proof_id !== previous.proof_id ||
          eventKey(value.event_id) !== eventKey(previous.event_id) ||
          visible !== previous.visible_index || visible !== session.displayIndex ||
          visible !== base + 1) return null;
    } else if (value.action === 'epoch_reset') {
      if (!resetAuthorized || value.reset !== true || visible !== base) return null;
    } else if (value.action === 'base_caught_up') {
      if (value.reset || epochChanged || visible !== base ||
          visible !== session.displayIndex || !previous || !previous.leading ||
          previous.epoch !== value.epoch || previous.visible_index !== visible) return null;
    } else if (value.action === 'base') {
      if (value.reset || visible !== base || visible < session.displayIndex) return null;
    }
    if (visible < session.displayIndex && value.action !== 'epoch_reset') return null;
    const frame = {...value, event_id: Array.isArray(value.event_id) ? [...value.event_id] : null,
      progress: {...progress}, authorized: true};
    session.presentationState = {
      seq: value.seq, epoch: value.epoch, layout_hash: value.layout_hash,
      layout_key: value.layout_key,
      visible_index: visible, proof_id: isProof ? value.proof_id : null,
      event_id: frame.event_id, leading: visible > base,
    };
    if (value.action === 'grant') {
      if (!session.presentationProofs) session.presentationProofs = new Set();
      session.presentationProofs.add(value.proof_id);
    }
    return frame;
  }

  revokePresentationOnReadingReset(session, result, progress, previousProgress) {
    const old = session.presentationState;
    if (!old?.leading || !progress || !previousProgress ||
        previousProgress.value.epoch === progress.epoch || progress.reset !== true ||
        old.layout_key !== JSON.stringify(session.lines) ||
        !Number.isSafeInteger(result.seq) || result.seq < old.seq ||
        (Number.isSafeInteger(session.seq) && result.seq !== session.seq - 1) ||
        !Number.isInteger(result.display_line_index) || result.display_line_index < 0 ||
        result.display_line_index >= session.lineCount ||
        result.display_line_index > session.displayIndex) return null;
    const epoch = epochParts(progress.epoch);
    if (!epoch || epoch.session !== session.id) return null;
    const frame = {protocol: PRESENTATION_PROTOCOL,
      source: 'validated_reading_epoch_revoke', authorized: true,
      session_id: session.id, seek_count: epoch.seek, seq: result.seq,
      epoch: progress.epoch, line_count: session.lineCount,
      layout_key: old.layout_key, layout_hash: old.layout_hash,
      base_line_index: result.display_line_index, visible_index: result.display_line_index,
      cursor: progress.cursor, reset: true, action: 'fallback_epoch_reset',
      proof_id: null, event_id: null, progress: {...progress}};
    session.presentationState = {seq: result.seq, epoch: progress.epoch,
      layout_key: old.layout_key, layout_hash: old.layout_hash,
      visible_index: frame.visible_index, leading: false, proof_id: null, event_id: null};
    return frame;
  }

  deliver(session, result, options = {}) {
    if (!Object.prototype.hasOwnProperty.call(result || {}, 'presentation') &&
        !session.presentationState?.leading)
      return super.deliver(session, result, options);
    if (this.session !== session) return;
    let transcript = session.transcript;
    if (typeof result.transcript === 'string') transcript = result.transcript;
    else if (result.asr_delta || result.text) transcript += String(result.asr_delta ?? result.text);
    if (transcript !== session.transcript) {
      session.transcript = transcript;
      this.onTranscript(transcript.replace(/\s+/g, ' ').slice(-240));
    }
    if (options.final || session.stopping || session.seekPending) return;
    const previous = session.readingProgress;
    const progress = result.reading_progress !== undefined
      ? this.validReadingProgress(session, result.reading_progress, result) : null;
    let frame = null;
    try { frame = this.presentationFrame(session, result, progress, previous); }
    catch { /* An optional malformed presentation cannot bypass old filters. */ }
    if (!frame) frame = this.revokePresentationOnReadingReset(session, result, progress, previous);
    if (frame) {
      // Save the *visible* position before studio emits its ordinary onChange
      // echo. An automatic projected guide must never trigger a remote seek.
      session.displayIndex = frame.visible_index;
      this.onMatch(session.displayIndex, frame);
    } else if (Number.isInteger(result.display_line_index) &&
               result.display_line_index >= session.displayIndex) {
      session.displayIndex = result.display_line_index;
      this.onMatch(session.displayIndex);
    }
    if (progress) this.onProgress(progress);
    else if (result.reading_progress === undefined && Number.isFinite(result.recognition_progress))
      this.onProgress(result.recognition_line_index, result.recognition_progress);
  }
}
