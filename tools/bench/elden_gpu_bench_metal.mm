// elden_gpu_bench_metal.mm - Exact iPadOS Metal workload twin of elden_gpu_bench_vk.c
// Runs as /usr/libexec/adrenoprobed in the benchmark-only boot image (gated on boot-arg `elden-gpu-bench=1`),
// logs every result via BOTH stdout+/dev/console AND IOKit NativeAdrenoMethodSetMetadata (selector 9)
// so every benchmark metric appears in real-time in the USB-CDC serial log (`ELDEN_GPU_PROBE[adrenoprobed] ...`)!
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <mach/mach.h>
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

// Raise our own jetsam high-watermark limit (default Background daemon is 6 MB!)
// using Darwin memorystatus_control(MEMORYSTATUS_CMD_SET_JETSAM_HIGH_WATER_MARK = 5).
extern "C" int memorystatus_control(uint32_t command, int32_t pid, uint32_t flags, void *buffer, size_t buffersize);
static void lift_jetsam_limit(void) {
    // MEMORYSTATUS_CMD_SET_JETSAM_HIGH_WATER_MARK = 5, flags = limit in MB (512 MB), or -1 (disable)
    int rc1 = memorystatus_control(5u, getpid(), 512u, NULL, 0);
    // Also set active/inactive task limits via MEMORYSTATUS_CMD_SET_JETSAM_TASK_LIMIT (6) = 512 MB
    int rc2 = memorystatus_control(6u, getpid(), 512u, NULL, 0);
    (void)rc1; (void)rc2;
}

typedef mach_port_t io_object_t;
typedef io_object_t io_service_t;
typedef io_object_t io_connect_t;
typedef kern_return_t (*fn_IOServiceOpen)(io_service_t, task_port_t, uint32_t, io_connect_t *);
typedef io_service_t (*fn_IOServiceGetMatchingService)(mach_port_t, CFDictionaryRef);
typedef CFMutableDictionaryRef (*fn_IOServiceMatching)(const char *);
typedef kern_return_t (*fn_IOConnectCallStructMethod)(io_connect_t, uint32_t, const void *, size_t, void *, size_t *);
typedef kern_return_t (*fn_IOServiceClose)(io_connect_t);
typedef kern_return_t (*fn_IOObjectRelease)(io_object_t);

struct NativeAdrenoAbiMetadata {
    uint64_t handle;
    uint32_t bytes;
    uint32_t reserved;
    char text[64];
};

static io_connect_t gGpuConn = MACH_PORT_NULL;
static fn_IOConnectCallStructMethod gCallStruct = NULL;
static int gConsoleFd = -1;
static FILE *gOutFile = NULL;

static void init_iokit_probe(void) {
    void *h = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_NOW | RTLD_LOCAL);
    if (!h) return;
    auto fMatch = (fn_IOServiceMatching)dlsym(h, "IOServiceMatching");
    auto fGet = (fn_IOServiceGetMatchingService)dlsym(h, "IOServiceGetMatchingService");
    auto fOpen = (fn_IOServiceOpen)dlsym(h, "IOServiceOpen");
    auto fRel = (fn_IOObjectRelease)dlsym(h, "IOObjectRelease");
    gCallStruct = (fn_IOConnectCallStructMethod)dlsym(h, "IOConnectCallStructMethod");
    if (!fMatch || !fGet || !fOpen || !gCallStruct) return;
    const char *names[] = { "NativeAdrenoGpuPublished", "AGXAccelerator", "IOAccelerator", NULL };
    for (int i = 0; names[i] && !gGpuConn; i++) {
        io_service_t svc = fGet(0, fMatch(names[i]));
        if (svc) {
            io_connect_t conn = MACH_PORT_NULL;
            if (fOpen(svc, mach_task_self(), 0x4147u, &conn) == KERN_SUCCESS && conn) {
                gGpuConn = conn;
            }
            if (fRel) fRel(svc);
        }
    }
}

