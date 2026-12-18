#!/usr/bin/env python3
"""Build elden-gpu-bench-s29 on CiscoMac (test image ONLY; production images stay clean):
  - Startup wait shortened from 20s -> 10s so full 21/21 PIXREG + 6-metric GPU bench + UFS 64MiB seq
    read execute while screen is 100% ON (state=8 level=750, full CPU/GPU clocks).
  - After the default W51-S29 screen-on run, posix_spawns itself with `--ab-child <TAG>` for each
    of the 4 non-GMEM Goal 1/4 opt-in switches (G1-03a NM_A830_LDG_A=1, G1-03b NM_A830_MUTABLE_UBWC=1,
    G1-03d NM_V2_BIG_SLAB_ARENA=1, G1-03e NM_V2_RING0_ISOLATION=1), verifying 21/21 PIXREG +
    mem64m / part65k / pbr1080 / fence in a clean subprocess per toggle in ONE single boot.
"""
import hashlib, json, pathlib, re, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
OUT24 = BASE / "_out_w51s24"
OUT25 = BASE / "_out_w51s25"
OUT29 = BASE / "_out_w51s29"
OUT29.mkdir(parents=True, exist_ok=True)

src = (OUT25 / "elden_gpu_bench_and_pixreg_s25.mm").read_text("utf-8")

# 1. Include spawn.h & sys/wait.h
assert "#include <errno.h>\n" in src
src = src.replace(
    "#include <errno.h>\n",
    "#include <errno.h>\n#include <spawn.h>\n#include <sys/wait.h>\nextern char **environ;\n",
    1,
)

# 2. Add AB child mode & parent spawner helpers right before `int main(`
ab_helpers = r'''
static int run_ab_child(const char *tag) {
    id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
    if (!dev) { bench_log("AB_RESULT %s status=FAIL_NO_DEV\n", tag); return 1; }
    NSError *err = nil;
    id<MTLLibrary> lib = [dev newLibraryWithSource:kBenchMSL options:nil error:&err];
    if (!lib) { bench_log("AB_RESULT %s status=FAIL_MSL\n", tag); return 2; }
    id<MTLCommandQueue> q = [dev newCommandQueue];
    if (!q) { bench_log("AB_RESULT %s status=FAIL_QUEUE\n", tag); return 3; }

    int pr_rc = run_pixel_regression_21(dev, q, bench_log);

    double mem_gbps = 0.0, part_mp = 0.0, pbr_fps = 0.0, fence_us = 0.0;
    // mem64m (15 iters)
    {
        id<MTLFunction> fn = [lib newFunctionWithName:@"mem_copy"];
        id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
        if (pso) {
            const NSUInteger copySz = 64ULL * 1024ULL * 1024ULL;
            id<MTLBuffer> s = [dev newBufferWithLength:copySz options:MTLResourceStorageModePrivate];
            id<MTLBuffer> d = [dev newBufferWithLength:copySz options:MTLResourceStorageModePrivate];
            if (s && d) {
                uint32_t nVec4 = (uint32_t)(copySz / 16ULL);
                struct stats st = run_compute_metal(q, pso, @[s, d], &nVec4, sizeof(nVec4), nVec4 / 256u, 256, 3, 15);
                mem_gbps = (128.0 / 1024.0) / (st.p50_ms / 1000.0);
            }
        }
    }
    // part65k (20 iters)
    {
        id<MTLFunction> fn = [lib newFunctionWithName:@"particles"];
        id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
        if (pso) {
            const uint32_t PCOUNT = 65536u;
            id<MTLBuffer> posB = [dev newBufferWithLength:(NSUInteger)PCOUNT * 16ULL options:MTLResourceStorageModeShared];
            id<MTLBuffer> velB = [dev newBufferWithLength:(NSUInteger)PCOUNT * 16ULL options:MTLResourceStorageModeShared];
            if (posB && velB) {
                struct { float dt; float time; uint32_t count; uint32_t substeps; } ppc = { 0.008333f, 1.5f, PCOUNT, 8u };
                struct stats st = run_compute_metal(q, pso, @[posB, velB], &ppc, sizeof(ppc), PCOUNT / 256u, 256, 3, 20);
                part_mp = (65536.0 * 8.0 / 1e6) / (st.p50_ms / 1000.0);
            }
        }
    }
    // pbr1080 (15 iters)
    {
        MTLRenderPipelineDescriptor *rpd = [[MTLRenderPipelineDescriptor alloc] init];
        rpd.vertexFunction = [lib newFunctionWithName:@"pbr_vert"];
        rpd.fragmentFunction = [lib newFunctionWithName:@"pbr_frag"];
        rpd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
        id<MTLRenderPipelineState> rpso = [dev newRenderPipelineStateWithDescriptor:rpd error:&err];
        if (rpso) {
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                          width:1920 height:1080 mipmapped:NO];
            td.usage = MTLTextureUsageRenderTarget;
            td.storageMode = MTLStorageModePrivate;
            id<MTLTexture> rt = [dev newTextureWithDescriptor:td];
            struct { float v[4]; } pc = {{ 1.25f, 1920.0f, 1080.0f, 3.0f }};
            auto runPbr = ^double(void) {
                @autoreleasepool {
                    uint64_t t0 = now_ns();
                    id<MTLCommandBuffer> cb = [q commandBuffer];
                    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
                    rp.colorAttachments[0].texture = rt;
                    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
                    rp.colorAttachments[0].storeAction = MTLStoreActionStore;
                    rp.colorAttachments[0].clearColor = MTLClearColorMake(0.05, 0.06, 0.09, 1.0);
                    id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rp];
                    [enc setRenderPipelineState:rpso];
                    [enc setFragmentBytes:&pc length:sizeof(pc) atIndex:0];
                    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
                    [enc endEncoding];
                    [cb commit];
                    [cb waitUntilCompleted];
                    uint64_t t1 = now_ns();
                    return (double)(t1 - t0) / 1e6;
                }
            };
            for (int i = 0; i < 3; i++) (void)runPbr();
            double samples[15];
            for (int i = 0; i < 15; i++) samples[i] = runPbr();
            struct stats st = calc_stats(samples, 15);
            pbr_fps = 1000.0 / st.p50_ms;
        }
    }
    // fence (40 iters)
    {
        id<MTLFunction> fn = [lib newFunctionWithName:@"noop_k"];
        id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
        if (pso) {
            id<MTLBuffer> buf = [dev newBufferWithLength:256 options:MTLResourceStorageModePrivate];
            struct stats st = run_compute_metal(q, pso, @[buf], NULL, 0, 1, 1, 5, 40);
            fence_us = st.p50_ms * 1000.0;
        }
    }
    bench_log("AB_RESULT %s pr_rc=%d mem=%.2f part=%.1f pbr=%.1f fence=%.1f\n",
              tag, pr_rc, mem_gbps, part_mp, pbr_fps, fence_us);
    return pr_rc;
}

static void run_optin_ab_sweep(const char *self_path) {
    struct AbCase { const char *tag; const char *env_kv; };
    static const AbCase kCases[] = {
        { "G1-03a_LDG_A",    "NM_A830_LDG_A=1" },
        { "G1-03b_MUT_UBWC", "NM_A830_MUTABLE_UBWC=1" },
        { "G1-03d_BIG_SLAB", "NM_V2_BIG_SLAB_ARENA=1" },
        { "G1-03e_RING0",    "NM_V2_RING0_ISOLATION=1" },
    };
    for (size_t i = 0; i < sizeof(kCases) / sizeof(kCases[0]); ++i) {
        const char *tag = kCases[i].tag;
        const char *kv = kCases[i].env_kv;
        // Copy current environ + append toggle
        size_t n = 0;
        while (environ && environ[n]) ++n;
        char **cenv = (char **)calloc(n + 2, sizeof(char *));
        for (size_t j = 0; j < n; ++j) cenv[j] = environ[j];
        cenv[n] = (char *)kv;
        cenv[n + 1] = NULL;
        char *cargv[] = { (char *)self_path, (char *)"--ab-child", (char *)tag, NULL };
        pid_t pid = 0;
        int rc = posix_spawn(&pid, self_path, NULL, NULL, cargv, cenv);
        free(cenv);
        if (rc != 0) {
            bench_log("AB_SPAWN_ERR %s rc=%d\n", tag, rc);
            continue;
        }
        int status = 0;
        (void)waitpid(pid, &status, 0);
        bench_log("AB_WAIT %s pid=%d status=0x%x\n", tag, (int)pid, status);
    }
}
'''

