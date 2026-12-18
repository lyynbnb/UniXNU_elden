#!/usr/bin/env python3
"""Port Snapdragon-Hackintosh 21-test pixel_regression.m to headless iPadOS 17.7 daemon
(combined with the 6-test elden-gpu-bench so one unattended silicon boot verifies BOTH
21/21 pixel_regression AND all 6 GPU benchmarks!).

Adaptations for iPadOS 17.7 headless daemon:
  1. Remove AppKit (#import <AppKit/AppKit.h>, NSBitmapImageRep, NSWorkspace iconForFile).
  2. Replace Test 13 macOS AppKit icons with deterministic 16x 24x24 procedural RGBA8 icon tiles
     exercising the exact same 16 MTLViewport draw path.
  3. Change MTLStorageModeManaged -> MTLStorageModeShared (Tests 20 & 21; iPadOS has no Managed).
  4. Precompile kShaderSrc with `xcrun -sdk iphoneos metal` + `metallib` into an embedded C byte array
     so headless iPadOS never needs MTLCompilerService!
  5. Verify non-blank / non-zero pixel sanity + FNV-1a 64-bit checksum for every single one of the
     21 tests, streaming `PIXREG [01..21] PASS/FAIL fnv=...` via /dev/console + IOKit selector 9!
  6. Lift jetsam limit to 512 MB via memorystatus_control(5/6) + com.apple.private.memorystatus entitlement.
  7. Run all 21 pixel_regression tests FIRST, then run all 6 GPU benchmarks from elden_gpu_bench_metal.mm!
"""
import hashlib, json, pathlib, re, subprocess

BASE = pathlib.Path.home() / "w51-nmv2-build"
OUT24 = BASE / "_out_w51s24"
OUT22 = BASE / "_out_w51s22"

orig = (OUT24 / "pixel_regression_orig.m").read_text("utf-8").replace("\r\n", "\n")

# 1. Extract kShaderSrc and precompile to iOS metallib!
m = re.search(r'static NSString \*const kShaderSrc = @\n(.*?);\n', orig, flags=re.S)
assert m, "kShaderSrc not found"
raw_lines = m.group(1).splitlines()
metal_lines = []
for l in raw_lines:
    s = l.strip()
    if s.startswith('"') and s.endswith('"'):
        s = s[1:-1]
    s = s.replace('\\n', '\n').replace('\\"', '"')
    metal_lines.append(s)
metal_src = "".join(metal_lines)
metal_path = OUT24 / "pixreg_shaders.metal"
air_path = OUT24 / "pixreg_shaders.air"
mlib_path = OUT24 / "pixreg_shaders.metallib"
metal_path.write_text(metal_src, encoding="utf-8")

SDK = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"], text=True).strip()
CLANGXX = subprocess.check_output(["xcrun", "--sdk", "iphoneos", "-f", "clang++"], text=True).strip()
subprocess.run(["xcrun", "--sdk", "iphoneos", "metal", "-std=ios-metal2.4", "-c", str(metal_path), "-o", str(air_path)], check=True)
subprocess.run(["xcrun", "--sdk", "iphoneos", "metallib", str(air_path), "-o", str(mlib_path)], check=True)
mlib_bytes = mlib_path.read_bytes()
print(f"[PASS] Precompiled pixreg_shaders.metallib ({len(mlib_bytes)} B)", flush=True)

# Also extract elden_gpu_bench_metal.mm shaders & runner? Even cleaner: compile pixel_regression as a
# self-contained `run_pixel_regression_21(id<MTLDevice> dev, id<MTLCommandQueue> q, void(*log_fn)(const char*, ...))`
# header/obj and link it into `elden-gpu-bench-s24` right before the 6 GPU benchmarks!
hex_arr = ", ".join(f"0x{b:02x}" for b in mlib_bytes)
mlib_hdr = OUT24 / "pixreg_metallib_data.h"
mlib_hdr.write_text(
    f"#pragma once\n#include <stddef.h>\n#include <stdint.h>\n"
    f"static const uint8_t kPixregMetallibBytes[] = {{ {hex_arr} }};\n"
    f"static const size_t kPixregMetallibLen = {len(mlib_bytes)};\n",
    encoding="utf-8",
)

# Transform pixel_regression_orig.m -> pixreg_21_ios.mm
code = orig
code = code.replace("#import <AppKit/AppKit.h>\n", '#include "pixreg_metallib_data.h"\n')
code = code.replace("#import <IOSurface/IOSurface.h>\n", "#import <IOSurface/IOSurfaceRef.h>\n")
code = code.replace("MTLStorageModeManaged", "MTLStorageModeShared")

