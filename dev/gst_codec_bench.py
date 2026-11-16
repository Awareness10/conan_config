#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "nvidia-ml-py"]
# ///
"""Benchmark H.264, H.265 and AV1 encode/decode on an NVIDIA GPU with GStreamer.

Every codec encodes the same raw NV12 clip (NVENC/NVDEC's native format) at the
same bitrate(s). For each run:
- encode: speed, CPU time, peak RSS, NVENC/GPU utilization, GPU memory, board power
  and energy per frame, bitrate
- decode: speed (frames stay in GPU memory), CPU, NVDEC utilization, GPU memory,
  board power and energy per frame
- quality: PSNR (Y and YUV 6:1:1) of the decoded frames against the clip, plus SSIM
  and XPSNR (luma, perceptually weighted) when an ffmpeg is on PATH
  (ffmpeg/*:programs=True, see below)

Speed comes from GStreamer's own "Execution ended after" time, which leaves out
process start and CUDA initialization. Utilization, clocks and the run's GPU memory
come from NVML, sampled every 50 ms. Power is the board's average over the run, from
NVML's energy counter; energy per frame is that power times the pipeline time,
divided by the frames. The GPU's idle power is measured once before any work, and
the JSON/CSV also give energy above idle (the part the pipeline added).

Run it in the gst-plugins run environment (gst-launch-1.0 and the plugins on PATH):

    conan install --requires=gst-plugins/1.28.9 --requires=ffmpeg/9.0.2 \
        -o "ffmpeg/*:shared=True" -o "ffmpeg/*:programs=True" \
        -g VirtualRunEnv --output-folder=build/gst-env
    source build/gst-env/conanrun.sh
    uv run dev/gst_codec_bench.py --input clip.mp4 --bitrates 2000,4000,8000

numpy and nvidia-ml-py come from the script metadata above: `uv run`, or run it
directly (./dev/gst_codec_bench.py). Started with plain `python` and without them,
it re-runs itself with uv.

Without --input the clip is synthetic (videotestsrc), which compresses unrealistically
well: use real footage for bitrate/quality comparisons. ffmpeg (for SSIM) needs
shared=True: the run environment leaves a static library's bin folder off PATH, and
then a system ffmpeg would be used. The header shows which one is.
"""

import argparse
import csv
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

try:
    import numpy as np
    import pynvml
except ImportError:
    # Started with plain python: uv installs the dependencies from the metadata.
    if shutil.which("uv") and not os.environ.get("GST_CODEC_BENCH_UV"):
        os.environ["GST_CODEC_BENCH_UV"] = "1"
        os.execvp("uv", ["uv", "run", "--quiet", "--script", __file__, *sys.argv[1:]])
    sys.exit(
        "needs numpy and nvidia-ml-py: run it with `uv run dev/gst_codec_bench.py`, "
        "or install them (pip install numpy nvidia-ml-py)"
    )

# name -> (encoder, parser, decoder). The encoders share preset/bitrate/rc-mode/...
CODECS = {
    "h264": ("nvh264enc", "h264parse", "nvh264dec"),
    "h265": ("nvh265enc", "h265parse", "nvh265dec"),
    "av1": ("nvav1enc", "av1parse", "nvav1dec"),
}


@dataclass
class Run:
    """One gst-launch-1.0 run, measured."""

    seconds: float = 0.0  # PLAYING -> EOS, from gst-launch-1.0
    wall: float = 0.0  # whole process, including startup
    cpu: float = 0.0  # user + system seconds
    max_rss_mb: float = 0.0
    gpu_util: float = 0.0  # mean %, over the run
    enc_util: float = 0.0
    dec_util: float = 0.0
    gpu_mem_mb: float = 0.0  # peak, this process only
    power_w: float = 0.0  # board, mean over the run (energy counter)
    video_mhz: float = 0.0  # mean NVENC/NVDEC clock
    graphics_mhz: float = 0.0


@dataclass
class Result:
    codec: str
    bitrate_kbps: int
    preset: str
    encode: Run = field(default_factory=Run)
    decode: Run = field(default_factory=Run)
    encode_fps: float = 0.0
    decode_fps: float = 0.0
    encode_mj_per_frame: float = 0.0  # board energy per frame, millijoules
    decode_mj_per_frame: float = 0.0
    encode_mj_per_frame_above_idle: float = 0.0
    decode_mj_per_frame_above_idle: float = 0.0
    actual_kbps: float = 0.0
    psnr_y: float = 0.0
    psnr_yuv: float = 0.0
    ssim: float | None = None  # all planes; None without ffmpeg
    xpsnr: float | None = None  # luma, dB; None without ffmpeg


