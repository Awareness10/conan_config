# Backlog

Ordered by benefit, highest first. Priorities: encode/decode speed and GPU usage on
NVIDIA first, then debugging on machines without an NVIDIA GPU, then quality.
Effort: S (an hour or two), M (a day), L (several days).

1. **Benchmark: power and energy per frame** (S). NVML already gives power draw
   (`nvmlDeviceGetPowerUsage`) and clocks. Report average watts and joules per frame
   for encode and decode. It's the most direct "GPU usage" figure, and it differs
   more between codecs than utilization does.

2. **Benchmark: parallel streams (`--streams N`)** (S–M). One stream uses one NVENC
   engine: about 50% on two-engine cards (RTX 4070 Ti and up, RTX 4000 Ada). Run N
   pipelines at once and report total fps and fps per stream. This answers "how
   many 1080p/4K streams fit on this GPU", for each codec.

3. **Validate recent changes on RHEL 9 and the Jetson cross build** (M). Since the
   gst-plugins PR, these were only built on Arch: gst-rtsp-server, the GLib link
   fix, `GIO_MODULE_DIR`, `with_libav`, and the local ffmpeg and dav1d recipes.
   The `jetson-orin` cross build has never run. RHEL is where the packages are
   consumed.

4. **Benchmark: preset, tune and resolution sweeps** (S). `--presets p1,p4,p7`,
   `--tunes ...` and `--sizes 1280x720,1920x1080,3840x2160` in one run, so the
   speed/GPU trade-offs come out as one table. Earlier runs: p1 is about 3× p7.

5. **Benchmark: per-frame latency** (M). For live pipelines
   (`tune=ultra-low-latency`, `zerolatency`, no B-frames): time from input buffer to
   encoded output and to decoded frame, using GStreamer's latency tracer or
   pad probes. Throughput alone hides the encoder's buffering.

6. **Benchmark: input already in GPU memory** (S). The timed encode now includes
   uploading each frame from system memory. Add `cudaupload` ahead of the encoder
   and time only from there, to compare "frames from a camera/CPU" with "frames
   already on the GPU". It didn't matter for one 1080p stream, but it will with 4K
   and several streams.

7. **Jetson: plugin path and Orin codecs** (S–M).
   - The README tells Orin users to set
     `GST_PLUGIN_PATH_1_0=/usr/lib/aarch64-linux-gnu/gstreamer-1.0`. That folder
     also holds Ubuntu's GStreamer 1.20 plugins, which then load next to this
     package's 1.28 ones. Recommend a folder with symlinks to only `libgstnv*.so`
     instead.
   - Mention `nvvidconv` (system memory → NVMM) for feeding `nvv4l2h264enc`.
   - Add an Orin codec table to the benchmark (`nvv4l2h264enc`/`h265enc`/`av1enc`,
     `nvv4l2decoder`).

8. **`with_sw_codecs`: software encoders/decoders for machines without NVIDIA**
   (L). LGPL/BSD only, so it's allowed in release builds:
   - `openh264enc` (openh264, BSD)
   - `svtav1enc` (SVT-AV1, BSD + royalty-free patent licence)
   - `av1dec` (libaom, BSD)

   Each needs a local recipe. H.264/H.265 decoding already works with
   `with_libav`. The benchmark would get `--sw` to run the same comparison on the
   CPU. There's no LGPL/BSD software H.265 encoder in GStreamer.

9. **Real reference footage** (S–M). A small, fixed set of real sequences (e.g.
   the Xiph test media), downloaded with verified hashes by a script. Encode speed
   depends on content, and synthetic clips compress far below any useful bitrate.

10. **`with_gpl_codecs` (debug/benchmark only)** (M). `x264enc` (gst-plugins-ugly)
    and `x265enc`, for a fair software comparison of all three codecs:
    - `validate()` refuses `build_type=Release`;
    - the package licence becomes GPL-2.0-or-later whenever it's on.

    Low priority, because quality matters less than NVIDIA speed.

11. **VMAF** (M). A local libvmaf recipe (BSD-2-Clause-Patent) and
    `ffmpeg/*:with_vmaf`, for FFmpeg's `libvmaf` filter. It tracks perceived
    quality better than PSNR/SSIM/XPSNR, but quality is the lowest priority, and
    XPSNR already covers a perceptual metric.
