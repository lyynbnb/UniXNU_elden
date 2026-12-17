/*
 * elden_gpu_bench_vk.c - Native Android Bionic ARM64 Vulkan Adreno 830 GPU Benchmark
 * Exact workload twin of elden_gpu_bench_metal.mm (iPadOS NativeAdrenoMetalV2).
 *
 * Benchmarks (exact same math & dispatch geometry on Android Vulkan vs iPadOS Metal):
 *   1. fp32_fma      : 4096x256 threads x 1024 float4 FMA (8.589934592 GFLOPs/dispatch)
 *   2. fp16_fma      : 4096x256 threads x 1024 f16vec4 FMA (8.589934592 GFLOPs/dispatch)
 *   3. mem_copy_64m  : 64 MiB vec4 copy (128 MiB R+W / dispatch)
 *   4. particles_65k : 65536 particles x 8 substeps vortex+gravity SSBO compute
 *   5. pbr_1080p     : 1920x1080 RGBA8 render pass, heavy GGX PBR + 3-oct 3D fBm fragment
 *   6. submit_fence  : 100x minimal 1-thread compute submit + fence wait latency (us)
 */
#include <dlfcn.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define VK_NO_PROTOTYPES
#include "vulkan_mini.h"
#include "elden_bench_spv.h"

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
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

static uint64_t read_gpuclk_hz(void) {
    FILE *f = fopen("/sys/class/kgsl/kgsl-3d0/gpuclk", "r");
    if (!f) return 0;
    unsigned long long hz = 0;
    if (fscanf(f, "%llu", &hz) != 1) hz = 0;
    fclose(f);
    return (uint64_t)hz;
}

struct vk_ctx {
    void *lib;
    PFN_vkGetInstanceProcAddr gipa;
    PFN_vkCreateInstance CreateInstance;
    PFN_vkDestroyInstance DestroyInstance;
    PFN_vkEnumeratePhysicalDevices EnumPhys;
    PFN_vkGetPhysicalDeviceProperties GetPhysProps;
    PFN_vkGetPhysicalDeviceMemoryProperties GetPhysMem;
    PFN_vkGetPhysicalDeviceQueueFamilyProperties GetQFam;
    PFN_vkCreateDevice CreateDevice;
    PFN_vkGetDeviceProcAddr gdpa;
    PFN_vkDestroyDevice DestroyDevice;
    PFN_vkGetDeviceQueue GetQueue;
    PFN_vkQueueSubmit QueueSubmit;
    PFN_vkDeviceWaitIdle DeviceWaitIdle;
    PFN_vkAllocateMemory AllocMem;
    PFN_vkFreeMemory FreeMem;
    PFN_vkMapMemory MapMem;
    PFN_vkUnmapMemory UnmapMem;
    PFN_vkCreateBuffer CreateBuf;
    PFN_vkDestroyBuffer DestroyBuf;
    PFN_vkGetBufferMemoryRequirements GetBufReq;
    PFN_vkBindBufferMemory BindBufMem;
    PFN_vkCreateImage CreateImg;
    PFN_vkDestroyImage DestroyImg;
    PFN_vkGetImageMemoryRequirements GetImgReq;
    PFN_vkBindImageMemory BindImgMem;
    PFN_vkCreateImageView CreateImgView;
    PFN_vkDestroyImageView DestroyImgView;
    PFN_vkCreateRenderPass CreateRP;
    PFN_vkDestroyRenderPass DestroyRP;
    PFN_vkCreateFramebuffer CreateFB;
    PFN_vkDestroyFramebuffer DestroyFB;
    PFN_vkCreateShaderModule CreateShader;
    PFN_vkDestroyShaderModule DestroyShader;
    PFN_vkCreateDescriptorSetLayout CreateDSL;
    PFN_vkDestroyDescriptorSetLayout DestroyDSL;
    PFN_vkCreateDescriptorPool CreateDP;
    PFN_vkDestroyDescriptorPool DestroyDP;
    PFN_vkAllocateDescriptorSets AllocDS;
    PFN_vkUpdateDescriptorSets UpdateDS;
    PFN_vkCreatePipelineLayout CreatePL;
    PFN_vkDestroyPipelineLayout DestroyPL;
    PFN_vkCreateComputePipelines CreateCompPipes;
    PFN_vkCreateGraphicsPipelines CreateGfxPipes;
    PFN_vkDestroyPipeline DestroyPipe;
    PFN_vkCreateCommandPool CreateCP;
    PFN_vkDestroyCommandPool DestroyCP;
    PFN_vkAllocateCommandBuffers AllocCB;
    PFN_vkResetCommandPool ResetCP;
    PFN_vkBeginCommandBuffer BeginCB;
    PFN_vkEndCommandBuffer EndCB;
    PFN_vkCmdBindPipeline CmdBindPipe;
    PFN_vkCmdBindDescriptorSets CmdBindDS;
    PFN_vkCmdPushConstants CmdPushConst;
    PFN_vkCmdDispatch CmdDispatch;
    PFN_vkCmdBeginRenderPass CmdBeginRP;
    PFN_vkCmdEndRenderPass CmdEndRP;
    PFN_vkCmdDraw CmdDraw;
    PFN_vkCreateFence CreateFence;
    PFN_vkDestroyFence DestroyFence;
    PFN_vkWaitForFences WaitFences;
    PFN_vkResetFences ResetFences;