class GpuSampler:
    """Samples NVML every 50 ms while a process runs; reads the energy counter at
    the start and end."""

    def __init__(self, nvml, handle):
        self.nvml, self.handle = nvml, handle
        self.samples, self.mem, self.pid = [], 0, None
        self.power_w = 0.0
        self._stop = threading.Event()

    def _process_mem(self):
        procs = []
        for query in (
            self.nvml.nvmlDeviceGetComputeRunningProcesses,
            self.nvml.nvmlDeviceGetGraphicsRunningProcesses,
        ):
            try:
                procs += query(self.handle)
            except self.nvml.NVMLError:
                pass
        return sum(p.usedGpuMemory or 0 for p in procs if p.pid == self.pid)

    def _loop(self):
        while not self._stop.is_set():
            util = self.nvml.nvmlDeviceGetUtilizationRates(self.handle)
            enc = self.nvml.nvmlDeviceGetEncoderUtilization(self.handle)[0]
            dec = self.nvml.nvmlDeviceGetDecoderUtilization(self.handle)[0]
            video = self.nvml.nvmlDeviceGetClockInfo(
                self.handle, self.nvml.NVML_CLOCK_VIDEO
            )
            gfx = self.nvml.nvmlDeviceGetClockInfo(
                self.handle, self.nvml.NVML_CLOCK_GRAPHICS
            )
            self.samples.append((util.gpu, enc, dec, video, gfx))
            self.mem = max(self.mem, self._process_mem())
            self._stop.wait(0.05)

    def __enter__(self):
        self._energy = self.nvml.nvmlDeviceGetTotalEnergyConsumption(self.handle)
        self._start = time.perf_counter()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        mj = self.nvml.nvmlDeviceGetTotalEnergyConsumption(self.handle) - self._energy
        self.power_w = mj / 1000 / (time.perf_counter() - self._start)

    def means(self):
        """Mean GPU, NVENC and NVDEC utilization (%), video and graphics clock (MHz)."""
        if not self.samples:
            return (0.0,) * 5
        return tuple(statistics.fmean(col) for col in zip(*self.samples))


def gst_launch(pipeline, sampler=None):
    """Runs gst-launch-1.0 -e <pipeline>; returns a Run (raises on failure)."""
    cmd = ["gst-launch-1.0", "-e", *pipeline.split()]
    start = time.perf_counter()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    if sampler:
        sampler.pid = proc.pid
        with sampler:
            output = proc.stdout.read()
            _, status, usage = os.wait4(proc.pid, 0)
    else:
        output = proc.stdout.read()
        _, status, usage = os.wait4(proc.pid, 0)
    wall = time.perf_counter() - start
    if os.waitstatus_to_exitcode(status) != 0 or "ERROR" in output:
        raise RuntimeError(f"gst-launch-1.0 failed:\n  {pipeline}\n{output}")
    m = re.search(r"Execution ended after (\d+):(\d+):(\d+\.\d+)", output)
    seconds = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else wall
    run = Run(
        seconds=seconds,
        wall=wall,
        cpu=usage.ru_utime + usage.ru_stime,
        max_rss_mb=usage.ru_maxrss / 1024,
    )
    if sampler:
        means = sampler.means()
        run.gpu_util, run.enc_util, run.dec_util = means[:3]
        run.video_mhz, run.graphics_mhz = means[3:]
        run.gpu_mem_mb = sampler.mem / 2**20
        run.power_w = sampler.power_w
    return run


def idle_power(nvml, handle, seconds=2.0, settle=30.0):
    """(watts, performance state): the GPU's board power while nothing runs.

    After any work the GPU stays in a high performance state for several seconds,
    which would inflate "idle" (45 W instead of 11 W on an RTX 4070 Ti SUPER). So it
    first waits, up to settle seconds, for the lowest state (P8).
    """
    deadline = time.monotonic() + settle
    while (
        nvml.nvmlDeviceGetPerformanceState(handle) < 8 and time.monotonic() < deadline
    ):
        time.sleep(0.5)
    pstate = nvml.nvmlDeviceGetPerformanceState(handle)
    start = nvml.nvmlDeviceGetTotalEnergyConsumption(handle)
    time.sleep(seconds)
    mj = nvml.nvmlDeviceGetTotalEnergyConsumption(handle) - start
    return mj / 1000 / seconds, pstate


def element_exists(name):
    return (
        subprocess.run(["gst-inspect-1.0", "--exists", name], check=False).returncode
        == 0
    )


