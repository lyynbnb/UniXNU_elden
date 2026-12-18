#!/usr/bin/env python3
"""Build elden-gpu-bench-s25 on CiscoMac:
  - 21/21 pixel_regression.m (native IOSurfaceCreate + CoreImage + UBWC + Atlas + FS_PREFETCH)
  - 6 identical GPU benchmarks + real-time PSO_STATS (fullRegs/halfRegs/maxWaves/threadsizeMode)
  - Live UFS 4.0 sequential read benchmark (64 MiB F_NOCACHE direct read -> MB/s)
"""
import hashlib, json, pathlib, re, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
OUT24 = BASE / "_out_w51s24"
OUT25 = BASE / "_out_w51s25"
OUT25.mkdir(parents=True, exist_ok=True)

src = (OUT24 / "elden_gpu_bench_and_pixreg_s24.mm").read_text("utf-8")

# Add helper to print PSO stats (_nmv2StatsString) for fp32_fma and fp16_fma
helper = """
static void log_pso_stats(const char *tag, id pso) {
    SEL sel = NSSelectorFromString(@"_nmv2StatsString");
    if (pso && [pso respondsToSelector:sel]) {
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Warc-performSelector-leaks"
        NSString *s = [pso performSelector:sel];
#pragma clang diagnostic pop
        if (s) bench_log("PSO_STATS %s %s\\n", tag, s.UTF8String);
    }
}

static void run_ufs_seq_bench(void) {
    // 64 MiB F_NOCACHE sequential read probe on /private/var/tmp (110 GiB APFS Data on UFS 4.0)
    const char *path = "/private/var/tmp/elden_ufs_seq64m.bin";
    const size_t chunk = 4u * 1024u * 1024u;
    const size_t total = 64u * 1024u * 1024u;
    uint8_t *buf = (uint8_t *)malloc(chunk);
    if (!buf) return;
    for (size_t i = 0; i < chunk; i += 4096) buf[i] = (uint8_t)(i >> 12);
    int fd = open(path, O_CREAT | O_TRUNC | O_RDWR, 0600);
    if (fd < 0) { free(buf); bench_log("BENCH_UFS_SEQ open_err=%d\\n", errno); return; }
    (void)fcntl(fd, F_NOCACHE, 1);
    bool wok = true;
    for (size_t off = 0; off < total; off += chunk) {
        if (write(fd, buf, chunk) != (ssize_t)chunk) { wok = false; break; }
    }
    (void)fsync(fd);
    close(fd);
    if (!wok) { unlink(path); free(buf); bench_log("BENCH_UFS_SEQ write_err\\n"); return; }

    double best_mbps = 0.0, sum_mbps = 0.0;
    uint64_t csum = 0;
    for (int run = 0; run < 3; ++run) {
        int rfd = open(path, O_RDONLY);
        if (rfd < 0) break;
        (void)fcntl(rfd, F_NOCACHE, 1);
        uint64_t t0 = now_ns();
        size_t got = 0;
        while (got < total) {
            ssize_t n = read(rfd, buf, chunk);
            if (n <= 0) break;
            csum += buf[0];
            got += (size_t)n;
        }
        uint64_t t1 = now_ns();
        close(rfd);
        double sec = (double)(t1 - t0) / 1e9;
        double mbps = (sec > 0.0) ? ((double)got / (1024.0 * 1024.0)) / sec : 0.0;
        if (mbps > best_mbps) best_mbps = mbps;
        sum_mbps += mbps;
    }
    unlink(path);
    free(buf);
    bench_log("BENCH_UFS_SEQ peak_mbps=%.1f avg_mbps=%.1f csum=%llu\\n",
              best_mbps, sum_mbps / 3.0, (unsigned long long)csum);
}
"""

assert "static void bench_log(" in src
src = src.replace("#include <unistd.h>\n", "#include <unistd.h>\n#include <errno.h>\n", 1)
assert "int main(" in src
src = src.replace("int main(", helper + "\nint main(", 1)
# Hook log_pso_stats right after fp32_fma and fp16_fma PSO creation
old_fp32 = """            id<MTLFunction> fn = [lib newFunctionWithName:@"fp32_fma"];
            id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];"""