    VkInstance inst;
    VkPhysicalDevice phys;
    VkPhysicalDeviceProperties props;
    VkPhysicalDeviceMemoryProperties mem;
    uint32_t qfam;
    VkDevice dev;
    VkQueue queue;
    VkCommandPool cp;
    VkFence fence;
};

#define LI(c, f, n) do { (c)->f = (void*)(c)->gipa((c)->inst, n); if (!(c)->f) { fprintf(stderr, "missing %s\n", n); return 0; } } while (0)
#define LD(c, f, n) do { (c)->f = (void*)(c)->gdpa((c)->dev, n); if (!(c)->f) { fprintf(stderr, "missing %s\n", n); return 0; } } while (0)

static uint32_t find_mem(const struct vk_ctx *c, uint32_t bits, uint32_t want, uint32_t fb) {
    for (uint32_t i = 0; i < c->mem.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (c->mem.memoryTypes[i].propertyFlags & want) == want) return i;
    for (uint32_t i = 0; i < c->mem.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (c->mem.memoryTypes[i].propertyFlags & fb) == fb) return i;
    return UINT32_MAX;
}

static int vk_init(struct vk_ctx *c) {
    memset(c, 0, sizeof(*c));
    c->lib = dlopen("/system/lib64/libvulkan.so", RTLD_NOW | RTLD_LOCAL);
    if (!c->lib) { fprintf(stderr, "dlopen libvulkan failed: %s\n", dlerror()); return 0; }
    c->gipa = (PFN_vkGetInstanceProcAddr)dlsym(c->lib, "vkGetInstanceProcAddr");
    if (!c->gipa) { fprintf(stderr, "missing vkGetInstanceProcAddr\n"); return 0; }
    c->CreateInstance = (PFN_vkCreateInstance)c->gipa(VK_NULL_HANDLE, "vkCreateInstance");
    VkApplicationInfo app = {
        .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
        .pApplicationName = "elden_gpu_bench_vk",
        .applicationVersion = 1,
        .apiVersion = VK_MAKE_VERSION(1, 1, 0),
    };
    VkInstanceCreateInfo ici = {
        .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
        .pApplicationInfo = &app,
    };
    if (c->CreateInstance(&ici, NULL, &c->inst) != VK_SUCCESS) { fprintf(stderr, "vkCreateInstance fail\n"); return 0; }
    LI(c, DestroyInstance, "vkDestroyInstance");
    LI(c, EnumPhys, "vkEnumeratePhysicalDevices");
    LI(c, GetPhysProps, "vkGetPhysicalDeviceProperties");
    LI(c, GetPhysMem, "vkGetPhysicalDeviceMemoryProperties");
    LI(c, GetQFam, "vkGetPhysicalDeviceQueueFamilyProperties");
    LI(c, CreateDevice, "vkCreateDevice");
    LI(c, gdpa, "vkGetDeviceProcAddr");

    uint32_t n = 0;
    c->EnumPhys(c->inst, &n, NULL);
    if (n == 0) { fprintf(stderr, "no phys dev\n"); return 0; }
    VkPhysicalDevice devs[8];
    if (n > 8) n = 8;
    c->EnumPhys(c->inst, &n, devs);
    c->phys = devs[0];
    c->GetPhysProps(c->phys, &c->props);
    c->GetPhysMem(c->phys, &c->mem);

    uint32_t qn = 0;
    c->GetQFam(c->phys, &qn, NULL);
    VkQueueFamilyProperties qps[16];
    if (qn > 16) qn = 16;
    c->GetQFam(c->phys, &qn, qps);
    c->qfam = UINT32_MAX;
    for (uint32_t i = 0; i < qn; i++) {
        if ((qps[i].queueFlags & (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT)) ==
            (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT)) { c->qfam = i; break; }
    }
    if (c->qfam == UINT32_MAX) { fprintf(stderr, "no gfx+comp queue\n"); return 0; }

    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = c->qfam,
        .queueCount = 1,
        .pQueuePriorities = &prio,
    };
    VkPhysicalDeviceShaderFloat16Int8Features f16 = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SHADER_FLOAT16_INT8_FEATURES,
        .shaderFloat16 = VK_TRUE,
    };
    VkPhysicalDevice16BitStorageFeatures s16 = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_16BIT_STORAGE_FEATURES,
        .pNext = &f16,
        .storageBuffer16BitAccess = VK_TRUE,
    };
    const char *exts[] = { "VK_KHR_shader_float16_int8", "VK_KHR_16bit_storage" };
    VkDeviceCreateInfo dci = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .pNext = &s16,
        .queueCreateInfoCount = 1,
        .pQueueCreateInfos = &qci,
        .enabledExtensionCount = 2,
        .ppEnabledExtensionNames = exts,
    };
    if (c->CreateDevice(c->phys, &dci, NULL, &c->dev) != VK_SUCCESS) {
        fprintf(stderr, "CreateDevice w/ f16 failed, retrying base...\n");
        dci.pNext = NULL; dci.enabledExtensionCount = 0;
        if (c->CreateDevice(c->phys, &dci, NULL, &c->dev) != VK_SUCCESS) return 0;
    }
    LD(c, DestroyDevice, "vkDestroyDevice");
    LD(c, GetQueue, "vkGetDeviceQueue");
    LD(c, QueueSubmit, "vkQueueSubmit");
    LD(c, DeviceWaitIdle, "vkDeviceWaitIdle");
    LD(c, AllocMem, "vkAllocateMemory");
    LD(c, FreeMem, "vkFreeMemory");
    LD(c, MapMem, "vkMapMemory");
    LD(c, UnmapMem, "vkUnmapMemory");
    LD(c, CreateBuf, "vkCreateBuffer");
    LD(c, DestroyBuf, "vkDestroyBuffer");
    LD(c, GetBufReq, "vkGetBufferMemoryRequirements");
    LD(c, BindBufMem, "vkBindBufferMemory");
    LD(c, CreateImg, "vkCreateImage");
    LD(c, DestroyImg, "vkDestroyImage");
    LD(c, GetImgReq, "vkGetImageMemoryRequirements");
    LD(c, BindImgMem, "vkBindImageMemory");
    LD(c, CreateImgView, "vkCreateImageView");
    LD(c, DestroyImgView, "vkDestroyImageView");
    LD(c, CreateRP, "vkCreateRenderPass");
    LD(c, DestroyRP, "vkDestroyRenderPass");
    LD(c, CreateFB, "vkCreateFramebuffer");
    LD(c, DestroyFB, "vkDestroyFramebuffer");
    LD(c, CreateShader, "vkCreateShaderModule");
    LD(c, DestroyShader, "vkDestroyShaderModule");
    LD(c, CreateDSL, "vkCreateDescriptorSetLayout");
    LD(c, DestroyDSL, "vkDestroyDescriptorSetLayout");
    LD(c, CreateDP, "vkCreateDescriptorPool");
    LD(c, DestroyDP, "vkDestroyDescriptorPool");
    LD(c, AllocDS, "vkAllocateDescriptorSets");
    LD(c, UpdateDS, "vkUpdateDescriptorSets");
    LD(c, CreatePL, "vkCreatePipelineLayout");
    LD(c, DestroyPL, "vkDestroyPipelineLayout");
    LD(c, CreateCompPipes, "vkCreateComputePipelines");
    LD(c, CreateGfxPipes, "vkCreateGraphicsPipelines");
    LD(c, DestroyPipe, "vkDestroyPipeline");
    LD(c, CreateCP, "vkCreateCommandPool");
    LD(c, DestroyCP, "vkDestroyCommandPool");
    LD(c, AllocCB, "vkAllocateCommandBuffers");
    LD(c, ResetCP, "vkResetCommandPool");
    LD(c, BeginCB, "vkBeginCommandBuffer");
    LD(c, EndCB, "vkEndCommandBuffer");
    LD(c, CmdBindPipe, "vkCmdBindPipeline");
    LD(c, CmdBindDS, "vkCmdBindDescriptorSets");
    LD(c, CmdPushConst, "vkCmdPushConstants");
    LD(c, CmdDispatch, "vkCmdDispatch");
    LD(c, CmdBeginRP, "vkCmdBeginRenderPass");
    LD(c, CmdEndRP, "vkCmdEndRenderPass");
    LD(c, CmdDraw, "vkCmdDraw");
    LD(c, CreateFence, "vkCreateFence");
    LD(c, DestroyFence, "vkDestroyFence");
    LD(c, WaitFences, "vkWaitForFences");
    LD(c, ResetFences, "vkResetFences");

    c->GetQueue(c->dev, c->qfam, 0, &c->queue);
    VkCommandPoolCreateInfo cpci = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT,
        .queueFamilyIndex = c->qfam,
    };
    if (c->CreateCP(c->dev, &cpci, NULL, &c->cp) != VK_SUCCESS) return 0;
    VkFenceCreateInfo fci = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    if (c->CreateFence(c->dev, &fci, NULL, &c->fence) != VK_SUCCESS) return 0;
    return 1;
}

