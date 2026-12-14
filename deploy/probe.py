"""Short synthetic streaming workload, without an HTTP listener or user data."""
import resource
from time import perf_counter

from server import make_service


def measure(service):
    try:
        service.prepare()
        lines = ["清晨的风", "吹过树梢"]
        sid = service.start(lines, alignment_lines=lines)["id"]
        # Same 16 kHz PCM16 input framing as the browser. No actual microphone.
        pcm = b"\x00\x08\x00\xf8" * 1600
        windows = []
        for index in range(6):
            started = perf_counter()
            for offset in range(3):
                result = service.audio(sid, index * 3 + offset, pcm)
            if not result["inference_update"]:
                raise RuntimeError("模型未按 600 ms 窗口推理。")
            windows.append(round(1000 * (perf_counter() - started), 1))
        final = service.stop(sid)
        if final.get("error") or not final.get("final"):
            raise RuntimeError("尾包推理失败。")
        return windows
    finally:
        service.close()


if __name__ == "__main__":
    timings = measure(make_service())
    print("模型进程峰值 RSS (MiB)", round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024))
    print("每 600 ms 音频的计算耗时 (ms)，首项含冷启动", timings)
    if max(timings[1:]) >= 600:
        print("注意，预热后存在耗时达到 600 ms 的窗口，建议暂缓开放。")
