/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#pragma once
/* Included after the existing IOKit/libkern declarations. These string keys
 * are identical in the frozen storage header and IOStorageFamily312/315/337.
 * UFS2f6c7b0 / RamBlock8732b3e supply the publication pattern. */
static bool elden_storage_solid_state(IORegistryEntry *device){
    if(!device)return false;
    OSObject *old=device->copyProperty("Device Characteristics",gIOServicePlane);
    OSDictionary *prior=OSDynamicCast(OSDictionary,old);
    if(old&&!prior){old->release();return false;}
    OSDictionary *dictionary=prior?OSDictionary::withDictionary(prior):OSDictionary::withCapacity(1);
    if(old)old->release();
    if(!dictionary)return false;
    OSString *medium=OSString::withCString("Solid State");
    bool written=medium&&dictionary->setObject("Medium Type",medium)&&device->setProperty("Device Characteristics",dictionary);
    if(medium)medium->release();dictionary->release();
    if(!written)return false;
    OSObject *check=device->copyProperty("Device Characteristics");
    OSDictionary *result=OSDynamicCast(OSDictionary,check);
    OSString *value=result?OSDynamicCast(OSString,result->getObject("Medium Type")):nullptr;
    bool same=value&&value->isEqualTo("Solid State");
    if(check)check->release();
    if(!same)return false;
    OSObject *oldProto=device->copyProperty("Protocol Characteristics",gIOServicePlane);
    OSDictionary *priorProto=OSDynamicCast(OSDictionary,oldProto);
    if(oldProto&&!priorProto){oldProto->release();return false;}
    OSDictionary *proto=priorProto?OSDictionary::withDictionary(priorProto):OSDictionary::withCapacity(2);
    if(oldProto)oldProto->release();
    if(!proto)return false;
    OSString *location=OSString::withCString("Internal");
    OSString *interconnect=OSString::withCString("Apple Fabric");
    bool protoWritten=location&&interconnect&&proto->setObject("Physical Interconnect Location",location)&&
        proto->setObject("Physical Interconnect",interconnect)&&device->setProperty("Protocol Characteristics",proto);
    if(interconnect)interconnect->release();if(location)location->release();proto->release();
    if(!protoWritten)return false;
    OSObject *checkProto=device->copyProperty("Protocol Characteristics");
    OSDictionary *resProto=OSDynamicCast(OSDictionary,checkProto);
    OSString *locVal=resProto?OSDynamicCast(OSString,resProto->getObject("Physical Interconnect Location")):nullptr;
    OSString *icVal=resProto?OSDynamicCast(OSString,resProto->getObject("Physical Interconnect")):nullptr;
    bool protoSame=locVal&&locVal->isEqualTo("Internal")&&icVal&&icVal->isEqualTo("Apple Fabric");
    if(checkProto)checkProto->release();return protoSame;
}