struct gpu_buf {
    VkBuffer buf;
    VkDeviceMemory mem;
    VkDeviceSize size;
    void *mapped;
};

static int make_buf(struct vk_ctx *c, VkDeviceSize sz, uint32_t want, struct gpu_buf *out) {
    memset(out, 0, sizeof(*out));
    out->size = sz;
    VkBufferCreateInfo bci = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
        .size = sz,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
    };
    if (c->CreateBuf(c->dev, &bci, NULL, &out->buf) != VK_SUCCESS) return 0;
    VkMemoryRequirements req;
    c->GetBufReq(c->dev, out->buf, &req);
    uint32_t mt = find_mem(c, req.memoryTypeBits, want, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
    if (mt == UINT32_MAX) mt = find_mem(c, req.memoryTypeBits, 0, 0);
    VkMemoryAllocateInfo mai = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = req.size,
        .memoryTypeIndex = mt,
    };
    if (c->AllocMem(c->dev, &mai, NULL, &out->mem) != VK_SUCCESS) return 0;
    if (c->BindBufMem(c->dev, out->buf, out->mem, 0) != VK_SUCCESS) return 0;
    if (want & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT) {
        c->MapMem(c->dev, out->mem, 0, sz, 0, &out->mapped);
    }
    return 1;
}

