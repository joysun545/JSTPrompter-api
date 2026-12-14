async function request(url, options = {}) {
  const response = await fetch(url, {method: "POST", cache: "no-store", ...options});
  const info = await response.json();
  if (!response.ok) throw new Error(info.error || info.detail || info.message || "语音服务暂时不可用。");
  return info;
}

const STOP_TIMEOUT_MS = 15000;
const FLUSH_TIMEOUT_MS = 1200;
const MAX_QUEUE_PACKETS = 40;

function deadline(promise, milliseconds, message) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(message)), milliseconds);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

export class SpeechFollower {
  constructor({onMatch=()=>{},onProgress=()=>{},onStatus=()=>{},onTranscript=()=>{}}={}) {
    this.onMatch=onMatch; this.onProgress=onProgress; this.onStatus=onStatus;
    this.onTranscript=onTranscript; this.generation=0; this.session=null; this.running=false;
  }

  seek(index, {force=false}={}) {
    const session=this.session;
    if (!session?.id || session.stopping || !Number.isInteger(index)) return;
    index=Math.max(0,Math.min(session.lineCount-1,index));
    // studio also calls seek in response to our own onMatch. Record that display
    // index before invoking the callback so an automatic turn never resets ASR.
    if ((!force && !session.seekPending && index===session.displayIndex) || index===session.requestedIndex) return;
    session.requestedIndex=index;
    session.seekPending++;
    session.queue.push({type:"seek",index});
    void this.drain(session).catch(error=>this.fail(session,error.message));
  }

  async start(audioStream, lines, startIndex=0, {alignmentLines}={}) {
    const generation=++this.generation;
    if (this.session) await this.stopSession(this.session);
    if (generation!==this.generation) return;
    const track=audioStream?.getAudioTracks().find(x=>x.readyState==="live");
    if (!track) throw new Error("请先开启用于跟读的麦克风。");
    if (!lines?.some(x=>String(x).trim())) throw new Error("请先选择一份有内容的台词。");
    startIndex=Math.max(0,Math.min(lines.length-1,Math.trunc(startIndex)||0));
    const session={queue:[],seq:0,track,context:null,id:null,starting:true,stopping:false,
      abort:new AbortController(),displayIndex:startIndex,lineCount:lines.length,
      lines:lines.map(line=>String(line)),readingProgress:null,
      seekPending:0,requestedIndex:null,transcript:"",drainPromise:null,stopPromise:null};
    this.session=session; this.onStatus("正在加载 FunASR 中文语音模型…");
    try {
      const context=new AudioContext({sampleRate:16000}); session.context=context;
      await context.resume();
      if (generation!==this.generation) return;
      await context.audioWorklet.addModule(new URL("./speech-worklet.js",import.meta.url));
      if (generation!==this.generation) return;
      if (context.sampleRate!==16000) throw new Error("浏览器无法创建16kHz语音通道，请使用Edge或Chrome。");
      const started=await request("/api/speech/start", {
        headers: {"Content-Type":"application/json"},signal:session.abort.signal,
        body: JSON.stringify({lines,startIndex,...(Array.isArray(alignmentLines)?{alignmentLines}:{}),capture:{
          contextSampleRate:context.sampleRate,trackLabel:track.label || "",
          trackSettings:Object.fromEntries(Object.entries(track.getSettings?.() || {}).filter(
            ([key])=>["sampleRate","channelCount","echoCancellation","noiseSuppression","autoGainControl"].includes(key)))
        }})
      });
      session.id=started.id;
      if (generation!==this.generation || this.session!==session) {
        await this.closeRemote(session);
        return;
      }
      session.source=context.createMediaStreamSource(new MediaStream([track]));
      session.node=new AudioWorkletNode(context,"joysun-pcm",{
        numberOfInputs:1,numberOfOutputs:1,channelCountMode:"explicit",channelCount:1
      });
      session.node.port.onmessage=({data})=>{
        if(this.session!==session || session.abort.signal.aborted)return;
        if(data?.type==="flushed") {
          session.flushResolve?.();
          return;
        }
        if(!(data instanceof ArrayBuffer) || !data.byteLength)return;
        session.queue.push({type:"audio",body:data});
        if(session.queue.filter(item=>item.type==="audio").length>MAX_QUEUE_PACKETS)
          void this.fail(session,"FunASR处理速度低于录音速度，跟读已停止。");
        else void this.drain(session).catch(error=>this.fail(session,error.message));
      };
      session.ended=()=>void this.fail(session,"跟读麦克风已断开，请重新选择。");
      track.addEventListener("ended",session.ended,{once:true});
      if(track.readyState!=="live")throw new Error("跟读麦克风已断开。");
      session.source.connect(session.node).connect(context.destination);
      session.starting=false;
      this.running=true;
      this.onStatus("FunASR 正在实时识别并跟随提词");
    } catch(error) {
      if(generation!==this.generation || this.session!==session)return;
      await this.stopSession(session,true);
      throw error;
    }
  }

