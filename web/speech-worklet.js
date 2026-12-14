// Mono 16 kHz PCM16, 200 ms transport packets. The backend assembles 600 ms.
class PromptPCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.packet = new Int16Array(3200);
    this.count = 0;
    this.active = true;
    this.port.onmessage = ({data}) => {
      if (data?.type !== "flush") return;
      // MessagePort preserves ordering: all complete packets and the exact
      // partial tail reach the uploader before the flush acknowledgement.
      this.active = false;
      if (this.count) {
        const tail = this.packet.slice(0, this.count);
        this.port.postMessage(tail.buffer, [tail.buffer]);
        this.count = 0;
      }
      this.port.postMessage({type: "flushed"});
    };
  }
  process(inputs) {
    const mono = inputs[0]?.[0];
    if (!mono || !this.active) return true;
    for (const sample of mono) {
      this.packet[this.count++] = Math.round(Math.max(-1, Math.min(1, sample)) * (sample < 0 ? 32768 : 32767));
      if (this.count === this.packet.length) {
        this.port.postMessage(this.packet.buffer, [this.packet.buffer]);
        this.packet = new Int16Array(3200);
        this.count = 0;
      }
    }
    return true;
  }
}
registerProcessor("joysun-pcm", PromptPCM);