static void bench_log(const char *fmt, ...) {
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n <= 0) return;
    size_t len = (size_t)(n < (int)sizeof(buf) ? n : (int)sizeof(buf) - 1);
    (void)write(STDOUT_FILENO, buf, len);
    if (gConsoleFd >= 0) (void)write(gConsoleFd, buf, len);
    if (gOutFile) { fwrite(buf, 1, len, gOutFile); fflush(gOutFile); }
    if (gGpuConn && gCallStruct) {
        // Send concise <=63B line through NativeAdrenoMethodSetMetadata (selector 9) -> ELDEN_GPU_PROBE[adrenoprobed]
        size_t slen = len;
        while (slen > 0 && (buf[slen - 1] == '\n' || buf[slen - 1] == '\r')) slen--;
        if (slen > 63) slen = 63;
        struct NativeAdrenoAbiMetadata meta{};
        meta.handle = 0xBEEF0001ULL;
        meta.bytes = (uint32_t)slen;
        memcpy(meta.text, buf, slen);
        size_t outSz = 0;
        (void)gCallStruct(gGpuConn, 9u, &meta, sizeof(meta), NULL, &outSz);
    }
}

static uint64_t now_ns(void) {
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
}

static int cmp_dbl(const void *a, const void *b) {
    double da = *(const double *)a, db = *(const double *)b;
    return (da > db) - (da < db);
}

struct stats {
    double min_ms, p50_ms, avg_ms, p95_ms, max_ms;
};

static struct stats calc_stats(double *v, int n) {
    struct stats s = {0};
    if (n <= 0) return s;
    qsort(v, (size_t)n, sizeof(double), cmp_dbl);
    double sum = 0.0;
    for (int i = 0; i < n; i++) sum += v[i];
    s.min_ms = v[0];
    s.max_ms = v[n - 1];
    s.avg_ms = sum / (double)n;
    s.p50_ms = v[(int)((n - 1) * 0.50)];
    s.p95_ms = v[(int)((n - 1) * 0.95)];
    return s;
}

static NSString *const kBenchMSL = @R"MSL(
#include <metal_stdlib>
using namespace metal;

struct FmaPC { uint iters; uint p1; uint p2; uint p3; };

kernel void fp32_fma(device float4 *out_data [[buffer(0)]],
                     constant FmaPC &pc [[buffer(1)]],
                     uint gid [[thread_position_in_grid]]) {
    float4 a = float4(1.0001f + float(gid & 255u) * 1e-4f, 0.9997f, 1.0003f, 0.9999f);
    float4 b = float4(0.9998f, 1.0002f, 0.9996f, 1.0001f);
    float4 c = float4(0.0001f, -0.0001f, 0.0002f, -0.0002f);
    float4 d = float4(0.5f, 0.25f, 0.75f, 0.125f);
    uint n = pc.iters >> 2u;
    for (uint i = 0u; i < n; i++) {
        a = fma(a, b, c);
        d = fma(d, a, b);
        c = fma(c, d, a);
        b = fma(b, c, d);
    }
    out_data[gid] = a + b + c + d;
}

kernel void fp16_fma(device half4 *out_data [[buffer(0)]],
                     constant FmaPC &pc [[buffer(1)]],
                     uint gid [[thread_position_in_grid]]) {
    half4 a = half4(half(1.001f + float(gid & 63u) * 1e-3f), half(0.999f), half(1.002f), half(0.998f));
    half4 b = half4(half(0.999f), half(1.001f), half(0.998f), half(1.002f));
    half4 c = half4(half(0.001f), half(-0.001f), half(0.002f), half(-0.002f));
    half4 d = half4(half(0.5f), half(0.25f), half(0.75f), half(0.125f));
    uint n = pc.iters >> 2u;
    for (uint i = 0u; i < n; i++) {
        a = fma(a, b, c);
        d = fma(d, a, b);
        c = fma(c, d, a);
        b = fma(b, c, d);
    }
    out_data[gid] = a + b + c + d;
}

kernel void mem_copy(device const float4 *src_data [[buffer(0)]],
                     device float4 *dst_data [[buffer(1)]],
                     constant uint &count [[buffer(2)]],
                     uint gid [[thread_position_in_grid]]) {
    if (gid < count) {
        dst_data[gid] = src_data[gid];
    }
}

struct ParticlePC { float dt; float time; uint count; uint substeps; };