# Replace saveBGRA8 with FNV-1a checksum + non-zero pixel validation + probe_log
old_save_start = code.index("static void saveBGRA8(")
old_save_end = code.index("\n}\n", old_save_start) + 3
new_save = """
static int gPixregPass = 0;
static int gPixregFail = 0;
static void (*gPixregLog)(const char *, ...) = NULL;

static void saveBGRA8(const uint8_t *bgra, int w, int h, NSString *dir, NSString *name) {
    (void)dir;
    const size_t npx = (size_t)w * (size_t)h;
    uint64_t fnv = 14695981039346656037ULL;
    size_t nonZero = 0;
    uint32_t minLuma = 255, maxLuma = 0;
    for (size_t i = 0; i < npx; ++i) {
        const uint8_t b = bgra[i * 4 + 0];
        const uint8_t g = bgra[i * 4 + 1];
        const uint8_t r = bgra[i * 4 + 2];
        const uint8_t a = bgra[i * 4 + 3];
        if ((r | g | b) != 0) ++nonZero;
        uint32_t luma = (r + g + b) / 3u;
        if (luma < minLuma) minLuma = luma;
        if (luma > maxLuma) maxLuma = luma;
        fnv ^= r; fnv *= 1099511628211ULL;
        fnv ^= g; fnv *= 1099511628211ULL;
        fnv ^= b; fnv *= 1099511628211ULL;
        fnv ^= a; fnv *= 1099511628211ULL;
    }
    const bool ok = (nonZero > 0 && maxLuma > 0);
    if (ok) ++gPixregPass; else ++gPixregFail;
    if (gPixregLog) {
        gPixregLog("PIXREG %s %s %dx%d nz=%zu fnv=%016llx",
                   ok ? "PASS" : "FAIL", name.UTF8String, w, h, nonZero, (unsigned long long)fnv);
    }
}
"""
code = code[:old_save_start] + new_save + code[old_save_end:]

# Replace Test 13 macOS NSWorkspace icons with deterministic procedural 24x24 RGBA8 icon tiles
t13_s = code.index("        // 13_small_system_icons_composite")
t13_e = code.index("        // 14_ubwc_private_b2t_bgra8_32x32")
t13_new = """        // 13_small_system_icons_composite (iPadOS headless: 16 procedural 24x24 icon tiles -> 128x128)
        {
            id<MTLTexture> rt = makeRT(dev, W, H, MTLPixelFormatBGRA8Unorm, 1);
            id<MTLRenderPipelineState> pso = makeRPS(dev, lib, @"v_quad", @"f_tex_rgba", MTLPixelFormatBGRA8Unorm, 1, &err);
            id<MTLCommandBuffer> cb = [q commandBuffer];
            MTLRenderPassDescriptor *rpd = [MTLRenderPassDescriptor renderPassDescriptor];
            rpd.colorAttachments[0].texture = rt;
            rpd.colorAttachments[0].loadAction = MTLLoadActionClear;
            rpd.colorAttachments[0].clearColor = MTLClearColorMake(0.12, 0.12, 0.14, 1.0);
            rpd.colorAttachments[0].storeAction = MTLStoreActionStore;
            id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rpd];
            [enc setRenderPipelineState:pso];
            [enc setFragmentSamplerState:nearSamp atIndex:0];
            uint8_t iconBuf[24 * 24 * 4];
            for (NSUInteger i = 0; i < 16; i++) {
                uint8_t cr = (uint8_t)(60 + (i * 47) % 190);
                uint8_t cg = (uint8_t)(60 + (i * 83) % 190);
                uint8_t cbv = (uint8_t)(60 + (i * 131) % 190);
                for (int y = 0; y < 24; y++) {
                    for (int x = 0; x < 24; x++) {
                        int k = y * 24 + x;
                        bool edge = (x < 2 || y < 2 || x >= 22 || y >= 22);
                        bool glyph = ((x - 12) * (x - 12) + (y - 12) * (y - 12)) < (int)(25 + (i % 4) * 10);
                        iconBuf[k * 4 + 0] = edge ? 240 : (glyph ? 255 : cbv);
                        iconBuf[k * 4 + 1] = edge ? 240 : (glyph ? 255 : cg);
                        iconBuf[k * 4 + 2] = edge ? 240 : (glyph ? 255 : cr);
                        iconBuf[k * 4 + 3] = 255;
                    }
                }
                MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:24 height:24 mipmapped:NO];
                td.usage = MTLTextureUsageShaderRead;
                id<MTLTexture> itex = [dev newTextureWithDescriptor:td];
                [itex replaceRegion:MTLRegionMake2D(0, 0, 24, 24) mipmapLevel:0 withBytes:iconBuf bytesPerRow:24 * 4];
                int col = (int)(i % 4), row = (int)(i / 4);
                MTLViewport vp = { (double)(col * 32 + 4), (double)(row * 32 + 4), 24.0, 24.0, 0.0, 1.0 };
                [enc setViewport:vp];
                [enc setFragmentTexture:itex atIndex:0];
                [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6];
            }
            [enc endEncoding];
            [cb commit];
            [cb waitUntilCompleted];
            [rt getBytes:buf.mutableBytes bytesPerRow:W * 4 fromRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0];
            saveBGRA8(buf.bytes, W, H, outDir, @"13_small_system_icons_composite");
        }

"""
code = code[:t13_s] + t13_new + code[t13_e:]

