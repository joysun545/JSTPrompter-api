// Recording and speech have independent lifetimes. No camera/recorder object is
// recreated to retry speech, and a speech error must never delete a good take.
export class CaptureWorkflow {
  constructor({media, follower, prompt, prepareSpeech, onPhase=()=>{}, onCountdown=()=>{},
    onNotice=()=>{}, onPromptState=()=>{}, sleep=null}={}) {
    Object.assign(this,{media,follower,prompt,prepareSpeech,onPhase,onCountdown,onNotice,onPromptState});
    this.sleep=sleep || ((ms,signal)=>new Promise((resolve,reject)=>{
      const finish=()=>{clearTimeout(timer);signal?.removeEventListener('abort',cancel);resolve();};
      const cancel=()=>{clearTimeout(timer);signal?.removeEventListener('abort',cancel);reject(new DOMException('已取消','AbortError'));};
      const timer=setTimeout(finish,ms);
      if(signal?.aborted)cancel();else signal?.addEventListener('abort',cancel,{once:true});
    }));
    this.phase='idle';this.recordTask=null;this.promptTask=null;
    this.startingPrompt=false;this.stoppingPrompt=false;this.promptEpoch=0;
    this.startupAbort=null;this.promptAbort=null;this.trace=[];this.promptLayoutLeases=new Set();
  }
  event(stage,detail='') {
    this.trace.push({time:Date.now(),stage,detail:String(detail).slice(0,1000)});
    if(this.trace.length>80)this.trace.shift();
  }
  setPhase(value) {this.phase=value;this.event(value);this.onPhase(value);}
  getDiagnostics() {return {phase:this.phase,recording:this.media.snapshot().recording,
    following:this.follower.running,events:this.trace.slice()};}
  releaseLayoutLease(lease) {
    if (!lease || !this.promptLayoutLeases.delete(lease)) return;
    this.prompt.releaseLayout?.(lease);
  }
  releaseInactiveLayout() {
    if(this.startingPrompt || this.stoppingPrompt || this.follower.session || this.follower.running)return;
    for(const lease of Array.from(this.promptLayoutLeases))this.releaseLayoutLease(lease);
  }
  async startPrompt({prepared=false,signal=null,preservePosition=false}={}) {
    if(this.promptTask)return this.promptTask;
    let state=this.prompt.snapshot();
    if(!state.lines.length)throw new Error('请先选择有内容的台词。');
    if(state.playing && (state.mode!=='speech' || this.follower.running))return;
    const epoch=++this.promptEpoch;
    const abort=new AbortController();this.promptAbort=abort;
    const cancel=()=>abort.abort();
    signal?.addEventListener('abort',cancel,{once:true});
    if(signal?.aborted)abort.abort();
    this.startingPrompt=true;
    let layoutLease=null,attached=false;
    try {
      if(state.mode==='speech')layoutLease=this.prompt.acquireLayout?.('speech-session') || null;
      if(layoutLease)this.promptLayoutLeases.add(layoutLease);
    } catch(error) {this.startingPrompt=false;throw error;}
    this.onPromptState();
    const task=(async()=>{
      try {
        // A finished automatic prompt must not silently reset the selected row
        // when starting a take. Explicit Reset remains available in the UI.
        if(state.finished && (preservePosition || state.mode==='speech'))this.prompt.seek(state.index,false);
        if(state.mode==='speech') {
          if(!this.media.snapshot().audioOn)await this.media.enable('audio');
          if(!prepared)await this.prepareSpeech(abort.signal);
          if(abort.signal.aborted || epoch!==this.promptEpoch)return;
          // Users may reposition while the model is warming. Use their most
          // recent selection, then reconcile once more after the HTTP attach.
          state=this.prompt.snapshot();
          if (Array.isArray(state.alignmentLines)) {
            await this.follower.start(this.media.audioStream,state.lines,state.index,{alignmentLines:state.alignmentLines});
          } else await this.follower.start(this.media.audioStream,state.lines,state.index);
          if(abort.signal.aborted || epoch!==this.promptEpoch){await this.follower.stop();return;}
          if(!this.follower.running)throw new Error('语音跟读没有启动，请查看语音状态。');
          // start() has finished stopping any older follower session. Its old
          // leases can now retire while this session still pins the row array.
          for(const lease of Array.from(this.promptLayoutLeases))if(lease!==layoutLease)this.releaseLayoutLease(lease);
          const latest=this.prompt.snapshot();
          if(latest.index!==state.index)this.follower.seek(latest.index);
        }
        if(abort.signal.aborted || epoch!==this.promptEpoch)return;
        this.prompt.setPlaying(true);attached=true;this.event('prompt_started',state.mode);
      } catch(error) {
        if(!abort.signal.aborted)throw error;
      } finally {signal?.removeEventListener('abort',cancel);}
    })();
    this.promptTask=task;
    try {return await task;}
    finally {
      if(this.promptTask===task)this.promptTask=null;
      this.startingPrompt=false;
      if(this.promptAbort===abort)this.promptAbort=null;
      if(!attached)this.releaseLayoutLease(layoutLease);
      this.releaseInactiveLayout();
      this.onPromptState();
    }
  }
  async stopPrompt() {
    this.promptEpoch++;this.promptAbort?.abort();this.stoppingPrompt=true;
    const leases=Array.from(this.promptLayoutLeases);
    try {this.prompt.setPlaying(false);await this.follower.stop();this.event('prompt_stopped');}
    finally {
      // Keep the old layout through AudioWorklet flush and the remote stop.
      // Captured leases cannot release a newer concurrent startup's lock.
      for(const lease of leases)this.releaseLayoutLease(lease);
      this.stoppingPrompt=false;this.releaseInactiveLayout();this.onPromptState();
    }
  }
  cancelStart() {
    if(!this.startupAbort)return;
    this.event('start_cancel_requested');this.startupAbort.abort();
    if(this.startingPrompt)this.promptAbort?.abort();
    this.setPhase('cancelling');
  }
  async toggleRecord({title='口播录像',countdown=0}={}) {
    if(this.media.snapshot().recording)return this.stopRecording();
    if(this.recordTask) {if(['preparing','counting'].includes(this.phase))this.cancelStart();return this.recordTask;}
    const abort=new AbortController();this.startupAbort=abort;
    const task=this.startRecording({title,countdown,signal:abort.signal}).finally(()=>{
      if(this.startupAbort===abort)this.startupAbort=null;
      if(this.recordTask===task){this.recordTask=null;this.setPhase('idle');}
    });
    this.recordTask=task;return task;
  }
  async startRecording({title,countdown,signal}) {
    const initial=this.prompt.snapshot();
    if(!initial.lines.length)throw new Error('请先选择台词。');
    let prepared=false,speechError=null;
    this.setPhase('preparing');
    try {
      await this.media.enable('both');
      if(signal.aborted)return;
      if(initial.mode==='speech' && !this.follower.running) {
        try {await this.prepareSpeech(signal);prepared=true;}
        catch(error) {if(signal.aborted)return;speechError=error;this.event('speech_prepare_failed',error.message);}
      }
      if(signal.aborted)return;
      this.setPhase('counting');
      for(let n=Math.max(0,Math.trunc(countdown)||0);n>0;n--) {
        this.onCountdown(n);await this.sleep(1000,signal);
        if(signal.aborted)return;
      }
      if(signal.aborted)return;
      this.setPhase('starting');
      await this.media.record({title});
      this.event('recording_started');
      if(signal.aborted){await this.media.stop();return;}
      // Only media setup can abort recording. Speech preparation/attachment
      // failure leaves the take intact and the exact selected row in place.
      this.setPhase('idle');
      if(speechError) {
        await this.stopPrompt();
        this.onNotice('录像已开始；语音跟读未启动：'+speechError.message,true);
        return;
      }
      // Attachment is a separate task: the recorder's Stop button remains
      // available even if an ASR request is slow or never answers.
      void this.startPrompt({prepared,signal,preservePosition:true}).catch(async error=>{
        await this.stopPrompt();this.event('speech_attach_failed',error.message);
        this.onNotice('录像继续中；语音跟读已暂停：'+error.message,true);
      });
    } catch(error) {
      if(signal.aborted || error.name==='AbortError'){this.event('start_cancelled');return;}
      this.event('record_start_failed',error.message);
      // Do not stop an already running recorder because speech failed.
      if(!this.media.snapshot().recording)throw error;
      this.onNotice('录像继续中：'+error.message,true);
    }
  }
  async stopRecording() {
    if(this.recordTask && this.phase==='stopping')return this.recordTask;
    this.setPhase('stopping');
    const saving=this.media.stop();
    this.recordTask=(async()=>{
      const stopped=this.stopPrompt();
      const result=await saving;await stopped;
      this.onNotice(result?.localDownload?'请使用页面下载链接保留本次录像。':'录像已保存到「我的录像」。');
      return result;
    })().finally(()=>{this.recordTask=null;this.setPhase('idle');});
    return this.recordTask;
  }
}