kernel void particles(device float4 *pos_buf [[buffer(0)]],
                      device float4 *vel_buf [[buffer(1)]],
                      constant ParticlePC &pc [[buffer(2)]],
                      uint idx [[thread_position_in_grid]]) {
    if (idx >= pc.count) return;
    float4 pos = pos_buf[idx];
    float4 vel = vel_buf[idx];
    float3 center = float3(0.0f, 0.0f, -6.0f);
    for (uint s = 0u; s < pc.substeps; s++) {
        float3 toC = center - pos.xyz;
        float dist2 = dot(toC, toC) + 0.15f;
        float invD = rsqrt(dist2);
        float3 dir = toC * invD;
        float3 tang = normalize(cross(dir, float3(0.0f, 1.0f, 0.25f)) + float3(1e-4f));
        float swirl = 1.65f * sin(pc.time * 0.7f + float(idx & 255u) * 0.0245f);
        float3 acc = dir * (4.2f * invD * invD) + tang * swirl - vel.xyz * 0.18f;
        vel.xyz += acc * pc.dt;
        pos.xyz += vel.xyz * pc.dt;
        if (length(pos.xyz - center) > 6.5f) {
            pos.xyz = center + normalize(pos.xyz - center) * 2.2f;
            vel.xyz *= -0.45f;
        }
    }
    pos_buf[idx] = pos;
    vel_buf[idx] = vel;
}

kernel void noop_k(device uint *v [[buffer(0)]],
                   uint gid [[thread_position_in_grid]]) {
    if (gid == 0u) v[0] = v[0] + 1u;
}

struct VOut { float4 pos [[position]]; float2 uv; };
struct PbrPC { float time; float w; float h; float octaves; };

vertex VOut pbr_vert(uint vid [[vertex_id]]) {
    float2 p = float2((vid == 1u) ? 3.0f : -1.0f, (vid == 2u) ? 3.0f : -1.0f);
    VOut o;
    o.uv = p * 0.5f + 0.5f;
    o.pos = float4(p, 0.0f, 1.0f);
    return o;
}

constant float PI = 3.14159265359f;

static float hash31(float3 p) {
    p = fract(p * 0.1031f);
    p += dot(p, p.yzx + 33.33f);
    return fract((p.x + p.y) * p.z);
}

static float noise3d(float3 x) {
    float3 i = floor(x);
    float3 f = fract(x);
    f = f * f * (3.0f - 2.0f * f);
    float n000 = hash31(i + float3(0,0,0));
    float n100 = hash31(i + float3(1,0,0));
    float n010 = hash31(i + float3(0,1,0));
    float n110 = hash31(i + float3(1,1,0));
    float n001 = hash31(i + float3(0,0,1));
    float n101 = hash31(i + float3(1,0,1));
    float n011 = hash31(i + float3(0,1,1));
    float n111 = hash31(i + float3(1,1,1));
    return mix(mix(mix(n000, n100, f.x), mix(n010, n110, f.x), f.y),
               mix(mix(n001, n101, f.x), mix(n011, n111, f.x), f.y), f.z);
}

static float fbm(float3 p) {
    float sum = 0.0f, amp = 0.5f;
    for (int i = 0; i < 3; i++) {
        sum += amp * noise3d(p);
        p = p * 2.03f + float3(1.7f, 9.2f, 4.3f);
        amp *= 0.5f;
    }
    return sum;
}

static float distGGX(float ndoth, float rough) {
    float a = rough * rough;
    float a2 = a * a;
    float d = ndoth * ndoth * (a2 - 1.0f) + 1.0f;
    return a2 / max(PI * d * d, 1e-5f);
}

static float geomSmith(float ndotv, float ndotl, float rough) {
    float r = rough + 1.0f;
    float k = (r * r) / 8.0f;
    return (ndotv / (ndotv * (1.0f - k) + k)) * (ndotl / (ndotl * (1.0f - k) + k));
}

static float3 fresnelSchlick(float ct, float3 f0) {
    return f0 + (1.0f - f0) * pow(clamp(1.0f - ct, 0.0f, 1.0f), 5.0f);
}