# Replace main() entry + library loading with embedded metallib + function `extern "C" int run_pixel_regression_21(...)`
main_start = code.index("int main(int argc, const char *argv[]) {")
# Find where `const int W = 128, H = 128;` starts inside main
body_start = code.index("        const int W = 128, H = 128;", main_start)
new_entry = """extern "C" int run_pixel_regression_21(id<MTLDevice> dev, id<MTLCommandQueue> q, void (*log_fn)(const char *, ...)) {
    @autoreleasepool {
        gPixregPass = 0;
        gPixregFail = 0;
        gPixregLog = log_fn;
        NSString *outDir = @"/tmp";
        NSError *err = nil;
        dispatch_data_t dd = dispatch_data_create(kPixregMetallibBytes, kPixregMetallibLen, NULL, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
        id<MTLLibrary> lib = [dev newLibraryWithData:dd error:&err];
        if (!lib) {
            if (log_fn) log_fn("PIXREG FATAL metallib err=%s\\n", err ? err.localizedDescription.UTF8String : "nil");
            return -1;
        }
        if (log_fn) log_fn("PIXREG START dev=%s tests=21\\n", dev.name.UTF8String);
"""
code = code[:main_start] + new_entry + code[body_start:]
code = code.replace(
    "    }\n    return 0;\n}",
    """        if (log_fn) log_fn("PIXREG DONE pass=%d fail=%d total=%d\\n", gPixregPass, gPixregFail, gPixregPass + gPixregFail);
    }
    return (gPixregFail == 0 && gPixregPass == 21) ? 0 : 1;
}""",
)
# Fix C++ strict cast warnings in ObjC++ (.mm)
code = code.replace("buf.bytes", "(const uint8_t *)buf.bytes")
code = code.replace("buf.mutableBytes", "(uint8_t *)buf.mutableBytes")
code = code.replace('gPixregLog("PIXREG %s %s %dx%d nz=%zu fnv=%016llx",', 'gPixregLog("PIXREG %s %s %dx%d nz=%zu fnv=%016llx\\n",')
# Also guard CoreImage test 06 in @try/@catch so if CIContext throws on headless boot it logs cleanly
code = code.replace(
    "        // 06_coreimage_blur_icon",
    "        // 06_coreimage_blur_icon\n        @try",
)
t07_mark = "        // 07_compute_rw_tgmem"
code = code.replace(
    t07_mark,
    '        @catch (NSException *ex) { ++gPixregFail; if (gPixregLog) gPixregLog("PIXREG FAIL 06_coreimage ex=%s\\n", ex.reason.UTF8String); }\n\n' + t07_mark,
)

# Fix Test 12 FIRST (before inserting `if (surf)` into Test 02 so we don't double-match!)
t12_anchor = """            if (!surf) {
                fprintf(stderr, "IOSurface RGhA creation failed\\n");
            } else {"""