  deliver(session,result,{final=false}={}) {
    if(this.session!==session)return;
    let transcript=session.transcript;
    if(typeof result.transcript==="string") transcript=result.transcript;
    else if(result.asr_delta || result.text) transcript+=String(result.asr_delta ?? result.text);
    if(transcript!==session.transcript) {
      session.transcript=transcript;
      // Keep the existing compact monitor readable while retaining the complete
      // authoritative snapshot in the session and in server diagnostics.
      this.onTranscript(transcript.replace(/\s+/g," ").slice(-240));
    }
    if(final || session.stopping || session.seekPending)return;
    if(Number.isInteger(result.display_line_index)) {
      if(result.display_line_index>=session.displayIndex) {
        session.displayIndex=result.display_line_index;
        this.onMatch(session.displayIndex);
      }
    }
    if(result.reading_progress !== undefined) {
      const progress=this.validReadingProgress(session,result.reading_progress);
      if(progress) this.onProgress(progress);
    } else if(Number.isFinite(result.recognition_progress))
      this.onProgress(result.recognition_line_index,result.recognition_progress);
  }

  validReadingProgress(session, value) {
    if(!value || typeof value!=="object" || typeof value.epoch!=="string") return null;
    const prefix=String(session.id)+":";
    if(!value.epoch.startsWith(prefix)) return null;
    const version=value.epoch.slice(prefix.length).split(":");
    if(version.length!==2 || version.some(part=>!/^\d+$/.test(part))) return null;
    const [seek,rebase]=version.map(Number);
    const line=value.line_index;
    if(!Number.isSafeInteger(seek) || !Number.isSafeInteger(rebase) ||
       !Number.isSafeInteger(value.cursor) || value.cursor<0 ||
       !Number.isInteger(line) || line<0 || line>=session.lineCount ||
       !Number.isInteger(value.raw_char_count) || !Number.isInteger(value.raw_line_length) ||
       value.raw_char_count<0 || value.raw_char_count>value.raw_line_length ||
       value.raw_line_length!==Array.from(session.lines[line]).length ||
       !["committed","exact_prefix","hold"].includes(value.source) ||
       typeof value.advanced!=="boolean" || typeof value.fresh!=="boolean" ||
       typeof value.reset!=="boolean") return null;
    const previous=session.readingProgress;
    if(previous) {
      if(seek<previous.seek || (seek===previous.seek && rebase<previous.rebase)) return null;
      if(value.epoch===previous.value.epoch) {
        if(value.cursor<previous.value.cursor || line<previous.value.line_index ||
           (line===previous.value.line_index && value.raw_char_count<previous.value.raw_char_count)) return null;
        const advances=value.cursor>previous.value.cursor || line!==previous.value.line_index ||
          value.raw_char_count!==previous.value.raw_char_count;
        if(advances && (value.source==="hold" || !value.fresh || !value.advanced)) return null;
      } else if(!value.reset) return null;
    }
    const progress={epoch:value.epoch,cursor:value.cursor,line_index:line,
      raw_char_count:value.raw_char_count,raw_line_length:value.raw_line_length,
      advanced:value.advanced,fresh:value.fresh,reset:value.reset,source:value.source};
    session.readingProgress={seek,rebase,value:progress};
    return {...progress};
  }

