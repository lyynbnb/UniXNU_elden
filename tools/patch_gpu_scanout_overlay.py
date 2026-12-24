#!/usr/bin/env python3
"""Overlay the staged/CPU-safe GPU scanout presenter and its diagnostics on a prepared tree.

The tablet's GPU command fails when the presenter writes straight into the firmware scanout mapping.  Keep the direct GPU path
first, then fall back to a Metal staging buffer copied by the CPU, then to a CPU-side copied source surface, and finally to a
parallel CPU conversion.  Also expose the raw gpupresent::Result / command status / error through the report line.
"""
from pathlib import Path
import argparse, hashlib, json, re

HEADER = r'''// SPDX-License-Identifier: MIT
// GPU presentation with a conservative staging fallback.  The compositor surface is imported without a copy and converted by the
// scanout compute kernel; the destination is tried first as the firmware scanout mapping, then as a shared Metal buffer copied to
// scanout, then with a copied source buffer too, and finally with a parallel CPU conversion (so the display remains usable even
// when a GPU command against the IODeviceMemory scanout is refused by the tablet's Turnip/KGSL path).
#pragma once
#import <Metal/Metal.h>
#include <unistd.h>
#include <stdint.h>
#include <string.h>
#include <atomic>
#include <time.h>
#include <dispatch/dispatch.h>
#include "NativeGOPWire.h"
#include "../GopFramebuffer/NativeHalfCodes.h"

extern "C" const void *nmb_scanout_convert_air(size_t *length) __attribute__((weak_import));
extern "C" id native_bridge_metal_library_with_air(const void *bytes, size_t length) __attribute__((weak_import));
extern "C" void NBTraceScanoutCommand(id command,uint64_t sequence,uint64_t source,uint64_t target) __attribute__((weak_import));

namespace gpupresent {

inline std::atomic<bool> gHalfRows{false};

struct Scanout {
    void *base;
    size_t bytes;
    size_t stride;
    uint32_t width, height;
    uint32_t overlayFirst=0,overlayRows=0;
};

struct Frame {
    const void *base;
    size_t bytes;
    size_t stride;
    uint32_t width, height;
    uint32_t mapping;
    uint32_t format;
    uint64_t sequence=0;
};

enum Result { kOk = 0, kBadFrame, kBadScanout, kNoResource, kGpuFailed };
struct Timing {uint32_t encodeUs=0,submitUs=0,waitUs=0,gpuUs=UINT32_MAX;};
inline uint64_t nowUs() {return clock_gettime_nsec_np(CLOCK_UPTIME_RAW)/1000;}
inline uint32_t elapsedUs(uint64_t began) {
    const uint64_t us=nowUs()-began;
    return us>UINT32_MAX?UINT32_MAX:(uint32_t)us;
}

class Presenter {
public:
    // Diagnostics visible to the server's report line.
    int lastCommandStatus=-1;
    long lastCommandError=0;
    int lastPath=-1;       // 0 direct GPU, 1 staging target, 2 copied source + staging target, 3 CPU fallback, 4 failed

    Presenter(id<MTLDevice> device, const Scanout &scanout) : device_(device), scanout_(scanout) {
        queue_ = [device newCommandQueue];
        if (!validScanout() || !queue_) return;
        target_ = [device newBufferWithBytesNoCopy:scanout.base length:scanout.bytes options:MTLResourceStorageModeShared deallocator:nil];
        if (!target_) {
            staging_ = [device newBufferWithLength:scanout.bytes options:MTLResourceStorageModeShared];
            mode_ = staging_ ? 1 : 2;
        }
    }
    bool ready() const { return queue_ != nil && (target_ != nil || staging_ != nil); }
    const Timing &timing() const {return timing_;}

    Result present(const Frame &frame) {
        timing_={};began_=nowUs();
        if (!ready()) return kBadScanout;
        Result r=kBadFrame;
        if(mode_<=0) {
            if(!target_) {mode_=1;}
            else {
                r=presentWith(frame,target_,false,nil);
                if(r==kOk) {lastPath=0;return kOk;}
                if(r==kBadFrame || r==kBadScanout) {lastPath=4;return r;}
                mode_=1;
            }
        }
        if(mode_<=1) {
            id<MTLBuffer> d=stagingBuffer();
            if(!d) {lastPath=4;return kNoResource;}
            r=presentWith(frame,d,true,nil);
            if(r==kOk) {lastPath=1;return kOk;}
            if(r==kBadFrame || r==kBadScanout) {lastPath=4;return r;}
            mode_=2;
        }
        if(mode_<=2) {
            id<MTLBuffer> d=stagingBuffer(), s=sourceCopyBuffer(frame);
            if(d && s) {
                r=presentWith(frame,d,true,s);
                if(r==kOk) {lastPath=2;return kOk;}
                if(r==kBadFrame || r==kBadScanout) {lastPath=4;return r;}
            }
            mode_=3;
        }
        r=cpuPresent(frame);
        if(r==kOk) {lastPath=3;return kOk;}
        lastPath=4;
        return r;
    }

private:
    Result presentWith(const Frame &frame,id<MTLBuffer> dest,bool toStaging,id<MTLBuffer> sourceOverride) {
        if (frame.format == NGP_RGBA16F_LINEAR || frame.format == NGP_RGBA16F_ENCODED) return convert(frame,dest,toStaging,sourceOverride);
        if (frame.format != NGP_BGRX8888) return kBadFrame;
        const size_t page = (size_t)getpagesize(), row = (size_t)frame.width * 4;
        if (!frame.base || ((uintptr_t)frame.base & (page - 1)) || !frame.bytes || (frame.bytes & (page - 1)) ||
            frame.width != scanout_.width || frame.height != scanout_.height || frame.stride < row ||
            (size_t)frame.height > frame.bytes / frame.stride || frame.stride * (frame.height - 1) + row > frame.bytes) return kBadFrame;
        const uint32_t rows = gHalfRows.load(std::memory_order_relaxed) ? frame.height / 2 : frame.height;
        id<MTLBuffer> source = sourceOverride ? sourceOverride : sourceFor(frame);
        if (!source) return kNoResource;
        uint32_t spans[4]={0,rows,rows,rows};
#ifdef NGP_OVERLAY_API
        ngp_visible_rows(frame.height,{scanout_.overlayFirst,scanout_.overlayRows},spans);
#endif
        if (!(frame.stride & 3) && !(scanout_.stride & 3) && pipeline(opaque_, opaqueFailed_, @"scanout_opaque")) {
            id<MTLCommandBuffer> commands = [queue_ commandBuffer];
            id<MTLComputeCommandEncoder> encoder = commands ? [commands computeCommandEncoder] : nil;
            if (!encoder) return kNoResource;
            [encoder setComputePipelineState:opaque_];
            for(unsigned part=0;part<2;++part) {
                const uint32_t first=spans[2*part]<rows?spans[2*part]:rows;
                const uint32_t end=spans[2*part+1]<rows?spans[2*part+1]:rows;
                if(end<=first)continue;
                const uint32_t params[4] = {frame.width, end-first, (uint32_t)(frame.stride / 4), (uint32_t)(scanout_.stride / 4)};
                [encoder setBuffer:source offset:first*frame.stride atIndex:0];
                [encoder setBuffer:dest offset:first*scanout_.stride atIndex:1];
                [encoder setBytes:params length:sizeof params atIndex:3];
                [encoder dispatchThreadgroups:MTLSizeMake((frame.width + 15) / 16, (end-first + 7) / 8, 1) threadsPerThreadgroup:MTLSizeMake(16, 8, 1)];
            }
            [encoder endEncoding];
            Result r=finish(commands,frame,toStaging);
            if(r==kOk) return r;
        }
        id<MTLCommandBuffer> commands = [queue_ commandBuffer];
        id<MTLBlitCommandEncoder> blit = commands ? [commands blitCommandEncoder] : nil;
        if (!blit) return kNoResource;
        for(unsigned part=0;part<2;++part) {
            const uint32_t first=spans[2*part]<rows?spans[2*part]:rows;
            const uint32_t end=spans[2*part+1]<rows?spans[2*part+1]:rows;
            if(end<=first)continue;
            if (frame.stride == scanout_.stride) {
                [blit copyFromBuffer:source sourceOffset:first*frame.stride toBuffer:dest destinationOffset:first*scanout_.stride size:frame.stride * (end-first-1) + row];
            } else {
                MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:frame.width
                                                                                           height:frame.height mipmapped:NO];
                d.storageMode = MTLStorageModeShared;
                d.usage = MTLTextureUsageShaderRead;
                if (frame.stride % [device_ minimumLinearTextureAlignmentForPixelFormat:MTLPixelFormatBGRA8Unorm]) {
                    for (uint32_t y = first; y < end; ++y)
                        [blit copyFromBuffer:source sourceOffset:y * frame.stride toBuffer:dest destinationOffset:y * scanout_.stride size:row];
                } else {
                    id<MTLTexture> texture = [source newTextureWithDescriptor:d offset:0 bytesPerRow:frame.stride];
                    if (!texture) {[blit endEncoding]; return kNoResource;}
                    [blit copyFromTexture:texture sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, first, 0)
                               sourceSize:MTLSizeMake(frame.width, end-first, 1) toBuffer:dest destinationOffset:first*scanout_.stride
                        destinationBytesPerRow:scanout_.stride destinationBytesPerImage:scanout_.stride * frame.height];
                }
            }
        }
        [blit endEncoding];
        return finish(commands,frame,toStaging);
    }

    Result convert(const Frame &frame,id<MTLBuffer> dest,bool toStaging,id<MTLBuffer> sourceOverride) {
        const size_t page = (size_t)getpagesize(), row = (size_t)frame.width * 8;
        if (!frame.base || ((uintptr_t)frame.base & (page - 1)) || !frame.bytes || (frame.bytes & (page - 1)) ||
            frame.width != scanout_.width || frame.height != scanout_.height || frame.stride < row || (frame.stride & 3) ||
            (scanout_.stride & 3) || frame.stride * (frame.height - 1) + row > frame.bytes) return kBadFrame;
        const bool encoded = frame.format == NGP_RGBA16F_ENCODED;
        if (!pipeline(convert_, convertFailed_, @"scanout_convert") || !table(encoded)) return kNoResource;
        id<MTLBuffer> source = sourceOverride ? sourceOverride : sourceFor(frame);
        if (!source) return kNoResource;
        id<MTLCommandBuffer> commands = [queue_ commandBuffer];
        id<MTLComputeCommandEncoder> encoder = commands ? [commands computeCommandEncoder] : nil;
        if (!encoder) return kNoResource;
        [encoder setComputePipelineState:convert_];
        [encoder setBuffer:tables_[encoded] offset:0 atIndex:2];
        uint32_t spans[4]={0,frame.height,frame.height,frame.height};
#ifdef NGP_OVERLAY_API
        ngp_visible_rows(frame.height,{scanout_.overlayFirst,scanout_.overlayRows},spans);
#endif
        for(unsigned part=0;part<2;++part) {
            const uint32_t first=spans[2*part],end=spans[2*part+1];
            if(end<=first)continue;
            const uint32_t params[4] = {frame.width, end-first, (uint32_t)(frame.stride / 4), (uint32_t)(scanout_.stride / 4)};
            [encoder setBuffer:source offset:first*frame.stride atIndex:0];
            [encoder setBuffer:dest offset:first*scanout_.stride atIndex:1];
            [encoder setBytes:params length:sizeof params atIndex:3];
            [encoder dispatchThreadgroups:MTLSizeMake((frame.width + 15) / 16, (end-first + 7) / 8, 1)
                    threadsPerThreadgroup:MTLSizeMake(16, 8, 1)];
        }
        [encoder endEncoding];
        return finish(commands,frame,toStaging);
    }

    bool pipeline(__strong id<MTLComputePipelineState> &state, bool &failed, NSString *name) {
        if (state || failed) return state != nil;
        failed = true;
        if (!nmb_scanout_convert_air || !native_bridge_metal_library_with_air) return false;
        size_t length = 0;
        const void *air = nmb_scanout_convert_air(&length);
        id<MTLLibrary> library = air && length ? native_bridge_metal_library_with_air(air, length) : nil;
        id<MTLFunction> function = [library newFunctionWithName:name];
        NSError *error = nil;
        state = function ? [device_ newComputePipelineStateWithFunction:function error:&error] : nil;
        if (state && state.maxTotalThreadsPerThreadgroup < 128) state = nil;
        failed = state == nil;
        return state != nil;
    }

    id<MTLBuffer> table(bool encoded) {
        if (tables_[encoded]) return tables_[encoded];
        id<MTLBuffer> buffer = [device_ newBufferWithLength:65536 * sizeof(uint32_t) options:MTLResourceStorageModeShared];
        if (!buffer) return nil;
        uint32_t *codes = (uint32_t *)buffer.contents;
        if(!codes) return nil;
        for (uint32_t bits = 0; bits < 65536; ++bits) codes[bits] = native_half::code((uint16_t)bits, encoded);
        tables_[encoded] = buffer;
        return buffer;
    }

    id<MTLBuffer> stagingBuffer() {
        if (!staging_) staging_ = [device_ newBufferWithLength:scanout_.bytes options:MTLResourceStorageModeShared];
        return staging_;
    }

    id<MTLBuffer> sourceCopyBuffer(const Frame &frame) {
        if (frame.bytes > sourceCopyBytes_ || !sourceCopy_ || !sourceCopy_.contents) {
            sourceCopy_ = nil;
            sourceCopyBytes_ = frame.bytes;
            sourceCopy_ = [device_ newBufferWithLength:frame.bytes options:MTLResourceStorageModeShared];
        }
        if (!sourceCopy_ || !sourceCopy_.contents) return nil;
        const size_t row=(frame.format==NGP_RGBA16F_LINEAR || frame.format==NGP_RGBA16F_ENCODED)?(size_t)frame.width*8:(size_t)frame.width*4;
        const uint8_t *s=(const uint8_t *)frame.base;
        uint8_t *d=(uint8_t *)sourceCopy_.contents;
        for (uint32_t y=0; y<frame.height; ++y) memcpy(d+(size_t)y*frame.stride,s+(size_t)y*frame.stride,row);
        return sourceCopy_;
    }

    void copyStagingToScanout(id<MTLBuffer> buffer) {
        if (!buffer || !buffer.contents) return;
        const uint8_t *src=(const uint8_t *)buffer.contents;
        uint8_t *dst=(uint8_t *)scanout_.base;
        const size_t row=(size_t)scanout_.width*4;
        for (uint32_t y=0; y<scanout_.height; ++y) {
            if (scanout_.overlayRows && y>=scanout_.overlayFirst && y-scanout_.overlayFirst<scanout_.overlayRows) continue;
            memcpy(dst+(size_t)y*scanout_.stride,src+(size_t)y*scanout_.stride,row);
        }
        __asm__ volatile("dsb sy" ::: "memory");
    }

    struct CpuJob {
        const uint8_t *src;
        uint8_t *dst;
        size_t srcStride,dstStride;
        uint32_t width,format;
        const uint32_t *codes;
    };
    static void cpuRow(void *context,size_t y) {
        const CpuJob &j=*static_cast<CpuJob *>(context);
        const uint8_t *s=j.src+y*j.srcStride;
        uint8_t *d=j.dst+y*j.dstStride;
        if (j.format==NGP_BGRX8888) {
            const uint32_t *sp=(const uint32_t *)s;uint32_t *dp=(uint32_t *)d;
            for(uint32_t x=0;x<j.width;++x) dp[x]=sp[x]|0xff000000u;
        } else {
            const uint16_t *sp=(const uint16_t *)s;uint32_t *dp=(uint32_t *)d;const uint32_t *c=j.codes;
            for(uint32_t x=0;x<j.width;++x) {
                const uint32_t r=c[sp[4*x]],g=c[sp[4*x+1]],b=c[sp[4*x+2]];
                dp[x]=0xff000000u|(r<<16)|(g<<8)|b;
            }
        }
    }
    Result cpuPresent(const Frame &frame) {
        const bool half=frame.format==NGP_RGBA16F_LINEAR || frame.format==NGP_RGBA16F_ENCODED;
        if(!half && frame.format!=NGP_BGRX8888) return kBadFrame;
        const size_t page=(size_t)getpagesize(),row=half?(size_t)frame.width*8:(size_t)frame.width*4;
        if(!frame.base || ((uintptr_t)frame.base&(page-1)) || frame.width!=scanout_.width || frame.height!=scanout_.height ||
           frame.stride<row || frame.stride*(frame.height-1)+row>frame.bytes) return kBadFrame;
        static uint32_t fallbackCodes[65536];
        const uint32_t *codes=nullptr;
        if(half) {
            const bool encoded=frame.format==NGP_RGBA16F_ENCODED;
            id<MTLBuffer> t=table(encoded);
            if(t && t.contents) codes=(const uint32_t *)t.contents;
            else {
                for(uint32_t i=0;i<65536;++i) fallbackCodes[i]=native_half::code((uint16_t)i,encoded);
                codes=fallbackCodes;
            }
        }
        CpuJob job={reinterpret_cast<const uint8_t *>(frame.base),reinterpret_cast<uint8_t *>(scanout_.base),frame.stride,scanout_.stride,
                    frame.width,frame.format,codes};
        for(uint32_t y=0;y<frame.height;++y) {
            if(scanout_.overlayRows && y>=scanout_.overlayFirst && y-scanout_.overlayFirst<scanout_.overlayRows) continue;
            cpuRow(&job,y);
        }
        __asm__ volatile("dsb sy" ::: "memory");
        lastCommandStatus=-2;lastCommandError=0;
        return kOk;
    }

    Result finish(id<MTLCommandBuffer> commands,const Frame &frame,bool toStaging) {
        if(NBTraceScanoutCommand)NBTraceScanoutCommand(commands,frame.sequence,(uintptr_t)frame.base,(uintptr_t)scanout_.base);
        timing_.encodeUs=elapsedUs(began_);
        uint64_t began=nowUs();
        [commands commit];
        timing_.submitUs=elapsedUs(began);began=nowUs();
        [commands waitUntilCompleted];
        timing_.waitUs=elapsedUs(began);
        lastCommandStatus=(int)commands.status;
        NSError *error=commands.error;
        lastCommandError=error?(long)error.code:0;
        if(commands.status!=MTLCommandBufferStatusCompleted)return kGpuFailed;
        const double start=commands.GPUStartTime,end=commands.GPUEndTime;
        const double us=(end-start)*1000000.0;
        if(start>0 && end>=start && us<UINT32_MAX)timing_.gpuUs=(uint32_t)us;
        if(toStaging) copyStagingToScanout(staging_);
        return kOk;
    }

    Timing timing_{};
    uint64_t began_=0;
    static constexpr unsigned kSources = 4;
    struct Source { uint32_t mapping; const void *base; size_t bytes; uint64_t used; id<MTLBuffer> buffer; };
    id<MTLBuffer> sourceFor(const Frame &frame) {
        if (!frame.mapping)
            return [device_ newBufferWithBytesNoCopy:(void *)frame.base length:frame.bytes options:MTLResourceStorageModeShared deallocator:nil];
        unsigned victim = 0;
        for (unsigned i = 0; i < kSources; ++i) {
            Source &s = sources_[i];
            if (s.buffer && s.mapping == frame.mapping && s.base == frame.base && s.bytes == frame.bytes) {s.used = ++uses_; return s.buffer;}
            if (!sources_[i].buffer || sources_[i].used < sources_[victim].used) victim = i;
        }
        id<MTLBuffer> buffer = [device_ newBufferWithBytesNoCopy:(void *)frame.base length:frame.bytes options:MTLResourceStorageModeShared deallocator:nil];
        if (buffer) sources_[victim] = {frame.mapping, frame.base, frame.bytes, ++uses_, buffer};
        return buffer;
    }
    bool validScanout() const {
        const size_t page = (size_t)getpagesize();
        return scanout_.base && !((uintptr_t)scanout_.base & (page - 1)) && scanout_.bytes && !(scanout_.bytes & (page - 1)) &&
               scanout_.width && scanout_.height && scanout_.stride >= (size_t)scanout_.width * 4 &&
               scanout_.stride * scanout_.height <= scanout_.bytes;
    }
    id<MTLDevice> device_;
    Scanout scanout_;
    id<MTLCommandQueue> queue_;
    id<MTLBuffer> target_=nil, staging_=nil, sourceCopy_=nil;
    size_t sourceCopyBytes_=0;
    int mode_=0;
    id<MTLComputePipelineState> convert_ = nil, opaque_ = nil;
    bool convertFailed_ = false, opaqueFailed_ = false;
    id<MTLBuffer> tables_[2] = {nil, nil};
    Source sources_[kSources] = {};
    uint64_t uses_ = 0;
};

}  // namespace gpupresent
'''