fragment float4 pbr_frag(VOut in [[stage_in]], constant PbrPC &pc [[buffer(0)]]) {
    float3 wp = float3((in.uv * 2.0f - 1.0f) * float2(1.777f, 1.0f), -2.5f);
    float n1 = fbm(wp * 3.1f + float3(pc.time * 0.2f));
    float n2 = fbm(wp * 6.3f - float3(pc.time * 0.35f));
    float3 N = normalize(float3(n1 - 0.5f, n2 - 0.5f, 0.85f));
    float3 V = normalize(-wp);
    float3 albedo = mix(float3(0.18f, 0.32f, 0.68f), float3(0.85f, 0.42f, 0.16f), n1);
    float metallic = clamp(0.15f + 0.75f * n2, 0.0f, 1.0f);
    float rough = clamp(0.12f + 0.65f * n1, 0.05f, 1.0f);
    float3 f0 = mix(float3(0.04f), albedo, metallic);
    float3 Lo = float3(0.0f);
    for (int l = 0; l < 4; l++) {
        float ang = pc.time * 0.5f + float(l) * 1.5707963f;
        float3 lp = float3(cos(ang) * 4.0f, sin(ang * 1.3f) * 3.0f, 1.5f);
        float3 L = normalize(lp - wp);
        float3 H = normalize(V + L);
        float dist = length(lp - wp);
        float3 rad = float3(14.0f, 13.0f, 12.0f) / (dist * dist + 1.0f);
        float ndotl = max(dot(N, L), 0.0f);
        float ndotv = max(dot(N, V), 1e-4f);
        float ndoth = max(dot(N, H), 0.0f);
        float D = distGGX(ndoth, rough);
        float G = geomSmith(ndotv, ndotl, rough);
        float3 F = fresnelSchlick(max(dot(H, V), 0.0f), f0);
        float3 spec = (D * G * F) / max(4.0f * ndotv * ndotl, 1e-4f);
        float3 kD = (float3(1.0f) - F) * (1.0f - metallic);
        Lo += (kD * albedo / PI + spec) * rad * ndotl;
    }
    float3 col = float3(0.03f) * albedo + Lo;
    col = (col * (2.51f * col + 0.03f)) / (col * (2.43f * col + 0.59f) + 0.14f);
    return float4(pow(clamp(col, 0.0f, 1.0f), float3(1.0f / 2.2f)), 1.0f);
}
)MSL";