assert old_fp32 in src, "fp32_fma PSO pattern not found"
src = src.replace(
    old_fp32,
    old_fp32 + '\n            log_pso_stats("fp32_fma", pso);',
    1,
)
old_fp16 = """            id<MTLFunction> fn = [lib newFunctionWithName:@"fp16_fma"];
            id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];"""
assert old_fp16 in src, "fp16_fma PSO pattern not found"
src = src.replace(
    old_fp16,
    old_fp16 + '\n            log_pso_stats("fp16_fma", pso);',
    1,
)
# Add 10-iter phase breakdown right after BENCH fence (without altering BENCH fence itself!)
old_fence = """                bench_log("BENCH fence p50=%.1f avg=%.1f min=%.1f p95=%.1f\\n",
                          st.p50_ms * 1000.0, st.avg_ms * 1000.0, st.min_ms * 1000.0, st.p95_ms * 1000.0);"""
assert old_fence in src, "BENCH fence pattern not found"
phase_probe = old_fence + """
                double enc_sum = 0.0, com_sum = 0.0, wt_sum = 0.0;
                for (int pi = 0; pi < 20; ++pi) {
                    @autoreleasepool {
                        uint64_t pt0 = now_ns();
                        id<MTLCommandBuffer> pcb = [q commandBuffer];
                        id<MTLComputeCommandEncoder> penc = [pcb computeCommandEncoder];
                        [penc setComputePipelineState:pso];
                        [penc setBuffer:buf offset:0 atIndex:0];
                        [penc dispatchThreadgroups:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)];
                        [penc endEncoding];
                        uint64_t pt1 = now_ns();
                        [pcb commit];
                        uint64_t pt2 = now_ns();
                        [pcb waitUntilCompleted];
                        uint64_t pt3 = now_ns();
                        enc_sum += (double)(pt1 - pt0) / 1e3;
                        com_sum += (double)(pt2 - pt1) / 1e3;
                        wt_sum  += (double)(pt3 - pt2) / 1e3;
                    }
                }
                bench_log("BENCH_FENCE_PHASE enc=%.1f commit=%.1f wait=%.1f total=%.1f\\n",
                          enc_sum / 20.0, com_sum / 20.0, wt_sum / 20.0, (enc_sum + com_sum + wt_sum) / 20.0);"""
src = src.replace(old_fence, phase_probe, 1)
# Hook run_ufs_seq_bench() right before final BENCH_DONE
assert 'BENCH_DONE' in src
src = src.replace(
    'bench_log("BENCH_DONE',
    'run_ufs_seq_bench();\n        bench_log("BENCH_DONE',
    1,
)

comb_mm = OUT25 / "elden_gpu_bench_and_pixreg_s25.mm"
comb_mm.write_text(src, encoding="utf-8")

SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
bench_o = OUT25 / "elden_gpu_bench_and_pixreg_s25.o"
comb_bin = OUT25 / "elden-gpu-bench-s25"

subprocess.run([
    CLANGXX, "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2", "-fobjc-arc", "-std=c++20",
    "-I", str(OUT24),
    "-c", str(comb_mm), "-o", str(bench_o),
], check=True)
subprocess.run([
    CLANGXX, "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2",
    str(bench_o), str(OUT24 / "pixreg_21_ios.o"), "-o", str(comb_bin),
    "-framework", "Foundation", "-framework", "Metal",
    "-framework", "IOSurface", "-framework", "CoreImage",
    "-framework", "QuartzCore", "-framework", "CoreGraphics",
], check=True)
subprocess.run([
    "codesign", "--force", "--sign", "-", "--pagesize", "4096",
    "--entitlements", str(OUT24 / "bench_entitlements_s24.plist"),
    "--identifier", "org.blu-sharky.adrenoprobed",
    str(comb_bin),
], check=True)
subprocess.run(["codesign", "--verify", "--strict", str(comb_bin)], check=True)
cs_out = subprocess.check_output(["codesign", "-dvvv", str(comb_bin)], stderr=subprocess.STDOUT, text=True)
cdhash = re.search(r"CDHash=([0-9a-f]{40})", cs_out).group(1)
sha = hashlib.sha256(comb_bin.read_bytes()).hexdigest()
summary = {"bin": "elden-gpu-bench-s25", "size": comb_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT25 / "bench_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("BENCH_S25_SUMMARY:", json.dumps(summary), flush=True)