assert "int main(int argc, char **argv) {" in src
src = src.replace("int main(int argc, char **argv) {", ab_helpers + "\nint main(int argc, char **argv) {", 1)

# 3. Handle `--ab-child <TAG>` early in main() and shorten parent wait to 10s (screen ON!)
old_main_head = """        (void)argc; (void)argv;
        gConsoleFd = open("/dev/console", O_WRONLY | O_NOCTTY);
        gOutFile = fopen("/private/var/tmp/elden_gpu_bench_metal.log", "w");
        init_iokit_probe();
        lift_jetsam_limit();
        // Also verify we got lifted by passing bench_log before allocating buffers!
        bench_log("BENCH_START jetsam_lifted wait=20s\\n");
        sleep(20);"""

new_main_head = """        gConsoleFd = open("/dev/console", O_WRONLY | O_NOCTTY);
        const bool is_ab = (argc >= 3 && strcmp(argv[1], "--ab-child") == 0);
        gOutFile = fopen("/private/var/tmp/elden_gpu_bench_metal.log", is_ab ? "a" : "w");
        init_iokit_probe();
        lift_jetsam_limit();
        if (is_ab) {
            int arc = run_ab_child(argv[2]);
            if (gOutFile) fclose(gOutFile);
            if (gConsoleFd >= 0) close(gConsoleFd);
            return arc;
        }
        // Wait 10s so SpringBoard + #0 boot-auto-wake turn screen ON (state=8) while well before state=11 sleep!
        bench_log("BENCH_START jetsam_lifted wait=10s\\n");
        sleep(10);"""

assert old_main_head in src, "main head anchor not found"
src = src.replace(old_main_head, new_main_head, 1)

# 4. Invoke run_optin_ab_sweep right after run_ufs_seq_bench() and before BENCH_DONE
old_tail = '        run_ufs_seq_bench();\n        bench_log("BENCH_DONE status=PASS\\n");'
new_tail = '        run_ufs_seq_bench();\n        run_optin_ab_sweep((argc > 0 && argv[0]) ? argv[0] : "/usr/libexec/adrenoprobed");\n        bench_log("BENCH_DONE status=PASS\\n");'
assert old_tail in src, "tail anchor not found"
src = src.replace(old_tail, new_tail, 1)

comb_mm = OUT29 / "elden_gpu_bench_and_pixreg_s29.mm"
comb_mm.write_text(src, encoding="utf-8")

SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
bench_o = OUT29 / "elden_gpu_bench_and_pixreg_s29.o"
comb_bin = OUT29 / "elden-gpu-bench-s29"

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
summary = {"bin": "elden-gpu-bench-s29", "size": comb_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT29 / "bench_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("BENCH_S29_SUMMARY:", json.dumps(summary), flush=True)
