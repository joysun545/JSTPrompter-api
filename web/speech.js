import { workspaceFetch } from './session.js';
import {Continuity} from './continuity.js';
import {validateUnconfirmedNumbers} from './row-layout.js';

const operations = {
  health:"连接工作台", diagnostics:"获取运行记录", status:"查询语音状态",
  prepare:"准备语音模型", start:"启动跟读", audio:"发送跟读音频", seek:"定位跟读行", stop:"结束跟读"
};
const explanations = {
  html:"服务返回了 HTML 页面，未收到有效的接口数据。",
  invalid_json:"服务返回的数据不完整或格式错误。",
  network:"网络连接中断，请检查网络和服务状态。",
  protocol:"语音服务返回的数据与当前请求不匹配。",
  sequence:"语音服务返回的音频序号不一致，已暂停跟读。",
  finalization:"语音服务未能完成尾包识别。",
  not_ready:"语音模型尚未准备好，请稍后重试。",
  http:"服务暂时无法完成请求，请稍后重试。"
};

// Keep only bounded metadata. In particular, never copy a URL, a speech session
// ID, an exception string, a transcript or the response body into this trace.
class PhoneTimeline {
  constructor(start) {
    this.start = start;
    this.originUnixMs = Date.now();
    this.video = {chunks:0, bytes:0, deferred:0, waitMs:0, longestUploadMs:0};
    this.continuity = new Continuity();
    this.packets = [];
    this.visual = [];
    this.dropped = {packets:0,visual:0};
  }
  now() { return Math.round((performance.now() - this.start)*10)/10; }
  add(key, value) {
    const list = this[key];
    const limit = key==='packets' ? 2400 : 4800;
    if (list.length >= limit) {
      list.splice(0,128);
      this.dropped[key] += 128;
    }
    list.push(value);
  }
  snapshot() {
    return {schema:1,originUnixMs:this.originUnixMs,stopRequestMs:this.stopRequestMs,
      continuity:this.continuity.snapshot(this.packets,this.visual),
      video:{...this.video}, dropped:{...this.dropped},packets:this.packets.slice(),visual:this.visual.slice()};
  }
  response(item,result,attempt) {
    const receiveMs = this.now();
    const ms = v => Number.isFinite(v) && v>=0 ? Math.round(v*1000)/1000 : null;
    const row = {seq:result.seq, sampleEndMs:item.sampleEndMs, enqueuedMs:item.enqueuedMs,
      sentMs:item.sentMs, receiveMs, attempt,
      contextMs:item.contextMs, pendingPackets:item.pendingPackets,
      captureDriftMs:Math.round((item.enqueuedMs-item.sampleEndMs)*10)/10,
      queueMs:ms(item.sentMs-item.enqueuedMs), roundTripMs:ms(receiveMs-item.sentMs),
      serviceMs:ms(result.timing?.serviceMs), inferenceMs:ms(result.inference_ms),
      modelWaitMs:ms(result.inference_wait_seconds*1000),
      alignmentMs:ms(result.timing?.alignmentMs), projectionMs:ms(result.timing?.projectionMs),
      deltaChars:typeof result.asr_delta==='string' ? Array.from(result.asr_delta).length : 0,
      endpoint:result.endpoint===true};
    this.add('packets', row);
    return row;
  }
}

class SpeechTransport {
  constructor() {
    this.events=[];
    this.instance=null;
    this.instanceChanges=[];
    this.lastAudio=null;
  }

  diagnostics() {
    return {instance:this.instance,instanceChanges:this.instanceChanges.slice(),
      lastAudio:this.lastAudio,events:this.events.slice(),
      ...(this.timeline ? {phoneTimeline:this.timeline.snapshot()} : {}),
      ...(this.audioCapture ? {audioCapture:{...this.audioCapture}} : {})};
  }