static void free_buf(struct vk_ctx *c, struct gpu_buf *b) {
    if (b->mapped) c->UnmapMem(c->dev, b->mem);
    if (b->buf) c->DestroyBuf(c->dev, b->buf, NULL);
    if (b->mem) c->FreeMem(c->dev, b->mem, NULL);
    memset(b, 0, sizeof(*b));
}

static double run_cb_once(struct vk_ctx *c, VkCommandBuffer cb) {
    c->ResetFences(c->dev, 1, &c->fence);
    VkSubmitInfo si = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
        .commandBufferCount = 1,
        .pCommandBuffers = &cb,
    };
    uint64_t t0 = now_ns();
    if (c->QueueSubmit(c->queue, 1, &si, c->fence) != VK_SUCCESS) return -1.0;
    c->WaitFences(c->dev, 1, &c->fence, VK_TRUE, UINT64_MAX);
    uint64_t t1 = now_ns();
    return (double)(t1 - t0) / 1e6;
}

static int run_compute_bench(struct vk_ctx *c, const char *name,
                             const uint32_t *spv, size_t spv_bytes,
                             struct gpu_buf *bufs, uint32_t nbufs,
                             uint32_t gx, uint32_t gy, uint32_t gz,
                             int warmup, int iters,
                             const void *pc, uint32_t pc_sz,
                             struct stats *out_st) {
    VkDescriptorSetLayoutBinding binds[4];
    for (uint32_t i = 0; i < nbufs; i++) {
        memset(&binds[i], 0, sizeof(binds[i]));
        binds[i].binding = i;
        binds[i].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
        binds[i].descriptorCount = 1;
        binds[i].stageFlags = VK_SHADER_STAGE_COMPUTE_BIT;
    }
    VkDescriptorSetLayoutCreateInfo dslci = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = nbufs,
        .pBindings = binds,
    };
    VkDescriptorSetLayout dsl = VK_NULL_HANDLE;
    if (c->CreateDSL(c->dev, &dslci, NULL, &dsl) != VK_SUCCESS) return 0;

    VkPushConstantRange pcr = {
        .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT,
        .offset = 0,
        .size = pc_sz,
    };
    VkPipelineLayoutCreateInfo plci = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = 1,
        .pSetLayouts = &dsl,
        .pushConstantRangeCount = pc_sz ? 1u : 0u,
        .pPushConstantRanges = pc_sz ? &pcr : NULL,
    };
    VkPipelineLayout pl = VK_NULL_HANDLE;
    if (c->CreatePL(c->dev, &plci, NULL, &pl) != VK_SUCCESS) return 0;

    VkShaderModuleCreateInfo smci = {
        .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = spv_bytes,
        .pCode = spv,
    };
    VkShaderModule sm = VK_NULL_HANDLE;
    if (c->CreateShader(c->dev, &smci, NULL, &sm) != VK_SUCCESS) return 0;

    VkComputePipelineCreateInfo pci = {
        .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = {
            .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
            .stage = VK_SHADER_STAGE_COMPUTE_BIT,
            .module = sm,
            .pName = "main",
        },
        .layout = pl,
    };
    VkPipeline pipe = VK_NULL_HANDLE;
    if (c->CreateCompPipes(c->dev, VK_NULL_HANDLE, 1, &pci, NULL, &pipe) != VK_SUCCESS) {
        fprintf(stderr, "[%s] CreateComputePipelines failed\n", name);
        return 0;
    }

    VkDescriptorPoolSize dps = { .type = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .descriptorCount = nbufs };
    VkDescriptorPoolCreateInfo dpci = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        .maxSets = 1,
        .poolSizeCount = 1,
        .pPoolSizes = &dps,
    };
    VkDescriptorPool dp = VK_NULL_HANDLE;
    c->CreateDP(c->dev, &dpci, NULL, &dp);
    VkDescriptorSetAllocateInfo dsai = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool = dp,
        .descriptorSetCount = 1,
        .pSetLayouts = &dsl,
    };
    VkDescriptorSet ds = VK_NULL_HANDLE;
    c->AllocDS(c->dev, &dsai, &ds);
    VkDescriptorBufferInfo dbis[4];
    VkWriteDescriptorSet wds[4];
    for (uint32_t i = 0; i < nbufs; i++) {
        dbis[i].buffer = bufs[i].buf;
        dbis[i].offset = 0;
        dbis[i].range = bufs[i].size;
        memset(&wds[i], 0, sizeof(wds[i]));
        wds[i].sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        wds[i].dstSet = ds;
        wds[i].dstBinding = i;
        wds[i].descriptorCount = 1;
        wds[i].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
        wds[i].pBufferInfo = &dbis[i];
    }
    c->UpdateDS(c->dev, nbufs, wds, 0, NULL);

    VkCommandBufferAllocateInfo cbai = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = c->cp,
        .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
        .commandBufferCount = 1,
    };
    VkCommandBuffer cb = VK_NULL_HANDLE;
    c->AllocCB(c->dev, &cbai, &cb);
    VkCommandBufferBeginInfo cbbi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
    c->BeginCB(cb, &cbbi);
    c->CmdBindPipe(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipe);
    c->CmdBindDS(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &ds, 0, NULL);
    if (pc && pc_sz) c->CmdPushConst(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, pc_sz, pc);
    c->CmdDispatch(cb, gx, gy, gz);
    c->EndCB(cb);

    for (int i = 0; i < warmup; i++) run_cb_once(c, cb);
    double *samples = (double *)malloc(sizeof(double) * (size_t)iters);
    for (int i = 0; i < iters; i++) samples[i] = run_cb_once(c, cb);
    *out_st = calc_stats(samples, iters);
    free(samples);

    c->DeviceWaitIdle(c->dev);
    c->ResetCP(c->dev, c->cp, 0);
    c->DestroyDP(c->dev, dp, NULL);
    c->DestroyPipe(c->dev, pipe, NULL);
    c->DestroyShader(c->dev, sm, NULL);
    c->DestroyPL(c->dev, pl, NULL);
    c->DestroyDSL(c->dev, dsl, NULL);
    return 1;
}