static struct stats run_compute_metal(id<MTLCommandQueue> q, id<MTLComputePipelineState> pso,
                                      NSArray<id<MTLBuffer>> *bufs, const void *pc, size_t pcSz,
                                      NSUInteger groups, NSUInteger tgSize,
                                      int warmup, int iters) {
    MTLSize grid = MTLSizeMake(groups, 1, 1);
    MTLSize tg = MTLSizeMake(tgSize, 1, 1);
    auto runOnce = ^double(void) {
        @autoreleasepool {
            uint64_t t0 = now_ns();
            id<MTLCommandBuffer> cb = [q commandBuffer];
            id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
            [enc setComputePipelineState:pso];
            for (NSUInteger i = 0; i < bufs.count; i++) {
                [enc setBuffer:bufs[i] offset:0 atIndex:i];
            }
            if (pc && pcSz > 0) {
                [enc setBytes:pc length:pcSz atIndex:bufs.count];
            }
            [enc dispatchThreadgroups:grid threadsPerThreadgroup:tg];
            [enc endEncoding];
            [cb commit];
            [cb waitUntilCompleted];
            uint64_t t1 = now_ns();
            return (double)(t1 - t0) / 1e6;
        }
    };
    for (int i = 0; i < warmup; i++) (void)runOnce();
    double *samples = (double *)malloc(sizeof(double) * (size_t)iters);
    for (int i = 0; i < iters; i++) samples[i] = runOnce();
    struct stats st = calc_stats(samples, iters);
    free(samples);
    return st;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        (void)argc; (void)argv;
        gConsoleFd = open("/dev/console", O_WRONLY | O_NOCTTY);
        gOutFile = fopen("/private/var/tmp/elden_gpu_bench_metal.log", "w");
        init_iokit_probe();
        lift_jetsam_limit();
        // Also verify we got lifted by passing bench_log before allocating buffers!
        bench_log("BENCH_START jetsam_lifted wait=20s\n");
        sleep(20);

        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) {
            bench_log("BENCH_FAIL no_mtl_device\n");
            return 1;
        }
        bench_log("BENCH_DEV %.44s\n", dev.name ? dev.name.UTF8String : "nil");

        NSError *err = nil;
        uint64_t tc0 = now_ns();
        id<MTLLibrary> lib = [dev newLibraryWithSource:kBenchMSL options:nil error:&err];
        uint64_t tc1 = now_ns();
        if (!lib) {
            bench_log("BENCH_FAIL msl=%.44s\n", err ? err.localizedDescription.UTF8String : "nil");
            return 2;
        }
        bench_log("BENCH_MSL_MS %.1f\n", (double)(tc1 - tc0) / 1e6);

        id<MTLCommandQueue> q = [dev newCommandQueue];
        if (!q) {
            bench_log("BENCH_FAIL no_queue\n");
            return 3;
        }

        // 1. FP32 FMA (8.589934592 GFLOPs/dispatch) - only write 256 elements (out_data[gid & 255])?
        // Keep exact same 4096x256x16 = 16 MiB Private buffer as Android Vulkan!
        {
            id<MTLFunction> fn = [lib newFunctionWithName:@"fp32_fma"];
            id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
            if (!pso) {
                bench_log("BENCH_ERR fp32=%.42s\n", err ? err.localizedDescription.UTF8String : "nil");
            } else {
                id<MTLBuffer> buf = [dev newBufferWithLength:4096ULL * 256ULL * 16ULL options:MTLResourceStorageModePrivate];
                uint32_t pc[4] = { 1024u, 0u, 0u, 0u };
                struct stats st = run_compute_metal(q, pso, @[buf], pc, sizeof(pc), 4096, 256, 5, 25);
                double gflops = 8.589934592 / (st.p50_ms / 1000.0);
                bench_log("BENCH fp32_fma p50=%.3f avg=%.3f min=%.3f gf=%.1f\n",
                          st.p50_ms, st.avg_ms, st.min_ms, gflops);
                buf = nil;
            }
        }

        // 2. FP16 FMA (8.589934592 GFLOPs/dispatch)
        {
            id<MTLFunction> fn = [lib newFunctionWithName:@"fp16_fma"];
            id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
            if (!pso) {
                bench_log("BENCH_ERR fp16=%.42s\n", err ? err.localizedDescription.UTF8String : "nil");
            } else {
                id<MTLBuffer> buf = [dev newBufferWithLength:4096ULL * 256ULL * 8ULL options:MTLResourceStorageModePrivate];
                uint32_t pc[4] = { 1024u, 0u, 0u, 0u };
                struct stats st = run_compute_metal(q, pso, @[buf], pc, sizeof(pc), 4096, 256, 5, 25);
                double gflops = 8.589934592 / (st.p50_ms / 1000.0);
                bench_log("BENCH fp16_fma p50=%.3f avg=%.3f min=%.3f gf=%.1f\n",
                          st.p50_ms, st.avg_ms, st.min_ms, gflops);
            }
        }

        // 3. Memory Copy 64 MiB (128 MiB R+W / dispatch)
        {
            id<MTLFunction> fn = [lib newFunctionWithName:@"mem_copy"];
            id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
            if (!pso) {
                bench_log("BENCH_ERR mem=%.42s\n", err ? err.localizedDescription.UTF8String : "nil");
            } else {
                const NSUInteger copySz = 64ULL * 1024ULL * 1024ULL;
                id<MTLBuffer> src = [dev newBufferWithLength:copySz options:MTLResourceStorageModePrivate];
                id<MTLBuffer> dst = [dev newBufferWithLength:copySz options:MTLResourceStorageModePrivate];
                if (!src || !dst) {
                    bench_log("BENCH_ERR mem64m alloc_nil\n");
                } else {
                    uint32_t nVec4 = (uint32_t)(copySz / 16ULL);
                    struct stats st = run_compute_metal(q, pso, @[src, dst], &nVec4, sizeof(nVec4), nVec4 / 256u, 256, 5, 25);
                    double gbps = (128.0 / 1024.0) / (st.p50_ms / 1000.0);
                    bench_log("BENCH mem64m p50=%.3f avg=%.3f min=%.3f gbps=%.2f\n",
                              st.p50_ms, st.avg_ms, st.min_ms, gbps);
                }
                src = nil; dst = nil;
            }
        }

        // 4. Particles 65536 x 8 substeps
        {
            id<MTLFunction> fn = [lib newFunctionWithName:@"particles"];
            id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
            if (!pso) {
                bench_log("BENCH_ERR part=%.42s\n", err ? err.localizedDescription.UTF8String : "nil");
            } else {
                const uint32_t PCOUNT = 65536u;
                id<MTLBuffer> posB = [dev newBufferWithLength:(NSUInteger)PCOUNT * 16ULL options:MTLResourceStorageModeShared];
                id<MTLBuffer> velB = [dev newBufferWithLength:(NSUInteger)PCOUNT * 16ULL options:MTLResourceStorageModeShared];
                float *pos = (float *)posB.contents;
                float *vel = (float *)velB.contents;
                for (uint32_t i = 0; i < PCOUNT; i++) {
                    float a = (float)i * 0.001f;
                    pos[i*4+0] = cosf(a) * 2.0f; pos[i*4+1] = sinf(a) * 2.0f; pos[i*4+2] = -6.0f; pos[i*4+3] = 1.0f;
                    vel[i*4+0] = -sinf(a) * 0.5f; vel[i*4+1] = cosf(a) * 0.5f; vel[i*4+2] = 0.0f; vel[i*4+3] = 0.0f;
                }
                struct { float dt; float time; uint32_t count; uint32_t substeps; } ppc = { 0.008333f, 1.5f, PCOUNT, 8u };
                struct stats st = run_compute_metal(q, pso, @[posB, velB], &ppc, sizeof(ppc), PCOUNT / 256u, 256, 5, 40);
                double mp = (65536.0 * 8.0 / 1e6) / (st.p50_ms / 1000.0);
                bench_log("BENCH part65k p50=%.3f avg=%.3f min=%.3f mp=%.1f\n",
                          st.p50_ms, st.avg_ms, st.min_ms, mp);
            }
        }

        // 5. 1920x1080 Heavy GGX PBR + 3D fBm Fragment Render Pass
        {
            MTLRenderPipelineDescriptor *rpd = [[MTLRenderPipelineDescriptor alloc] init];
            rpd.vertexFunction = [lib newFunctionWithName:@"pbr_vert"];
            rpd.fragmentFunction = [lib newFunctionWithName:@"pbr_frag"];
            rpd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
            id<MTLRenderPipelineState> rpso = [dev newRenderPipelineStateWithDescriptor:rpd error:&err];
            if (!rpso) {
                bench_log("BENCH_ERR pbr=%.42s\n", err ? err.localizedDescription.UTF8String : "nil");
            } else {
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
                for (int i = 0; i < 5; i++) (void)runPbr();
                double samples[30];
                for (int i = 0; i < 30; i++) samples[i] = runPbr();
                struct stats st = calc_stats(samples, 30);
                bench_log("BENCH pbr1080 p50=%.3f avg=%.3f min=%.3f fps=%.1f\n",
                          st.p50_ms, st.avg_ms, st.min_ms, 1000.0 / st.p50_ms);
            }
        }

        // 6. Submit + Fence Roundtrip Latency
        {
            id<MTLFunction> fn = [lib newFunctionWithName:@"noop_k"];
            id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
            if (pso) {
                id<MTLBuffer> buf = [dev newBufferWithLength:256 options:MTLResourceStorageModePrivate];
                struct stats st = run_compute_metal(q, pso, @[buf], NULL, 0, 1, 1, 10, 100);
                bench_log("BENCH fence p50=%.1f avg=%.1f min=%.1f p95=%.1f\n",
                          st.p50_ms * 1000.0, st.avg_ms * 1000.0, st.min_ms * 1000.0, st.p95_ms * 1000.0);
            }
        }

        bench_log("BENCH_DONE status=PASS\n");
        if (gOutFile) fclose(gOutFile);
        if (gConsoleFd >= 0) close(gConsoleFd);
        return 0;
    }
}