def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()


def patch_presenter(tree):
    p=tree/'drivers/AdrenoMetal/GpuScanoutPresenter.h'
    s=p.read_text()
    if 'class Presenter {' not in s: raise ValueError('Presenter class missing')
    prefix=s[:s.index('class Presenter {')]
    prefix=prefix.replace('#include <time.h>','#include <time.h>\n#include <dispatch/dispatch.h>')
    p.write_text(prefix+HEADER[HEADER.index('class Presenter {'):])
    return p


def patch_client(tree):
    p=tree/'drivers/AdrenoMetal/GpuScanoutClient.h'
    s=p.read_text()
    s=s.replace('    int lastResult;     // gpupresent::Result of the last frame\n',
                '    int lastResult;     // gpupresent::Result of the last frame\n'
                '    int fallbackMode;   // 0 direct GPU, 1 staging target, 2 copied source, 3 CPU, 4 failed\n'
                '    int commandStatus;  // last MTLCommandBufferStatus (negative: CPU path)\n'
                '    long commandError;  // last command buffer NSError code\n',1)
    s=s.replace('        stats_->lastResult = (int)r;\n',
                '        stats_->lastResult = (int)r;\n'
                '        stats_->fallbackMode = presenter_->lastPath;\n'
                '        stats_->commandStatus = presenter_->lastCommandStatus;\n'
                '        stats_->commandError = presenter_->lastCommandError;\n',1)
    p.write_text(s)
    return p