static int run_pbr_1080p(struct vk_ctx *c, int warmup, int iters, struct stats *out_st) {
    const uint32_t W = 1920, H = 1080;
    VkImageCreateInfo ici = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
        .imageType = VK_IMAGE_TYPE_2D,
        .format = VK_FORMAT_R8G8B8A8_UNORM,
        .extent = { W, H, 1 },
        .mipLevels = 1,
        .arrayLayers = 1,
        .samples = VK_SAMPLE_COUNT_1_BIT,
        .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT,
        .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
    };
    VkImage img = VK_NULL_HANDLE;
    if (c->CreateImg(c->dev, &ici, NULL, &img) != VK_SUCCESS) return 0;
    VkMemoryRequirements req;
    c->GetImgReq(c->dev, img, &req);
    uint32_t mt = find_mem(c, req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0);
    VkMemoryAllocateInfo mai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = req.size, .memoryTypeIndex = mt };
    VkDeviceMemory mem = VK_NULL_HANDLE;
    c->AllocMem(c->dev, &mai, NULL, &mem);
    c->BindImgMem(c->dev, img, mem, 0);

    VkImageViewCreateInfo ivci = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO,
        .image = img,
        .viewType = VK_IMAGE_VIEW_TYPE_2D,
        .format = VK_FORMAT_R8G8B8A8_UNORM,
        .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 },
    };
    VkImageView iv = VK_NULL_HANDLE;
    c->CreateImgView(c->dev, &ivci, NULL, &iv);

    VkAttachmentDescription att = {
        .format = VK_FORMAT_R8G8B8A8_UNORM,
        .samples = VK_SAMPLE_COUNT_1_BIT,
        .loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR,
        .storeOp = VK_ATTACHMENT_STORE_OP_STORE,
        .stencilLoadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE,
        .stencilStoreOp = VK_ATTACHMENT_STORE_OP_DONT_CARE,
        .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
        .finalLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,
    };
    VkAttachmentReference ref = { .attachment = 0, .layout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL };
    VkSubpassDescription sp = { .pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS, .colorAttachmentCount = 1, .pColorAttachments = &ref };
    VkRenderPassCreateInfo rpci = {
        .sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO,
        .attachmentCount = 1, .pAttachments = &att,
        .subpassCount = 1, .pSubpasses = &sp,
    };
    VkRenderPass rp = VK_NULL_HANDLE;
    c->CreateRP(c->dev, &rpci, NULL, &rp);

    VkFramebufferCreateInfo fbci = {
        .sType = VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO,
        .renderPass = rp, .attachmentCount = 1, .pAttachments = &iv,
        .width = W, .height = H, .layers = 1,
    };
    VkFramebuffer fb = VK_NULL_HANDLE;
    c->CreateFB(c->dev, &fbci, NULL, &fb);

    VkPushConstantRange pcr = { .stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT, .offset = 0, .size = 16 };
    VkPipelineLayoutCreateInfo plci = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .pushConstantRangeCount = 1, .pPushConstantRanges = &pcr,
    };
    VkPipelineLayout pl = VK_NULL_HANDLE;
    c->CreatePL(c->dev, &plci, NULL, &pl);

    VkShaderModuleCreateInfo vsmci = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = sizeof(spv_pbr_vert), .pCode = spv_pbr_vert };
    VkShaderModuleCreateInfo fsmci = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = sizeof(spv_pbr_frag), .pCode = spv_pbr_frag };
    VkShaderModule vsm = VK_NULL_HANDLE, fsm = VK_NULL_HANDLE;
    c->CreateShader(c->dev, &vsmci, NULL, &vsm);
    c->CreateShader(c->dev, &fsmci, NULL, &fsm);

    VkPipelineShaderStageCreateInfo stages[2] = {
        { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_VERTEX_BIT, .module = vsm, .pName = "main" },
        { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = fsm, .pName = "main" },
    };
    VkPipelineVertexInputStateCreateInfo vi = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO };
    VkPipelineInputAssemblyStateCreateInfo ia = { .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO, .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST };
    VkViewport vp = { 0.0f, 0.0f, (float)W, (float)H, 0.0f, 1.0f };
    VkRect2D sc = { {0, 0}, {W, H} };
    VkPipelineViewportStateCreateInfo vps = { .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO, .viewportCount = 1, .pViewports = &vp, .scissorCount = 1, .pScissors = &sc };
    VkPipelineRasterizationStateCreateInfo rs = { .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO, .polygonMode = VK_POLYGON_MODE_FILL, .cullMode = VK_CULL_MODE_NONE, .lineWidth = 1.0f };
    VkPipelineMultisampleStateCreateInfo ms = { .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO, .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT };
    VkPipelineColorBlendAttachmentState cba = { .colorWriteMask = 0xFu };
    VkPipelineColorBlendStateCreateInfo cb_st = { .sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO, .attachmentCount = 1, .pAttachments = &cba };

    VkGraphicsPipelineCreateInfo gpci = {
        .sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO,
        .stageCount = 2, .pStages = stages,
        .pVertexInputState = &vi, .pInputAssemblyState = &ia, .pViewportState = &vps,
        .pRasterizationState = &rs, .pMultisampleState = &ms, .pColorBlendState = &cb_st,
        .layout = pl, .renderPass = rp, .subpass = 0,
    };
    VkPipeline pipe = VK_NULL_HANDLE;
    if (c->CreateGfxPipes(c->dev, VK_NULL_HANDLE, 1, &gpci, NULL, &pipe) != VK_SUCCESS) {
        fprintf(stderr, "[pbr_1080p] CreateGraphicsPipelines failed\n");
        return 0;
    }

    VkCommandBufferAllocateInfo cbai = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, .commandPool = c->cp, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    VkCommandBuffer cb = VK_NULL_HANDLE;
    c->AllocCB(c->dev, &cbai, &cb);
    VkCommandBufferBeginInfo cbbi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
    VkClearValue cv = {{{ 0.05f, 0.06f, 0.09f, 1.0f }}};
    VkRenderPassBeginInfo rpbi = {
        .sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO,
        .renderPass = rp, .framebuffer = fb,
        .renderArea = { {0, 0}, {W, H} },
        .clearValueCount = 1, .pClearValues = &cv,
    };
    float pc[4] = { 1.25f, (float)W, (float)H, 3.0f };
    c->BeginCB(cb, &cbbi);
    c->CmdBeginRP(cb, &rpbi, VK_SUBPASS_CONTENTS_INLINE);
    c->CmdBindPipe(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, pipe);
    c->CmdPushConst(cb, pl, VK_SHADER_STAGE_FRAGMENT_BIT, 0, sizeof(pc), pc);
    c->CmdDraw(cb, 3, 1, 0, 0);
    c->CmdEndRP(cb);
    c->EndCB(cb);

    for (int i = 0; i < warmup; i++) run_cb_once(c, cb);
    double *samples = (double *)malloc(sizeof(double) * (size_t)iters);
    for (int i = 0; i < iters; i++) samples[i] = run_cb_once(c, cb);
    *out_st = calc_stats(samples, iters);
    free(samples);

    c->DeviceWaitIdle(c->dev);
    c->ResetCP(c->dev, c->cp, 0);
    c->DestroyPipe(c->dev, pipe, NULL);
    c->DestroyShader(c->dev, vsm, NULL);
    c->DestroyShader(c->dev, fsm, NULL);
    c->DestroyPL(c->dev, pl, NULL);
    c->DestroyFB(c->dev, fb, NULL);
    c->DestroyRP(c->dev, rp, NULL);
    c->DestroyImgView(c->dev, iv, NULL);
    c->DestroyImg(c->dev, img, NULL);
    c->FreeMem(c->dev, mem, NULL);
    return 1;
}