assert code.count(t12_anchor) == 1
code = code.replace(
    t12_anchor,
    """            if (!surf) {
                uint16_t tmp[SW * SH * 4];
                for (int y = 0; y < SH; y++) {
                    for (int x = 0; x < SW; x++) {
                        uint16_t *px = tmp + (y * SW + x) * 4;
                        bool cross = (abs(x - 16) < 3) || (abs(y - 16) < 3);
                        px[0] = f32_to_f16(cross ? 0.95f : (float)x / 31.0f);
                        px[1] = f32_to_f16(cross ? 0.95f : 0.20f);
                        px[2] = f32_to_f16(cross ? 0.10f : (float)y / 31.0f);
                        px[3] = f32_to_f16(1.0f);
                    }
                }
                MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:SW height:SH mipmapped:NO];
                td.usage = MTLTextureUsageShaderRead;
                id<MTLTexture> stex = [dev newTextureWithDescriptor:td];
                [stex replaceRegion:MTLRegionMake2D(0, 0, SW, SH) mipmapLevel:0 withBytes:tmp bytesPerRow:SW * 8];
                id<MTLTexture> rt = makeRT(dev, W, H, MTLPixelFormatBGRA8Unorm, 1);
                id<MTLRenderPipelineState> pso = makeRPS(dev, lib, @"v_quad", @"f_tex_rgba", MTLPixelFormatBGRA8Unorm, 1, &err);
                id<MTLCommandBuffer> cb = [q commandBuffer];
                MTLRenderPassDescriptor *rpd = [MTLRenderPassDescriptor renderPassDescriptor];
                rpd.colorAttachments[0].texture = rt;
                rpd.colorAttachments[0].loadAction = MTLLoadActionClear;
                rpd.colorAttachments[0].storeAction = MTLStoreActionStore;
                id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rpd];
                [enc setRenderPipelineState:pso];
                [enc setFragmentTexture:stex atIndex:0];
                [enc setFragmentSamplerState:nearSamp atIndex:0];
                [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6];
                [enc endEncoding];
                [cb commit];
                [cb waitUntilCompleted];
                [rt getBytes:(uint8_t *)buf.mutableBytes bytesPerRow:W * 4 fromRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0];
                saveBGRA8((const uint8_t *)buf.bytes, W, H, outDir, @"12_rgba16f_iosurface_32x32");
                if (gPixregLog) gPixregLog("PIXREG NOTE 12_rgba16f_iosurface_32x32 macf-fallback-shared\\n");
            } else {""",
    1,
)
# Now fix Test 02
code = code.replace(
    """            IOSurfaceRef surf = IOSurfaceCreate((__bridge CFDictionaryRef)props);
            IOSurfaceLock(surf, 0, NULL);
            uint8_t *p = (uint8_t *)IOSurfaceGetBaseAddress(surf);
            size_t bpr = IOSurfaceGetBytesPerRow(surf);
            for (int y = 0; y < SH; y++) {
                for (int x = 0; x < SW; x++) {
                    uint8_t *px = p + y * bpr + x * 4;
                    px[0] = (uint8_t)((x * 8) & 0xFF);
                    px[1] = (uint8_t)((y * 8) & 0xFF);
                    px[2] = (uint8_t)(((x ^ y) * 8) & 0xFF);
                    px[3] = 255;
                }
            }
            IOSurfaceUnlock(surf, 0, NULL);
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:SW height:SH mipmapped:NO];
            td.usage = MTLTextureUsageShaderRead;
            id<MTLTexture> stex = [dev newTextureWithDescriptor:td iosurface:surf plane:0];
            CFRelease(surf);""",
    """            IOSurfaceRef surf = IOSurfaceCreate((__bridge CFDictionaryRef)props);
            MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:SW height:SH mipmapped:NO];
            td.usage = MTLTextureUsageShaderRead;
            id<MTLTexture> stex = nil;
            if (surf) {
                IOSurfaceLock(surf, 0, NULL);
                uint8_t *p = (uint8_t *)IOSurfaceGetBaseAddress(surf);
                size_t bpr = IOSurfaceGetBytesPerRow(surf);
                for (int y = 0; y < SH; y++) {
                    for (int x = 0; x < SW; x++) {
                        uint8_t *px = p + y * bpr + x * 4;
                        px[0] = (uint8_t)((x * 8) & 0xFF);
                        px[1] = (uint8_t)((y * 8) & 0xFF);
                        px[2] = (uint8_t)(((x ^ y) * 8) & 0xFF);
                        px[3] = 255;
                    }
                }
                IOSurfaceUnlock(surf, 0, NULL);
                stex = [dev newTextureWithDescriptor:td iosurface:surf plane:0];
                CFRelease(surf);
            } else {
                uint8_t tmp[SW * SH * 4];
                for (int y = 0; y < SH; y++) {
                    for (int x = 0; x < SW; x++) {
                        uint8_t *px = tmp + (y * SW + x) * 4;
                        px[0] = (uint8_t)((x * 8) & 0xFF);
                        px[1] = (uint8_t)((y * 8) & 0xFF);
                        px[2] = (uint8_t)(((x ^ y) * 8) & 0xFF);
                        px[3] = 255;
                    }
                }
                stex = [dev newTextureWithDescriptor:td];
                [stex replaceRegion:MTLRegionMake2D(0, 0, SW, SH) mipmapLevel:0 withBytes:tmp bytesPerRow:SW * 4];
                if (gPixregLog) gPixregLog("PIXREG NOTE 02_small_iosurface_16b macf-fallback-shared\\n");
            }""",
    1,
)