def patch_bridge(tree):
    p=tree/'drivers/AdrenoMetal/NativeMetalBridgePhase.h'
    s=p.read_text()
    s=s.replace('    char line[64];\n','    char line[128];\n',1)
    old='snprintf(line, sizeof line, "PF %llu/%llu r%d v%llu/%llu t%u a%llu", (unsigned long long)st.frames, (unsigned long long)st.failures,\n                             st.lastResult, (unsigned long long)st.verified, (unsigned long long)st.mismatchRows, st.lastMs,\n                             (unsigned long long)(served ? st.totalMs / served : 0));'
    new='snprintf(line, sizeof line, "PF %llu/%llu r%d m%d s%d ec%ld v%llu/%llu t%u a%llu", (unsigned long long)st.frames, (unsigned long long)st.failures,\n                             st.lastResult, st.fallbackMode, st.commandStatus, st.commandError, (unsigned long long)st.verified, (unsigned long long)st.mismatchRows, st.lastMs,\n                             (unsigned long long)(served ? st.totalMs / served : 0));'
    if old not in s: raise ValueError('PF line anchor missing')
    s=s.replace(old,new,1)
    old='snprintf(line, sizeof line, "PX %llu/%llu r%d e%x", (unsigned long long)st.frames, (unsigned long long)st.failures, st.lastResult,\n                     (unsigned)st.error);'
    new='snprintf(line, sizeof line, "PX %llu/%llu r%d m%d s%d ec%ld e%x", (unsigned long long)st.frames, (unsigned long long)st.failures, st.lastResult,\n                     st.fallbackMode, st.commandStatus, st.commandError, (unsigned)st.error);'
    if old not in s: raise ValueError('PX line anchor missing')
    s=s.replace(old,new,1)
    p.write_text(s)
    return p


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--tree',type=Path,required=True);a=ap.parse_args()
    tree=a.tree.resolve()
    changed=[patch_presenter(tree),patch_client(tree),patch_bridge(tree)]
    mp=tree/'elden-source-manifest.json'
    if mp.is_file():
        m=json.loads(mp.read_text())
        for f in changed:
            rel=f.relative_to(tree).as_posix()
            if rel in m['files']: m['files'][rel]['sha256']=sha(f)
        mp.write_text(json.dumps(m,indent=2)+'\n')
    print('PASS: patched '+', '.join(f.relative_to(tree).as_posix() for f in changed))

if __name__=='__main__':main()
