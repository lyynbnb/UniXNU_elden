/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* IOPMPowerSource lifecycle follows sheng; all transport/property IDs are Elden's.
 * One writer is the PMIC worker, never the DSP receive callback. Charger control
 * remains firmware-owned. Defaults never publish unqualified or zero-filled SOC.
 */
#include <IOKit/IOLib.h>
#include <IOKit/IOService.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IOLocks.h>
#include <kern/clock.h>
#include <IOKit/pwr_mgt/IOPMPowerSource.h>
#include <libkern/c++/OSBoolean.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSSymbol.h>
#include <mach/kmod.h>
#include <pexpert/pexpert.h>
#include "BatterySnapshot.h"
#include "BatteryRuntime.h"

extern kmod_info_t g_kernel_kmod_info;
extern "C" void elden_battery_static_init(void) __asm__("__GLOBAL__sub_I_BatteryRuntime.cpp");
extern "C" void elden_usb_log_putc(char);
extern "C" {
volatile int32_t elden_battery_stats[10];
volatile int32_t elden_battery_ac_connected=-1;
extern volatile uint32_t elden_ucsi_stats[10] __attribute__((weak_import));
extern volatile uint32_t elden_ucsi_ports[2][6] __attribute__((weak_import));
void elden_tsens_probe(void) __attribute__((weak_import));
void elden_tsens_level_probe(void) __attribute__((weak_import));
void elden_tsens_level_tick(void) __attribute__((weak_import));
}
namespace {
EldenBatteryContract contract;
EldenBatteryGate batteryReadiness;
EldenAcDebounce acDebounce;
IOSimpleLock *temperatureLock;
struct {int centi;uint32_t epoch,cycle;uint64_t deadline;} temperatureCache;
bool configured;
void report(const char *text) {for(const char *p=text;*p;++p)elden_usb_log_putc(*p);}
uint64_t nowMs(void) {
    uint64_t ns=0;
    absolutetime_to_nanoseconds(mach_absolute_time(),&ns);
    return ns/1000000ULL;
}
bool ucsiExplicitlyDisconnected(void) {
    if(!&elden_ucsi_stats[0] || !&elden_ucsi_ports[0][0])return false;
    if(__atomic_load_n(&elden_ucsi_stats[0],__ATOMIC_ACQUIRE)!=2u)return false;
    return (__atomic_load_n(&elden_ucsi_ports[0][0],__ATOMIC_ACQUIRE)&1u)==0u &&
           (__atomic_load_n(&elden_ucsi_ports[1][0],__ATOMIC_ACQUIRE)&1u)==0u;
}
struct EldenAdapterPower {
    bool valid;
    bool pd;
    int type;
    int mv;
    int ma;
    int totalIbus;
    int watts;
    int mw;
};
bool hasRaw(const EldenChargeRawSnapshot &raw,unsigned field) {
    return (raw.valid & (UINT64_C(1)<<field))!=0;
}
bool computeMaxCapacityPercent(const EldenBatterySnapshot &s,int *outPct) {
    if(!(s.optional&EldenBatteryFullKnown) || !(s.optional&EldenBatteryDesignKnown))return false;
    if(s.design_mah<=0 || s.full_mah<=0)return false;
    int64_t pct=((int64_t)s.full_mah*100+(int64_t)s.design_mah-1)/(int64_t)s.design_mah;
    if(pct<1)pct=1;
    if(pct>100)pct=100;
    if(outPct)*outPct=(int)pct;
    return true;
}
int64_t signedRaw(uint32_t v) {
    return v>=UINT32_C(0x80000000)?(int64_t)v-INT64_C(4294967296):(int64_t)v;
}
/* Read-only adapter power telemetry (0 PMIC writes, 0 UCSI writes): promote
 * adapter type to UsbRealType when 6..8 (PD), measure actual input current from
 * TotalIbus (mA, field 33) with UsbCurrent/WlsCurrent (uA->mA) fallback -- never
 * substitute UsbMax (e.g. 900 mA) as measured current or inflated usb-w=5. */
EldenAdapterPower validateAdapterPower(const EldenChargeRawSnapshot &raw,bool external) {
    EldenAdapterPower ap={false,false,0,0,0,-1,0,0};
    if(!external)return ap;
    const bool usbOn=hasRaw(raw,EldenChargeUsbOnline) && raw.value[EldenChargeUsbOnline].raw!=0;
    const bool wlsOn=hasRaw(raw,EldenChargeWlsOnline) && raw.value[EldenChargeWlsOnline].raw!=0;
    if(!usbOn && !wlsOn)return ap;
    int adapter=0;
    if(hasRaw(raw,EldenChargeUsbAdapter) && raw.value[EldenChargeUsbAdapter].raw>0)
        adapter=(int)raw.value[EldenChargeUsbAdapter].raw;
    else if(hasRaw(raw,EldenChargeUsbType))
        adapter=(int)raw.value[EldenChargeUsbType].raw;
    if(adapter<6 && hasRaw(raw,EldenChargeUsbRealType)) {
        int realType=(int)raw.value[EldenChargeUsbRealType].raw;
        if(realType>=6 && realType<=8)adapter=realType;
    }
    int64_t mv=0;
    if(usbOn && hasRaw(raw,EldenChargeUsbVoltage))
        mv=signedRaw(raw.value[EldenChargeUsbVoltage].raw)/1000;
    else if(wlsOn && hasRaw(raw,EldenChargeWlsVoltage))
        mv=signedRaw(raw.value[EldenChargeWlsVoltage].raw)/1000;
    if(mv<0 || mv>30000)mv=0;
    int64_t totalIbus=-1;
    if(hasRaw(raw,EldenChargeTotalIbus)) {
        int64_t v=signedRaw(raw.value[EldenChargeTotalIbus].raw);
        if(v<0)v=-v;
        if(v<=15000)totalIbus=v;
    }
    int64_t curMa=0;
    if(usbOn && hasRaw(raw,EldenChargeUsbCurrent))
        curMa=signedRaw(raw.value[EldenChargeUsbCurrent].raw)/1000;
    else if(wlsOn && hasRaw(raw,EldenChargeWlsCurrent))
        curMa=signedRaw(raw.value[EldenChargeWlsCurrent].raw)/1000;
    if(curMa<0)curMa=-curMa;
    if(curMa>15000)curMa=0;
    int64_t ma=(totalIbus>0)?totalIbus:curMa;
    int mw=(mv>0 && ma>0)?(int)((mv*ma)/1000):0;
    int watts=(mv>0 && ma>0)?(int)((mv*ma+500000)/1000000):0;
    ap.valid=(mv>0 || ma>0 || adapter>0);
    ap.pd=(adapter>=6 && adapter<=8);
    ap.type=adapter;ap.mv=(int)mv;ap.ma=(int)ma;
    ap.totalIbus=(int)totalIbus;ap.watts=watts;ap.mw=mw;
    return ap;
}
void cacheTemperature(const EldenBatterySnapshot *s,uint64_t age_ms){
    if(!temperatureLock)return;
    uint64_t deadline=0;
    if(s&&age_ms<=10000)clock_interval_to_deadline((uint32_t)(10000-age_ms),kMillisecondScale,&deadline);
    IOSimpleLockLock(temperatureLock);
    if(s){temperatureCache.centi=s->temperature_centi_c;temperatureCache.epoch=s->epoch;temperatureCache.cycle=s->cycle;}
    temperatureCache.deadline=deadline;
    IOSimpleLockUnlock(temperatureLock);
}
}
class EldenBattery : public IOPMPowerSource {
    OSDeclareDefaultStructors(EldenBattery)
    bool published=false;
    void number(const char *key,int64_t value,unsigned bits=32) {
        const OSSymbol *k=OSSymbol::withCString(key);
        OSNumber *v=OSNumber::withNumber((unsigned long long)value,bits);
        if(k && v)setPSProperty(k,v);
        OSSafeReleaseNULL(v);OSSafeReleaseNULL(k);
    }
    void flag(const char *key,bool value) {
        const OSSymbol *k=OSSymbol::withCString(key);
        if(k)setPSProperty(k,value?kOSBooleanTrue:kOSBooleanFalse);
        OSSafeReleaseNULL(k);
    }
    void remove(const char *key) {
        if(properties)properties->removeObject(key);
        removeProperty(key);settingsChangedSinceUpdate=true;
    }
    void optional(const char *key,bool known,int value) {
        if(known)number(key,value);else remove(key);
    }
public:
    void publish(const EldenBatterySnapshot &s,const EldenChargeRawSnapshot &raw,uint64_t ageMs) {
        EldenBatterySnapshot eff=s;
        int debouncedExternal=eff.external?1:0;
        const int debounceState=elden_ac_debounce(
            &acDebounce,1,eff.external?1:0,ucsiExplicitlyDisconnected()?1:0,nowMs(),&debouncedExternal);
        const bool acPendingDrop=(debounceState==EldenAcDebouncePending);
        if(acPendingDrop) {
            eff.external=(debouncedExternal!=0);
            if(eff.external) {eff.warn=false;eff.critical=false;}
        }
        setBatteryInstalled(eff.present);setExternalConnected(eff.external);
        /* Match UniXNU-sheng PR #147 (e321195): powerd reads AppleRawExternalConnected
         * to decide whether displayed SOC may rise while charging. */
        flag("AppleRawExternalConnected",eff.external);
        __atomic_store_n(&elden_battery_ac_connected,eff.external?1:0,__ATOMIC_RELEASE);
        if(!acPendingDrop)setExternalChargeCapable(eff.external_charge_capable);
        setIsCharging(eff.charging);setAtWarnLevel(eff.warn);setAtCriticalLevel(eff.critical);
        /* Match sheng's percent/100 convention; raw mAh remain separate keys. */
        setCurrentCapacity((unsigned)eff.percent);setMaxCapacity(100);
        setVoltage((unsigned)eff.voltage_mv);setAmperage(eff.current_ma);
        setTimeRemaining(eff.optional&EldenBatteryTimeKnown?eff.time_remaining_min:0xffff);
        optional("CycleCount",eff.optional&EldenBatteryCyclesKnown,eff.cycles);
        number("Temperature",eff.temperature_centi_c);number("InstantAmperage",eff.current_ma);
        optional("AppleRawCurrentCapacity",eff.optional&EldenBatteryCounterKnown,eff.remaining_mah);
        optional("AppleRawMaxCapacity",eff.optional&EldenBatteryFullKnown,eff.full_mah);
        optional("NominalChargeCapacity",eff.optional&EldenBatteryFullKnown,eff.full_mah);
        optional("DesignCapacity",eff.optional&EldenBatteryDesignKnown,eff.design_mah);
        /* Wave 28f read-only battery health: publish MaximumCapacityPercent only
         * (never publish Serial, BatteryData, or AppleAuthCPRelay). */
        int maxCapPct=0;
        bool maxCapKnown=computeMaxCapacityPercent(eff,&maxCapPct);
        optional("MaximumCapacityPercent",maxCapKnown,maxCapPct);
        number("PermanentFailureStatus",0);
        EldenAdapterPower ap=validateAdapterPower(raw,eff.external);
        const uint32_t slowChargingReason=(eff.external && ap.valid && ap.mw>0 && ap.mw<7500 && eff.current_ma<0)?1u:0u;
        if(OSDictionary *cdata=OSDictionary::withCapacity(4)) {
            const auto putNum=[&](const char *k,uint32_t v) {
                OSNumber *n=OSNumber::withNumber((unsigned long long)v,32);
                if(n) {cdata->setObject(k,n);n->release();}
            };
            const uint32_t notChargingReason=(!eff.external || eff.charging)?0u:(eff.input_suspended?0x400000u:0x1u);
            putNum("IsCharging",eff.charging?1u:0u);
            putNum("NotChargingReason",notChargingReason);
            putNum("SlowChargingReason",slowChargingReason);
            const OSSymbol *ckey=OSSymbol::withCString("ChargerData");
            if(ckey)setPSProperty(ckey,cdata);
            OSSafeReleaseNULL(ckey);
            cdata->release();
        }
        if(eff.external && ap.valid && ap.mv>0 && ap.ma>0) {
            if(OSDictionary *adet=OSDictionary::withCapacity(4)) {
                const auto putAd=[&](const char *k,uint32_t v) {
                    OSNumber *n=OSNumber::withNumber((unsigned long long)v,32);
                    if(n) {adet->setObject(k,n);n->release();}
                };
                putAd("Watts",(uint32_t)ap.watts);
                putAd("Current",(uint32_t)ap.ma);
                putAd("Voltage",(uint32_t)ap.mv);
                const OSSymbol *akey=OSSymbol::withCString("AdapterDetails");
                if(akey)setPSProperty(akey,adet);
                OSSafeReleaseNULL(akey);
                adet->release();
            }
        } else {
            remove("AdapterDetails");
        }
        flag("FullyCharged",eff.fully_charged);flag("BatteryDataValid",true);
        remove("ErrorCondition");remove("EldenBatteryFailure");remove("EldenBatteryFailedEpoch");
        number("EldenBatteryEpoch",eff.epoch);number("EldenBatteryCycle",eff.cycle);
        number("EldenBatteryUnitsProfile",contract.profile);
        number("EldenBatterySampleAgeMs",(int64_t)ageMs,64);
        number("EldenBatteryCurrentMultiplier",contract.current_multiplier);
        optional("EldenAdapterType",ap.valid,ap.type);
        optional("EldenAdapterVoltageMv",ap.valid && ap.mv>0,ap.mv);
        optional("EldenAdapterCurrentMa",ap.valid && ap.ma>0,ap.ma);
        optional("EldenAdapterTotalIbusMa",ap.valid && ap.totalIbus>=0,ap.totalIbus);
        optional("EldenAdapterMeasuredWatts",ap.valid && ap.mv>0 && ap.ma>0,ap.watts);
        optional("EldenAdapterMeasuredMw",ap.valid && ap.mw>0,ap.mw);
        if(ap.valid)flag("EldenAdapterIsPD",ap.pd);else remove("EldenAdapterIsPD");
        /* Independent gauge/USB/WLS raw scalars retain their validity mask.
         * No cell average, per-port label, input sum or invented AdapterDetails. */
        OSData *data=OSData::withBytes(&raw,sizeof(raw));
        const OSSymbol *key=OSSymbol::withCString("EldenPmicRawSnapshot");
        if(data && key)setPSProperty(key,data);
        OSSafeReleaseNULL(data);OSSafeReleaseNULL(key);
        updateStatus();
        if(!published){published=true;registerService();}
    }
    void unavailable(uint32_t epoch,int reason) {
        if(!published)return;
        /* powerd may not understand our validity key. Withdraw charge/current
         * confirmation as well, while retaining the last measured capacity. */
        setIsCharging(false);setExternalChargeCapable(false);
        setAtWarnLevel(false);setAtCriticalLevel(false);setTimeRemaining(0xffff);
        remove("Amperage");remove("InstantAmperage");
        remove("EldenAdapterType");remove("EldenAdapterVoltageMv");
        remove("EldenAdapterCurrentMa");remove("EldenAdapterTotalIbusMa");
        remove("EldenAdapterMeasuredWatts");remove("EldenAdapterMeasuredMw");
        remove("EldenAdapterIsPD");
        remove("AdapterDetails");
        flag("BatteryDataValid",false);number("EldenBatteryFailure",reason);
        number("EldenBatteryFailedEpoch",epoch);
        const OSSymbol *text=OSSymbol::withCString("EldenBatteryTelemetryUnavailable");
        if(text)setErrorCondition(const_cast<OSSymbol *>(text));
        OSSafeReleaseNULL(text);
        /* Last qualified capacity stays labelled unavailable; never report
         * removal, empty SOC or a fabricated cable state on a DSP link loss. */
        updateStatus();
    }
};
OSDefineMetaClassAndStructors(EldenBattery,IOPMPowerSource)
namespace {EldenBattery *battery;}
extern "C" void elden_battery_runtime_configure(void) {
    if(configured)return;configured=true;
    unsigned enable=0,profile=1;int multiplier=-1;
    PE_parse_boot_argn("elden-battery",&enable,sizeof(enable));
    PE_parse_boot_argn("elden-battery-profile",&profile,sizeof(profile));
    PE_parse_boot_argn("elden-battery-current",&multiplier,sizeof(multiplier));
    /* Qualified TB322FC board contract defaults to profile=1, current_multiplier=-1
     * while still allowing explicit boot-args overrides. Headless thermal protection
     * consumes the same gate; enabling UI remains an explicit flag. */
    contract={1,-1,10000};temperatureLock=IOSimpleLockAlloc();
    elden_ac_debounce_init(&acDebounce);
    if(elden_tsens_probe)elden_tsens_probe();
    if(elden_tsens_level_probe)elden_tsens_level_probe();
    if(enable!=1)return;
    if(profile!=1 || multiplier!=-1) {
        elden_battery_stats[0]=-2;report("\nELDEN_BATTERY refused unqualified OEM units/current profile\n");return;
    }
    auto existing=IOService::copyMatchingService(IOService::serviceMatching("IOPMPowerSource"));
    if(existing){existing->release();elden_battery_stats[0]=-3;report("\nELDEN_BATTERY refused existing power source\n");return;}
    void *handle=OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if(!handle){elden_battery_stats[0]=-4;return;}
    elden_battery_static_init();
    if(OSMetaClass::postModLoad(handle)){elden_battery_stats[0]=-5;return;}
    battery=OSTypeAlloc(EldenBattery);
    if(!battery || !battery->init() || !battery->attach(IOService::getPlatform())) {
        if(battery){battery->release();battery=nullptr;}
        elden_battery_stats[0]=-6;return;
    }
    /* A retained boot-lifetime instance; all updates use the same PMIC worker. */
    elden_battery_stats[0]=1;
    report("\nELDEN_BATTERY ready; registration waits for complete qualified readings; charger SET=0\n");
}
extern "C" void elden_battery_runtime_update(const EldenChargeRawSnapshot *raw,uint64_t age_ms) {
    if(!configured || !raw)return;
    EldenBatterySnapshot s;int rc=elden_battery_gate_update(&batteryReadiness,raw,&contract,age_ms,&s);
    if(rc){
        if(elden_tsens_level_tick)elden_tsens_level_tick();
        /* Preserve gate progress: link-loss handling below resets it, whereas
         * a first coherent sample needs the following cycle to confirm it. */
        cacheTemperature(nullptr,0);
        if(battery)battery->unavailable(raw->epoch,rc);
        elden_battery_stats[0]=3;elden_battery_stats[7]=rc;
        char text[176];snprintf(text,sizeof(text),"\nELDEN_BATTERY held epoch=%u cycle=%u reason=%d confirmations=%u\n",raw->epoch,raw->cycle,rc,batteryReadiness.confirmations);
        report(text);return;
    }
    cacheTemperature(&s,age_ms);
    if(elden_tsens_level_tick)elden_tsens_level_tick();
    bool firstDataOnly=!battery&&elden_battery_stats[0]!=4;
    if(battery)battery->publish(s,*raw,age_ms);
    elden_battery_stats[0]=battery?2:4;
    elden_battery_stats[1]=s.percent;elden_battery_stats[2]=s.voltage_mv;
    elden_battery_stats[3]=s.current_ma;elden_battery_stats[4]=s.temperature_centi_c;
    elden_battery_stats[5]=(int32_t)s.epoch;elden_battery_stats[6]=(int32_t)s.cycle;
    if(!battery){if(firstDataOnly)report("\nELDEN_BATTERY qualified data-only; UI disabled\n");return;}
    EldenAdapterPower ap=validateAdapterPower(*raw,s.external);
    int maxCapPct=-1;
    (void)computeMaxCapacityPercent(s,&maxCapPct);
    int cycles=(s.optional&EldenBatteryCyclesKnown)?s.cycles:-1;
    int design=(s.optional&EldenBatteryDesignKnown)?s.design_mah:-1;
    int full=(s.optional&EldenBatteryFullKnown)?s.full_mah:-1;
    char text[352];snprintf(text,sizeof(text),
        "\nELDEN_BATTERY published cycle=%u percent=%d mv=%d ma=%d temp-centi-C=%d external=%u raw-ext=%u net-charging=%u usb-type=%d usb-mv=%d usb-ma=%d ibus-ma=%d usb-w=%d usb-mw=%d pd=%u cycles=%d design=%d full=%d max_cap_pct=%d writes=0\n",
        s.cycle,s.percent,s.voltage_mv,s.current_ma,s.temperature_centi_c,(unsigned)s.external,(unsigned)s.external,(unsigned)s.charging,ap.type,ap.mv,ap.ma,ap.totalIbus,ap.watts,ap.mw,(unsigned)ap.pd,cycles,design,full,maxCapPct);
    report(text);
}
extern "C" void elden_battery_runtime_unavailable(uint32_t epoch,int reason) {
    elden_battery_gate_reset(&batteryReadiness);
    elden_ac_debounce_init(&acDebounce);
    __atomic_store_n(&elden_battery_ac_connected,-1,__ATOMIC_RELEASE);
    cacheTemperature(nullptr,0);
    if(battery)battery->unavailable(epoch,reason);
    if(battery)elden_battery_stats[0]=3;
    elden_battery_stats[7]=reason;
}
extern "C" bool elden_battery_temperature_get(int *centi,uint32_t *epoch,uint32_t *cycle){
    if(!centi||!epoch||!cycle||!temperatureLock)return false;
    IOSimpleLockLock(temperatureLock);
    bool valid=temperatureCache.deadline&&mach_absolute_time()<temperatureCache.deadline;
    if(valid){*centi=temperatureCache.centi;*epoch=temperatureCache.epoch;*cycle=temperatureCache.cycle;}
    IOSimpleLockUnlock(temperatureLock);return valid;
}