def make_reference(args, path):
    """Writes args.frames raw NV12 frames (the clip every codec encodes)."""
    caps = (
        f"video/x-raw,format=NV12,width={args.width},height={args.height},"
        f"framerate={args.fps}/1"
    )
    if args.input:
        uri = Path(args.input).resolve().as_uri()
        src = (
            f"uridecodebin uri={uri} ! videoconvertscale ! videorate ! {caps} "
            f"! identity eos-after={args.frames}"
        )
    else:
        src = f"videotestsrc num-buffers={args.frames} pattern={args.pattern} ! {caps}"
    gst_launch(f"{src} ! filesink location={path}")
    frame = args.width * args.height * 3 // 2
    frames = path.stat().st_size // frame
    if frames < args.frames:
        sys.exit(f"the input gave only {frames} frames (asked for {args.frames})")


def psnr(ref_path, dec_path, width, height):
    """Mean per-frame PSNR of Y, and of Y/U/V weighted 6:1:1, in dB."""
    frame = width * height * 3 // 2
    ref = np.memmap(ref_path, dtype=np.uint8, mode="r")
    dec = np.memmap(dec_path, dtype=np.uint8, mode="r")
    n = min(ref.size, dec.size) // frame
    if n == 0:
        return 0.0, 0.0
    y = width * height
    ys, yuvs = [], []
    for i in range(n):
        r = ref[i * frame : (i + 1) * frame].astype(np.int32)
        d = dec[i * frame : (i + 1) * frame].astype(np.int32)
        err = (r - d) ** 2
        uv = err[y:]  # NV12: U and V interleaved after the Y plane
        mse = [err[:y].mean(), uv[0::2].mean(), uv[1::2].mean()]
        db = [99.0 if m == 0 else 10 * np.log10(255**2 / m) for m in mse]
        ys.append(db[0])
        yuvs.append((6 * db[0] + db[1] + db[2]) / 8)
    return float(np.mean(ys)), float(np.mean(yuvs))


def looped(source, sink, loops):
    """source played loops times in a row (GStreamer's concat), into sink."""
    branches = " ".join(f"{source} ! c." for _ in range(loops))
    return f"concat name=c ! {sink} {branches}"