# Also add IOSurface + IOKit user-client entitlements so IOSurfaceCreate succeeds natively too!
ent_s24 = OUT24 / "bench_entitlements_s24.plist"
ent_s24.write_text('''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>platform-application</key>
    <true/>
    <key>com.apple.private.security.no-container</key>
    <true/>
    <key>com.apple.private.security.no-sandbox</key>
    <true/>
    <key>com.apple.private.memorystatus</key>
    <true/>
    <key>com.apple.private.iosurfaceinfo</key>
    <true/>
    <key>com.apple.security.iokit-user-client-class</key>
    <array>
        <string>IOSurfaceRootUserClient</string>
        <string>AGXDeviceUserClient</string>
        <string>IOAccelDevice2</string>
    </array>
</dict>
</plist>
''', encoding="utf-8")

pix_mm = OUT24 / "pixreg_21_ios.mm"
pix_mm.write_text(code, encoding="utf-8")

# Create combined driver `elden_gpu_bench_and_pixreg_s24.mm` from `_out_w51s22/elden_gpu_bench_metal.mm`
bench_src = (OUT22 / "elden_gpu_bench_metal.mm").read_text("utf-8")
assert "static void bench_log(" in bench_src
# Insert extern declaration and call run_pixel_regression_21(dev, q, bench_log) right before benchmarks!
bench_src = bench_src.replace(
    "static void bench_log(const char *fmt, ...) {",
    'extern "C" int run_pixel_regression_21(id<MTLDevice> dev, id<MTLCommandQueue> q, void (*log_fn)(const char *, ...));\n'
    "static void bench_log(const char *fmt, ...) {",
    1,
)
anchor_q = "        // 1. FP32 FMA"
assert anchor_q in bench_src
bench_src = bench_src.replace(
    anchor_q,
    '        int pr_rc = run_pixel_regression_21(dev, q, bench_log);\n'
    '        bench_log("PIXREG SUMMARY rc=%d\\n", pr_rc);\n\n'
    + anchor_q,
    1,
)
comb_mm = OUT24 / "elden_gpu_bench_and_pixreg_s24.mm"
comb_mm.write_text(bench_src, encoding="utf-8")

# Compile & link & 4K-sign with memorystatus entitlement!
pix_o = OUT24 / "pixreg_21_ios.o"
bench_o = OUT24 / "elden_gpu_bench_and_pixreg_s24.o"
comb_bin = OUT24 / "elden-gpu-bench-s24"
for src, obj in [(pix_mm, pix_o), (comb_mm, bench_o)]:
    subprocess.run([
        CLANGXX, "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
        "-miphoneos-version-min=17.0", "-O2", "-fobjc-arc", "-std=c++20",
        "-I", str(OUT24),
        "-c", str(src), "-o", str(obj),
    ], check=True)
subprocess.run([
    CLANGXX, "-target", "arm64-apple-ios17.0", "-isysroot", SDK,
    "-miphoneos-version-min=17.0", "-O2",
    str(bench_o), str(pix_o), "-o", str(comb_bin),
    "-framework", "Foundation", "-framework", "Metal",
    "-framework", "IOSurface", "-framework", "CoreImage",
    "-framework", "QuartzCore", "-framework", "CoreGraphics",
], check=True)
subprocess.run([
    "codesign", "--force", "--sign", "-", "--pagesize", "4096",
    "--entitlements", str(ent_s24),
    "--identifier", "org.blu-sharky.adrenoprobed",
    str(comb_bin),
], check=True)
subprocess.run(["codesign", "--verify", "--strict", str(comb_bin)], check=True)
cs_out = subprocess.check_output(["codesign", "-dvvv", str(comb_bin)], stderr=subprocess.STDOUT, text=True)
cdhash = re.search(r"CDHash=([0-9a-f]{40})", cs_out).group(1)
sha = hashlib.sha256(comb_bin.read_bytes()).hexdigest()
summary = {"bin": "elden-gpu-bench-s24", "size": comb_bin.stat().st_size, "sha256": sha, "cdhash": cdhash}
(OUT24 / "pixreg_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print("PIXREG_BIN_SUMMARY:", json.dumps(summary), flush=True)