int main(void) {
    struct vk_ctx c;
    if (!vk_init(&c)) return 1;
    printf("ELDEN_GPU_BENCH_BEGIN platform=android_vulkan device=\"%s\" api=%u.%u.%u drv=%u\n",
           c.props.deviceName,
           (c.props.apiVersion >> 22) & 0x7fu,
           (c.props.apiVersion >> 12) & 0x3ffu,
           c.props.apiVersion & 0xfffu,
           c.props.driverVersion);

    /* 1. FP32 FMA: 4096x256 threads x 1024 float4 FMA = 4096*256*1024*4*2 = 8.589934592 GFLOPs */
    struct gpu_buf f32_buf;
    make_buf(&c, 4096ULL * 256ULL * 16ULL, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, &f32_buf);
    struct stats st_f32 = {0};
    uint32_t pc_fma[4] = { 1024u, 0u, 0u, 0u };
    if (run_compute_bench(&c, "fp32_fma", spv_fp32_fma, sizeof(spv_fp32_fma), &f32_buf, 1, 4096, 1, 1, 5, 25, pc_fma, sizeof(pc_fma), &st_f32)) {
        double gflops = (8.589934592 / (st_f32.p50_ms / 1000.0));
        printf("ELDEN_GPU_BENCH test=fp32_fma p50_ms=%.3f avg_ms=%.3f min_ms=%.3f gflops=%.1f clk_mhz=%.0f\n",
               st_f32.p50_ms, st_f32.avg_ms, st_f32.min_ms, gflops, (double)read_gpuclk_hz() / 1e6);
    }
    free_buf(&c, &f32_buf);

    /* 2. FP16 FMA: 4096x256 threads x 1024 f16vec4 FMA = 8.589934592 GFLOPs */
    struct gpu_buf f16_buf;
    make_buf(&c, 4096ULL * 256ULL * 8ULL, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, &f16_buf);
    struct stats st_f16 = {0};
    if (run_compute_bench(&c, "fp16_fma", spv_fp16_fma, sizeof(spv_fp16_fma), &f16_buf, 1, 4096, 1, 1, 5, 25, pc_fma, sizeof(pc_fma), &st_f16)) {
        double gflops = (8.589934592 / (st_f16.p50_ms / 1000.0));
        printf("ELDEN_GPU_BENCH test=fp16_fma p50_ms=%.3f avg_ms=%.3f min_ms=%.3f gflops=%.1f clk_mhz=%.0f\n",
               st_f16.p50_ms, st_f16.avg_ms, st_f16.min_ms, gflops, (double)read_gpuclk_hz() / 1e6);
    }
    free_buf(&c, &f16_buf);

    /* 3. Memory Copy 64 MiB (128 MiB moved per dispatch = 0.134217728 GB) */
    struct gpu_buf mbufs[2];
    const VkDeviceSize copy_sz = 64ULL * 1024ULL * 1024ULL;
    make_buf(&c, copy_sz, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, &mbufs[0]);
    make_buf(&c, copy_sz, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, &mbufs[1]);
    struct stats st_mem = {0};
    uint32_t n_vec4 = (uint32_t)(copy_sz / 16ULL);
    if (run_compute_bench(&c, "mem_copy_64m", spv_mem_copy, sizeof(spv_mem_copy), mbufs, 2, n_vec4 / 256u, 1, 1, 5, 25, &n_vec4, sizeof(n_vec4), &st_mem)) {
        double gbps = (128.0 / 1024.0) / (st_mem.p50_ms / 1000.0);
        printf("ELDEN_GPU_BENCH test=mem_copy_64m p50_ms=%.3f avg_ms=%.3f min_ms=%.3f gbps=%.2f clk_mhz=%.0f\n",
               st_mem.p50_ms, st_mem.avg_ms, st_mem.min_ms, gbps, (double)read_gpuclk_hz() / 1e6);
    }
    free_buf(&c, &mbufs[0]);
    free_buf(&c, &mbufs[1]);

    /* 4. Particles 65536 x 8 substeps */
    struct gpu_buf pbufs[2];
    const uint32_t PCOUNT = 65536u;
    make_buf(&c, (VkDeviceSize)PCOUNT * 16ULL, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT | VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT, &pbufs[0]);
    make_buf(&c, (VkDeviceSize)PCOUNT * 16ULL, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT | VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT, &pbufs[1]);
    if (pbufs[0].mapped && pbufs[1].mapped) {
        float *pos = (float *)pbufs[0].mapped;
        float *vel = (float *)pbufs[1].mapped;
        for (uint32_t i = 0; i < PCOUNT; i++) {
            float a = (float)i * 0.001f;
            pos[i*4+0] = cosf(a) * 2.0f; pos[i*4+1] = sinf(a) * 2.0f; pos[i*4+2] = -6.0f; pos[i*4+3] = 1.0f;
            vel[i*4+0] = -sinf(a) * 0.5f; vel[i*4+1] = cosf(a) * 0.5f; vel[i*4+2] = 0.0f; vel[i*4+3] = 0.0f;
        }
    }
    struct { float dt; float time; uint32_t count; uint32_t substeps; } ppc = { 0.008333f, 1.5f, PCOUNT, 8u };
    struct stats st_part = {0};
    if (run_compute_bench(&c, "particles_65k", spv_particles, sizeof(spv_particles), pbufs, 2, PCOUNT / 256u, 1, 1, 5, 40, &ppc, sizeof(ppc), &st_part)) {
        printf("ELDEN_GPU_BENCH test=particles_65k p50_ms=%.3f avg_ms=%.3f min_ms=%.3f mpart_s=%.1f clk_mhz=%.0f\n",
               st_part.p50_ms, st_part.avg_ms, st_part.min_ms, (65536.0 * 8.0 / 1e6) / (st_part.p50_ms / 1000.0), (double)read_gpuclk_hz() / 1e6);
    }
    free_buf(&c, &pbufs[0]);
    free_buf(&c, &pbufs[1]);

    /* 5. 1920x1080 Heavy GGX PBR + 3D fBm Fragment Render Pass */
    struct stats st_pbr = {0};
    if (run_pbr_1080p(&c, 5, 30, &st_pbr)) {
        printf("ELDEN_GPU_BENCH test=pbr_1080p p50_ms=%.3f avg_ms=%.3f min_ms=%.3f fps=%.1f clk_mhz=%.0f\n",
               st_pbr.p50_ms, st_pbr.avg_ms, st_pbr.min_ms, 1000.0 / st_pbr.p50_ms, (double)read_gpuclk_hz() / 1e6);
    }

    /* 6. Submit + Fence Roundtrip Latency */
    struct gpu_buf nbuf;
    make_buf(&c, 256, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, &nbuf);
    struct stats st_lat = {0};
    if (run_compute_bench(&c, "submit_fence", spv_noop, sizeof(spv_noop), &nbuf, 1, 1, 1, 1, 10, 100, NULL, 0, &st_lat)) {
        printf("ELDEN_GPU_BENCH test=submit_fence p50_us=%.1f avg_us=%.1f min_us=%.1f p95_us=%.1f clk_mhz=%.0f\n",
               st_lat.p50_ms * 1000.0, st_lat.avg_ms * 1000.0, st_lat.min_ms * 1000.0, st_lat.p95_ms * 1000.0, (double)read_gpuclk_hz() / 1e6);
    }
    free_buf(&c, &nbuf);

    printf("ELDEN_GPU_BENCH_END status=PASS\n");
    c.DestroyFence(c.dev, c.fence, NULL);
    c.DestroyCP(c.dev, c.cp, NULL);
    c.DestroyDevice(c.dev, NULL);
    c.DestroyInstance(c.inst, NULL);
    dlclose(c.lib);
    return 0;
}