def timed(args, source, sink, nvml, handle):
    """(median Run, frames per run): source repeated to last >= --min-seconds."""
    first = gst_launch(looped(source, sink, 1))  # warm-up, and gives the speed
    loops = max(1, min(100, math.ceil(args.min_seconds / max(first.seconds, 1e-3))))
    runs = [
        gst_launch(looped(source, sink, loops), GpuSampler(nvml, handle))
        for _ in range(args.repeat)
    ]
    return sorted(runs, key=lambda r: r.seconds)[len(runs) // 2], args.frames * loops


def ffmpeg_metrics(ref_path, dec_path, width, height):
    """(SSIM over all planes, XPSNR of luma in dB) from ffmpeg's ssim and xpsnr
    filters, in one pass; (None, None) without ffmpeg."""
    if not shutil.which("ffmpeg"):
        return None, None
    raw = ["-f", "rawvideo", "-pix_fmt", "nv12", "-s", f"{width}x{height}", "-i"]
    graph = "[0:v]split[d1][d2];[1:v]split[r1][r2];[d1][r1]ssim;[d2][r2]xpsnr"
    cmd = ["ffmpeg", "-hide_banner", "-nostats", *raw, str(dec_path), *raw]
    cmd += [str(ref_path), "-lavfi", graph, "-f", "null", "-"]
    out = subprocess.run(cmd, capture_output=True, text=True, check=False).stderr
    ssim = re.search(r"SSIM .* All:([\d.]+|inf)", out)
    xpsnr = re.search(r"XPSNR\s+y:\s*([\d.]+|inf)", out)
    if not (ssim and xpsnr):
        raise RuntimeError(f"ffmpeg ssim/xpsnr failed:\n{out}")
    return float(ssim[1]), float(xpsnr[1])


def energy(run, frames, idle_w):
    """(millijoules per frame, the same above idle) for a run of frames."""
    mj = 1000 * run.seconds / frames
    return run.power_w * mj, max(0.0, run.power_w - idle_w) * mj


def bench(args, codec, bitrate, ref, work, nvml, handle, idle_w):
    enc, parse, dec = CODECS[codec]
    raw = (
        f"filesrc location={ref} ! rawvideoparse format=nv12 width={args.width} "
        f"height={args.height} framerate={args.fps}/1"
    )
    encoder = (
        f"{enc} preset={args.preset} rc-mode={args.rc} bitrate={bitrate} "
        f"gop-size={args.gop} {args.enc_props} ! {parse}"
    )
    mkv = work / f"{codec}-{bitrate}.mkv"
    stream = f"filesrc location={mkv} ! matroskademux ! {parse}"
    result = Result(codec=codec, bitrate_kbps=bitrate, preset=args.preset)

    # One pass to a file: bitrate, quality, and the stream the decode runs use.
    gst_launch(f"{raw} ! queue ! {encoder} ! matroskamux ! filesink location={mkv}")
    result.actual_kbps = mkv.stat().st_size * 8 / 1000 / (args.frames / args.fps)
    if not args.no_quality:
        out = work / f"{codec}-{bitrate}.yuv"
        gst_launch(
            f"{stream} ! {dec} ! video/x-raw,format=NV12 ! filesink location={out}"
        )
        result.psnr_y, result.psnr_yuv = psnr(ref, out, args.width, args.height)
        result.ssim, result.xpsnr = ffmpeg_metrics(ref, out, args.width, args.height)
        out.unlink()

    # Timed runs: no muxing or file writing; decoded frames stay in GPU memory.
    result.encode, frames = timed(
        args, raw, f"queue ! {encoder} ! fakesink sync=false", nvml, handle
    )
    result.encode_fps = frames / result.encode.seconds
    result.encode_mj_per_frame, result.encode_mj_per_frame_above_idle = energy(
        result.encode, frames, idle_w
    )
    result.decode, frames = timed(
        args,
        stream,
        f"{dec} ! video/x-raw(memory:CUDAMemory) ! fakesink sync=false",
        nvml,
        handle,
    )
    result.decode_fps = frames / result.decode.seconds
    result.decode_mj_per_frame, result.decode_mj_per_frame_above_idle = energy(
        result.decode, frames, idle_w
    )
    return result


def print_table(results):
    """Speed and GPU usage first; quality last (YUV-PSNR is in the JSON/CSV)."""

    def side(fps, run, util, mj):
        return (
            f"{fps:>8.0f} {100 * run.cpu / run.seconds:>5.0f} {util:>6.0f} "
            f"{run.power_w:>5.0f} {mj:>6.1f} {run.gpu_mem_mb:>6.0f}"
        )

    def opt(value, fmt):
        return "-" if value is None else format(value, fmt)

    head = (
        f"{'codec':<5} {'kbps':>6} {'actual':>7} | "
        f"{'enc fps':>8} {'CPU%':>5} {'NVENC%':>6} {'W':>5} {'mJ/f':>6} {'GPU MB':>6} | "
        f"{'dec fps':>8} {'CPU%':>5} {'NVDEC%':>6} {'W':>5} {'mJ/f':>6} {'GPU MB':>6} | "
        f"{'PSNR-Y':>6} {'SSIM':>6} {'XPSNR':>6}"
    )
    print(head)
    print("-" * len(head))
    for r in results:
        print(
            f"{r.codec:<5} {r.bitrate_kbps:>6} {r.actual_kbps:>7.0f} | "
            f"{side(r.encode_fps, r.encode, r.encode.enc_util, r.encode_mj_per_frame)} | "
            f"{side(r.decode_fps, r.decode, r.decode.dec_util, r.decode_mj_per_frame)} | "
            f"{r.psnr_y:>6.2f} {opt(r.ssim, '.4f'):>6} {opt(r.xpsnr, '.2f'):>6}"
        )
    print(
        "\nW: board power, mean over the run. mJ/f: board energy per frame "
        "(W x pipeline time / frames)."
    )


def main():
    p = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--input", help="video file to take frames from (default: synthetic)"
    )
    p.add_argument(
        "--pattern", default="ball", help="videotestsrc pattern (default: ball)"
    )
    p.add_argument("--codecs", default="h264,h265,av1")
    p.add_argument("--bitrates", default="4000", help="kbit/s, comma-separated")
    p.add_argument("--width", type=int, default=1920)
    p.add_argument("--height", type=int, default=1080)
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--frames", type=int, default=600)
    p.add_argument("--preset", default="p4", help="p1 (fastest) .. p7 (best)")
    p.add_argument("--rc", default="cbr", help="rc-mode (cbr, vbr, constqp)")
    p.add_argument("--gop", type=int, default=60, help="frames between keyframes")
    p.add_argument(
        "--enc-props",
        default="",
        help='extra encoder properties, e.g. "tune=ultra-low-latency"',
    )
    p.add_argument(
        "--repeat", type=int, default=3, help="runs per step; the median is reported"
    )
    p.add_argument(
        "--min-seconds",
        type=float,
        default=2.0,
        help="timed runs repeat the clip to last at least this long (NVML needs ~1 s+)",
    )
    p.add_argument(
        "--no-quality", action="store_true", help="skip the PSNR/SSIM/XPSNR pass"
    )
    p.add_argument(
        "--workdir", help="for the clip and outputs (default: a temporary folder)"
    )
    p.add_argument(
        "--keep", action="store_true", help="keep the clip and encoded files"
    )
    p.add_argument("--json", help="write the results to this JSON file")
    p.add_argument("--csv", help="write the results to this CSV file")
    args = p.parse_args()

    if (
        not shutil.which("gst-launch-1.0")
        or "GST_PLUGIN_SYSTEM_PATH_1_0" not in os.environ
    ):
        sys.exit(
            "gst-launch-1.0 from gst-plugins isn't on PATH. Set up its run "
            "environment first (see the README):\n\n"
            "  conan install --requires=gst-plugins/1.28.9 --requires=ffmpeg/9.0.2 \\\n"
            '      -o "ffmpeg/*:shared=True" -o "ffmpeg/*:programs=True" \\\n'
            "      -g VirtualRunEnv --output-folder=build/gst-env\n"
            "  source build/gst-env/conanrun.sh"
        )
    codecs = [c.strip() for c in args.codecs.split(",")]
    if unknown := [c for c in codecs if c not in CODECS]:
        sys.exit(f"unknown codec(s): {', '.join(unknown)} (known: {', '.join(CODECS)})")
    missing = [e for c in codecs for e in CODECS[c] if not element_exists(e)]
    if missing:
        sys.exit(
            f"missing GStreamer elements (no NVIDIA driver?): {', '.join(missing)}"
        )

    pynvml.nvmlInit()
    handle = pynvml.nvmlDeviceGetHandleByIndex(0)  # the nv* elements' default GPU
    gpu = pynvml.nvmlDeviceGetName(handle)
    driver = pynvml.nvmlSystemGetDriverVersion()

    work = Path(args.workdir or tempfile.mkdtemp(prefix="gst-bench-"))
    work.mkdir(parents=True, exist_ok=True)
    ref = work / "reference.yuv"
    try:
        source = args.input or f"videotestsrc pattern={args.pattern} (synthetic)"
        idle_w, pstate = idle_power(pynvml, handle)
        settled = (
            "" if pstate >= 8 else f" (still in P{pstate} after 30 s: likely high)"
        )
        print(f"GPU: {gpu}, driver {driver}, idle {idle_w:.1f} W{settled}")
        if not args.no_quality:
            ffmpeg = shutil.which("ffmpeg") or "no ffmpeg on PATH, skipped"
            print(f"SSIM/XPSNR: {ffmpeg}")
        print(
            f"Clip: {source}, {args.width}x{args.height} @ {args.fps} fps, "
            f"{args.frames} frames; preset {args.preset}, rc {args.rc}, "
            f"gop {args.gop}; timed runs repeat the clip to >= {args.min_seconds:g} s, "
            f"median of {args.repeat}"
        )
        make_reference(args, ref)
        results = []
        for bitrate in (int(b) for b in args.bitrates.split(",")):
            for codec in codecs:
                print(f"  {codec} @ {bitrate} kbit/s ...", flush=True)
                results.append(
                    bench(args, codec, bitrate, ref, work, pynvml, handle, idle_w)
                )
        print()
        print_table(results)
        if any(r.actual_kbps < 0.5 * r.bitrate_kbps for r in results):
            print(
                "\nNote: some streams used well under the target bitrate: the clip is "
                "too easy to compress for a fair comparison (use --input with real footage)."
            )
        meta = {
            "gpu": gpu,
            "driver": driver,
            "idle_w": idle_w,
            "source": source,
            **vars(args),
        }
        if args.json:
            data = {"meta": meta, "results": [asdict(r) for r in results]}
            Path(args.json).write_text(json.dumps(data, indent=2))
        if args.csv:
            with open(args.csv, "w", newline="") as f:
                rows = [
                    {
                        **{
                            k: v
                            for k, v in asdict(r).items()
                            if k not in ("encode", "decode")
                        },
                        **{f"encode_{k}": v for k, v in asdict(r.encode).items()},
                        **{f"decode_{k}": v for k, v in asdict(r.decode).items()},
                    }
                    for r in results
                ]
                writer = csv.DictWriter(f, fieldnames=rows[0].keys())
                writer.writeheader()
                writer.writerows(rows)
    finally:
        pynvml.nvmlShutdown()
        if args.keep:
            print(f"\nFiles kept in {work}")
        elif not args.workdir:
            shutil.rmtree(work, ignore_errors=True)
        else:
            ref.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
