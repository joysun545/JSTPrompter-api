// Mono 16 kHz PCM16. The ASR branch alone uses the existing 200 ms packet
// or negotiated 160 ms analysis window. The shared camera/recorder track is never modified.
class PromptPCM extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.adaptive = options?.processorOptions?.compact === true;
    this.size = this.adaptive && options.processorOptions.packetSamples === 2560 ? 2560 : 3200;
    this.packet = new Int16Array(this.size);
    this.count = 0;
    this.active = true;
    this.noise = .0006;
    this.stats = {samples:0, packets:0, emptyBlocks:0, emptyFrames:0, skippedFrames:0,
      inputPeak:0, outputPeak:0, clippedSamples:0, boostedPackets:0, maxGain:1, lastGain:1};
    this.port.onmessage = ({data}) => {
      if (data?.type !== 'flush' || !this.active) return;
      this.active = false;
      if (this.count) this.send(this.packet.slice(0, this.count));
      this.port.postMessage({type:'flushed', stats:this.stats});
    };
  }

  // Require several voiced 20 ms slices and a changing envelope. Avoid
  // boosting stationary room noise, low hum, isolated spikes and silence.
  gain(packet, peak) {
    if (!this.adaptive || packet.length<1600 || peak<.003 || peak>=.88) return 1;
    let min=1, max=0, power=0, voiced=0;
    const slices=Math.floor(packet.length/320);
    for(let i=0;i<slices;i++) {
      let energy=0, diff=0, prev=packet[i*320]/32768;
      for(let j=i*320;j<(i+1)*320;j++) {
        const v=packet[j]/32768;
        energy+=v*v; diff+=(v-prev)*(v-prev); prev=v;
      }
      const level=Math.sqrt(energy/320);
      power+=energy;
      min=Math.min(min,level);
      max=Math.max(max,level);
      if(level>=Math.max(.003, this.noise*2.4) && diff>.002*energy && diff<1.05*energy)
        voiced++;
    }
    const rms=Math.sqrt(power/(slices*320));
    if(max<min*1.45 || voiced<2) {
      if (rms<.009 && max<min*1.45) this.noise+=.12*(rms-this.noise);
      return 1;
    }
    if(rms<Math.max(.003, this.noise*2) || rms>=.027) return 1;
    return Math.min(3, .027/rms, .88/peak);
  }

  send(packet) {
    const s=this.stats;
    let peak=0;
    for(let i=0;i<packet.length;i++) peak=Math.max(peak,Math.abs(packet[i]));
    s.inputPeak=Math.max(s.inputPeak,peak/32768);
    const gain=this.gain(packet,peak/32768);
    if(gain>1) {
      // Taper both ends to unity over 4 ms. A loud packet never inherits gain.
      s.boostedPackets++;
      peak=0;
      for(let i=0;i<packet.length;i++) {
        const edge=Math.min(64,i,packet.length-1-i)/64;
        packet[i]=Math.round(packet[i]*(1+(gain-1)*edge));
        peak=Math.max(peak,Math.abs(packet[i]));
      }
    }
    s.outputPeak=Math.max(s.outputPeak,peak/32768);
    s.lastGain=gain; s.maxGain=Math.max(s.maxGain,gain);
    s.packets++; s.samples+=packet.length;
    this.port.postMessage(packet.buffer,[packet.buffer]);
    if(s.packets%10===0) this.port.postMessage({type:'levels',stats:s});
    this.count=0;
  }

  process(inputs,outputs) {
    if (!this.active) return true;
    const mono=inputs[0]?.[0];
    const n=mono?.length || outputs?.[0]?.[0]?.length || 0;
    if(typeof currentFrame==='number') {
      if(this.nextFrame!==undefined && currentFrame>this.nextFrame)
        this.stats.skippedFrames+=currentFrame-this.nextFrame;
      this.nextFrame=currentFrame+n;
    }
    if(!mono?.length) {
      this.stats.emptyBlocks++; this.stats.emptyFrames+=n;
      return true; // Never invent captured audio or stretch the timeline.
    }
    for(let i=0;i<mono.length;i++) {
      const v=mono[i];
      if(v>1 || v< -1) this.stats.clippedSamples++;
      this.packet[this.count++]=Math.round(Math.max(-1,Math.min(1,v))*(v<0?32768:32767));
      if(this.count===this.size) {
        this.send(this.packet);
        this.packet=new Int16Array(this.size);
      }
    }
    return true;
  }
}
registerProcessor('joysun-pcm',PromptPCM);