  drain(session) {
    if(session.drainPromise)return session.drainPromise;
    session.drainPromise=this.drainQueue(session).finally(()=>{session.drainPromise=null;});
    return session.drainPromise;
  }

  async drainQueue(session) {
    while(session.queue.length && !session.abort.signal.aborted) {
      const item=session.queue.shift();
      let result;
      if(item.type==="seek") {
        result=await request("/api/speech/"+session.id+"/seek",{
          headers:{"Content-Type":"application/json"},signal:session.abort.signal,
          body:JSON.stringify({lineIndex:item.index})
        });
        session.displayIndex=item.index;
        session.seekPending--;
        if(!session.seekPending)session.requestedIndex=null;
      } else {
        const options={body:item.body,headers:{"Content-Type":"application/octet-stream"},signal:session.abort.signal};
        const url="/api/speech/"+session.id+"/audio?seq="+session.seq;
        try { result=await request(url,options); }
        catch(error) {
          if(!(error instanceof TypeError)||session.abort.signal.aborted)throw error;
          // The server replays an already accepted sequence without inference.
          result=await request(url,options);
        }
        if(Number.isInteger(result.seq) && result.seq!==session.seq)throw new Error('语音服务返回的音频序号不一致，已暂停跟读。');
        session.seq++;
      }
      this.deliver(session,result);
    }
  }

  async fail(session,reason) {
    if(this.session!==session)return;
    this.generation++;
    await this.stopSession(session,true);
    if(!this.session)this.onStatus(reason);
  }

  async closeRemote(session) {
    if(!session.id)return;
    const id=session.id;
    session.id=null;
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),2500);
    try {
      return await request("/api/speech/"+id+"/stop",{signal:controller.signal,keepalive:true});
    } finally { clearTimeout(timer); }
  }

  stopSession(session,discard=false) {
    if(discard)session.abort.abort();
    if(session.stopPromise)return session.stopPromise;
    session.stopping=true;
    if(this.session===session)this.running=false;
    if(session.ended)session.track.removeEventListener("ended",session.ended);
    // A cancelled model load has no captured audio to preserve. Abort its POST
    // immediately instead of waiting for the model before the UI can stop.
    if(session.starting)session.abort.abort();
    session.stopPromise=(async()=>{
      let failure=null;
      try {
        if(!session.abort.signal.aborted) {
          await deadline((async()=>{
            if(session.node) {
              const flushed=new Promise(resolve=>{session.flushResolve=resolve;});
              session.node.port.postMessage({type:"flush"});
              await deadline(flushed,FLUSH_TIMEOUT_MS,"语音采集尾包未及时返回。");
            }
            session.source?.disconnect();
            session.node?.disconnect();
            await this.drain(session);
            if(session.id) {
              const result=await request("/api/speech/"+session.id+"/stop",{
                signal:session.abort.signal,keepalive:true
              });
              session.id=null;
              if(result.error)throw new Error("FunASR 收尾失败："+result.error);
              this.deliver(session,result,{final:true});
            }
          })(),STOP_TIMEOUT_MS,"语音停止等待超时，已释放跟读通道。" );
        }
      } catch(error) { failure=error; }
      finally {
        session.abort.abort();
        session.flushResolve?.();
        session.flushResolve=null;
        session.queue.length=0;
        if(session.node)session.node.port.onmessage=null;
        session.source?.disconnect();
        session.node?.disconnect();
        await Promise.allSettled([
          session.context?.state!=="closed"?session.context?.close():undefined,
          this.closeRemote(session)
        ]);
        // Never stop the shared microphone track: the camera/recorder owns it.
        if(this.session===session) {
          this.session=null;
          this.onStatus(failure?.message || "FunASR 跟读已停止");
        }
      }
    })();
    return session.stopPromise;
  }

  stop() {
    this.generation++;
    this.running=false;
    return this.session?this.stopSession(this.session):Promise.resolve();
  }
}