  async request(stage,url,options={},seq=null,attempt=1) {
    const event={time:Date.now(),stage,seq,attempt,status:null,instance:null};
    let problem=null;
    try {
      const response=await workspaceFetch(url,{method:"POST",cache:"no-store",...options});
      event.status=response.status ?? null;
      const instance=response.headers?.get("X-JSTP-Instance");
      if(typeof instance==="string" && /^[0-9a-f]{16}$/i.test(instance)) {
        if(this.instance && this.instance!==instance) {
          this.instanceChanges.push({time:Date.now(),stage,from:this.instance,to:instance});
          if(this.instanceChanges.length>12)this.instanceChanges.shift();
        }
        event.instance=this.instance=instance;
      }
      const type=response.headers?.get("Content-Type")?.split(";")[0].trim().toLowerCase();
      event.contentType=["text/html","application/json","application/problem+json"].includes(type)
        ? type : type ? "other" : null;
      let data;
      if(type==="text/html") problem="html";
      else {
        try {
          if(response.text) {
            const body=await response.text();
            if(/^\s*</.test(body))problem="html";
            else data=JSON.parse(body);
          } else data=await response.json();
        } catch(error) {
          if(error.name!=="SyntaxError")throw error;
          problem="invalid_json";
        }
      }
      if(!problem) {
        if(!response.ok)problem="http";
        else if(!data || typeof data!=="object" || Array.isArray(data))problem="invalid_json";
        else if(stage==="prepare" && !data.loaded)problem="not_ready";
        else if(stage==="start" && (typeof data.id!=="string" || !/^[a-zA-Z0-9_-]{1,128}$/.test(data.id)))problem="protocol";
        else if(stage==="audio" && data.seq!==undefined && data.seq!==seq)problem="sequence";
        else if(stage==="audio" && data.seq===undefined && !Number.isInteger(data.display_line_index))problem="protocol";
        else if(stage==="seek" && !Number.isInteger(data.display_line_index))problem="protocol";
        else if(stage==="stop" && data.error)problem="finalization";
        else if(stage==="stop" && !data.final)problem="protocol";
      }
      // The backend has already closed the session even if its final decode
      // failed. Retire its ID normally and never submit that stop a second time.
      if(!problem || problem==="finalization")return data;
    } catch(error) {
      if(error.name==="AbortError" || options.signal?.aborted) {
        problem="aborted";
        throw error;
      }
      problem="network";
      // An uncertain delivery may be retried once with exactly the same PCM
      // and sequence. Receiving HTTP/JSON errors must never enter this branch.
      if(error instanceof TypeError && (!event.status || event.status<400))
        throw new TypeError(operations[stage]+"失败，"+explanations.network);
    } finally {
      event.elapsedMs=Math.max(0,Date.now()-event.time);
      event.result=problem || "ok";
      if(stage==="audio" && !problem)this.lastAudio={...event,packets:seq+1};
      else {
        if(["audio","seek","stop"].includes(stage) && this.lastAudio)event.lastAudio=this.lastAudio;
        if(stage==="start" && !problem)this.lastAudio=null;
        this.events.push(event);
        if(this.events.length>48)this.events.shift();
      }
    }
    const status=event.status ? "（HTTP "+event.status+"）" : "";
    const detail=event.status===429 ? "请求过于频繁，请稍后重试。" :
      [404,410].includes(event.status) && ["audio","seek","stop"].includes(stage)
        ? "语音会话已失效，请重新开始提词。" : explanations[problem];
    const error=new Error(operations[stage]+"失败"+status+"，"+detail);
    if(stage==="diagnostics")error.status=event.status;
    throw error;
  }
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
    this.transport=new SpeechTransport();
    this.onMatch=onMatch; this.onProgress=onProgress; this.onStatus=onStatus;
    this.onTranscript=onTranscript; this.generation=0; this.session=null; this.running=false;
  }

  resetRepair(s) {
    if(s.repair?.shown && this.session===s) this.onRepair?.(false);
    s.repair=null;
  }

  checkRepair(s,p,r) {
    if(!s.timeline || this.session!==s) return;
    const frame=s.readingProgress?.value;
    const at=p.sampleEndMs;
    const state=s.repair;
    const live=r.voiceActive ?? (r.controller?.speech_active && r.window_rms>=.006);
    if(p.suppressed || p.endpoint || !frame || frame.reset || r.final || !Number.isSafeInteger(p.cursor) ||
       (state && (p.cursor!==state.cursor || frame.epoch!==state.epoch || at-state.last>1500))) {
      this.resetRepair(s);
      if(p.suppressed || p.endpoint || !frame || frame.reset || r.final || !Number.isSafeInteger(p.cursor))return;
    }
    if(!s.repair) s.repair={cursor:p.cursor,epoch:frame.epoch,first:at,last:at,words:0,shown:false};
    const run=s.repair;
    if(!p.deltaChars || !live || r.inference_update!==true || r.reading_progress?.cursor!==p.cursor ||
       r.reading_progress.epoch!==frame.epoch || frame.advanced) return;
    if(!run.words)run.first=at;
    run.words++;
    run.last=at;
    if(!run.shown && run.words>=(p.cursor===0?4:3) && at-run.first>=1200) {
      run.shown=true;
      this.onRepair?.(true);
    }
    if(run.shown && !run.repeat && r.followAction==="recent_phrase_repeat") {
      run.repeat=true;
      this.onRepair?.(true,true);
    }
    p.repairOffered=run.shown;
  }

  // Only delay the launch of a new video PUT. Never hold the microphone,
  // flush, create a second upload queue or reorder an existing audio request.
  async videoSlot(backlog) {
    const s=this.session, t=s?.timeline;
    if(!t || s.stopping || s.failed) return null;
    const now=t.now(), period=s.windowSamples/48;
    const due=period-(now-(s.lastPacketAt ?? 0));
    const busy=()=>s.audioCapture.receivedSamples>s.audioCapture.acceptedSamples;
    if(backlog===1 && (busy() || (due>=0 && due<=35))) {
      const budget=120;
      if(!busy()) await new Promise(resolve=>setTimeout(resolve,Math.ceil(due)+4));
      const remaining=budget-(t.now()-now);
      if(busy() && s.drainPromise && remaining>0 && !s.stopping) {
        let timer;
        await Promise.race([s.drainPromise.catch(()=>{}),
          new Promise(resolve=>{timer=setTimeout(resolve,remaining);})]).finally(()=>clearTimeout(timer));
      }
      t.video.deferred++;
      t.video.waitMs+=Math.round(t.now()-now);
    }
    return this.session===s && !s.stopping && !s.failed ? t : null;
  }

  seek(index, {force=false}={}) {
    const session=this.session;
    if (!session?.id || session.stopping || !Number.isInteger(index)) return;
    index=Math.max(0,Math.min(session.lineCount-1,index));
    // studio also calls seek in response to our own onMatch. Record that display
    // index before invoking the callback so an automatic turn never resets ASR.
    if ((!force && !session.seekPending && index===session.displayIndex) || index===session.requestedIndex) return;
    this.resetRepair(session);
    session.timeline?.continuity?.manual(false,session.seq,index,session.timeline.now());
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
      const compact=globalThis.document?.body?.classList?.contains?.("phone")===true;
      session.spanLimit=compact ? 64 : 16;
      const started=await this.transport.request("start","/api/speech/start", {
        headers: {"Content-Type":"application/json"},signal:session.abort.signal,
        body: JSON.stringify({lines,startIndex,...(Array.isArray(alignmentLines)?{alignmentLines}:{}),capture:{
          numericPaintVersion:1, followRevision:compact ? 16 : 12,
          ...(compact ? {requestedWindowMs:600} : {}),
          compactRows:compact,
          contextSampleRate:context.sampleRate,trackLabel:track.label || "",
          trackSettings:Object.fromEntries(Object.entries(track.getSettings?.() || {}).filter(
            ([key])=>["sampleRate","channelCount","echoCancellation","noiseSuppression","autoGainControl"].includes(key)))
        }})
      });
      session.id=started.id;
      session.phone15=compact;
      session.windowSamples=compact && started.inferenceWindowMs===480 &&
        started.packetMs===160 && started.maxPacketSamples===2560 ? 7680 : 9600;
      if (generation!==this.generation || this.session!==session) {
        await this.closeRemote(session);
        return;
      }
      session.source=context.createMediaStreamSource(new MediaStream([track]));
      session.node=new AudioWorkletNode(context,"joysun-pcm",{
        numberOfInputs:1,numberOfOutputs:1,channelCountMode:"explicit",channelCount:1,
        processorOptions:{compact, packetSamples:session.windowSamples/3}
      });
      // Local, bounded counters only. Neither samples nor device labels go in this trace.
      const capture=this.transport.audioCapture=session.audioCapture={
        adaptive:compact,rate:context.sampleRate,windowMs:session.windowSamples/16,receivedSamples:0,acceptedSamples:0,
        maxPendingSamples:0,flushed:false
      };
      const startedAt=performance.now(), contextStart=context.currentTime;
      this.transport.timeline=session.timeline=compact ? new PhoneTimeline(startedAt) : null;
      session.node.port.onmessage=({data})=>{
        if(this.session!==session || session.abort.signal.aborted)return;
        if(data?.type==="flushed" || data?.type==="levels") {
          for(const key of ["samples","packets","emptyBlocks","emptyFrames","skippedFrames",
            "inputPeak","outputPeak","clippedSamples","boostedPackets","maxGain","lastGain"]) {
            const value=data.stats?.[key];
            if(Number.isFinite(value) && value>=0)capture[key]=value;
          }
          capture.wallMs=Math.round(performance.now()-startedAt);
          if(Number.isFinite(contextStart) && Number.isFinite(context.currentTime))
            capture.contextMs=Math.round((context.currentTime-contextStart)*1000);
          capture.receivedMs=capture.receivedSamples/16;
          if(data.type==="flushed"){
            capture.flushed=true;
            session.flushResolve?.();
          }
          return;
        }
        if(!(data instanceof ArrayBuffer) || !data.byteLength)return;
        capture.receivedSamples+=data.byteLength/2;
        capture.maxPendingSamples=Math.max(capture.maxPendingSamples,
          capture.receivedSamples-capture.acceptedSamples);
        session.lastPacketAt=session.timeline?.now();
        session.queue.push({type:"audio",body:data,
          contextMs:Number.isFinite(context.currentTime-contextStart) ? Math.round((context.currentTime-contextStart)*1000) : null,
          pendingPackets:Math.ceil((capture.receivedSamples-capture.acceptedSamples)/(session.windowSamples/3)),
          enqueuedMs:session.lastPacketAt,sampleEndMs:capture.receivedSamples/16});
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
      const progress=this.validReadingProgress(session,result.reading_progress,result);
      if(progress) this.onProgress(progress);
    } else if(Number.isFinite(result.recognition_progress))
      this.onProgress(result.recognition_line_index,result.recognition_progress);
  }

  validReadingProgress(session, value, packet) {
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
    const numbers=validateUnconfirmedNumbers(session.lines,value,previous?.value);
    if(!numbers)return null;
    if(numbers.length && packet) {
      // Never mix a position from one packet with exceptions from another.
      const frame=packet.presentation;
      if(!frame || frame.session_id!==session.id || frame.epoch!==value.epoch ||
         frame.cursor!==value.cursor || frame.layout_key!==JSON.stringify(session.lines) ||
         !Number.isSafeInteger(packet.seq) || packet.seq<0 || frame.seq!==packet.seq ||
         packet.seq!==session.seq-1)return null;
    }
    const progress={epoch:value.epoch,cursor:value.cursor,line_index:line,
      raw_char_count:value.raw_char_count,raw_line_length:value.raw_line_length,
      advanced:value.advanced,fresh:value.fresh,reset:value.reset,source:value.source};
    if(numbers.length)progress.unconfirmed_numbers=numbers;
    // Absolute Unicode offsets survive line reflow. Missing evidence must
    // stay unpainted for the rest of the same reading pass.
    const old=previous?.value.epoch===value.epoch ? previous.value.unconfirmed_spans || [] : [];
    const spans=value.unconfirmed_spans===undefined ? [] : value.unconfirmed_spans;
    if(!Array.isArray(spans) || spans.length<old.length || spans.length>(session.spanLimit ?? 16))return null;
    if(spans.length) {
      const limit=session.lines.slice(0,line).reduce((a,b)=>a+Array.from(b).length,0)+value.raw_char_count;
      let last=0;
      for(const [i,range] of spans.entries()) {
        if(!Array.isArray(range) || range.length!==2 || !range.every(Number.isSafeInteger) ||
           range[0]<last || range[1]<=range[0] || range[1]>limit ||
           (i<old.length && (range[0]!==old[i][0] || range[1]!==old[i][1])) ||
           (i>=old.length && (!value.advanced || !value.fresh)))return null;
        last=range[1];
      }
      progress.unconfirmed_spans=Object.freeze(spans.map(pair=>Object.freeze([...pair])));
    }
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
      let result, sample;
      if(item.type==="seek") {
        result=await this.transport.request("seek","/api/speech/"+session.id+"/seek",{
          headers:{"Content-Type":"application/json"},signal:session.abort.signal,
          body:JSON.stringify({lineIndex:item.index})
        });
        session.timeline?.continuity?.manual(true,session.seq,item.index,session.timeline.now());
        session.displayIndex=item.index;
        session.seekPending--;
        if(!session.seekPending)session.requestedIndex=null;
      } else {
        const options={body:item.body,headers:{"Content-Type":"application/octet-stream"},signal:session.abort.signal};
        if(session.timeline) options.priority="high";
        const url="/api/speech/"+session.id+"/audio?seq="+session.seq+(session.phone15?"&view=m15":"");
        let attempt=1;
        item.sentMs=session.timeline?.now();
        try { result=await this.transport.request("audio",url,options,session.seq); }
        catch(error) {
          if(!(error instanceof TypeError)||session.abort.signal.aborted)throw error;
          // The server replays an already accepted sequence without inference.
          attempt=2;
          result=await this.transport.request("audio",url,options,session.seq,2);
        }
        sample=session.timeline?.response(item,result,attempt);
        if(session.audioCapture) session.audioCapture.acceptedSamples+=item.body.byteLength/2;
        session.seq++;
      }
      session.deliveringSeq = sample?.seq;
      try { this.deliver(session,result); }
      finally { session.deliveringSeq = null; }
      if(sample) {
        sample.dispatchedMs=session.timeline.now();
        sample.cursor=session.readingProgress?.value?.cursor ?? null;
        sample.guide=session.displayIndex;
        sample.suppressed=Boolean(session.stopping || session.seekPending);
        sample.live=Boolean(result.voiceActive ?? (result.controller?.speech_active && result.window_rms>=.006));
        this.checkRepair(session,sample,result);
        session.timeline.continuity?.record(sample,result.followAction,session.readingProgress?.value?.reset);
      }
      if(item.type==="audio" && this.session===session) {
        const progress=session.readingProgress?.value;
        Object.assign(this.transport.lastAudio,{displayIndex:session.displayIndex,
          cursor:progress?.cursor ?? null,lineIndex:progress?.line_index ?? null,
          rawCharCount:progress?.raw_char_count ?? null,inference:result.inference_update===true});
      }
    }
  }

  async fail(session,reason) {
    if(this.session!==session || session.failed)return;
    session.failed=true;
    this.generation++;
    await this.stopSession(session,true);
    if(!this.session)this.onStatus(reason,{interrupted:true});
  }

  async closeRemote(session) {
    if(!session.id)return;
    const id=session.id;
    session.id=null;
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),2500);
    try {
      return await this.transport.request("stop","/api/speech/"+id+"/stop",{signal:controller.signal,keepalive:true});
    } finally { clearTimeout(timer); }
  }

  stopSession(session,discard=false) {
    if(discard)session.abort.abort();
    if(session.stopPromise)return session.stopPromise;
    if(session.timeline) session.timeline.stopRequestMs=session.timeline.now();
    this.resetRepair(session);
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
              const result=await this.transport.request("stop","/api/speech/"+session.id+"/stop",{
                signal:session.abort.signal,keepalive:true
              });
              session.id=null;
              if(result.error)throw new Error(explanations.finalization);
              this.deliver(session,result,{final:true});
            }
          })(),STOP_TIMEOUT_MS,"语音停止等待超时，已释放跟读通道。" );
        }
      } catch(error) { failure=error; }
      finally {
        session.abort.abort();
        session.flushResolve?.();
        session.flushResolve=null;
        if(session.audioCapture){
          const a=session.audioCapture;
          // May include a lost acknowledgement. This is not a server-side drop count.
          a.unconfirmedSamples=a.receivedSamples-a.acceptedSamples;
        }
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
