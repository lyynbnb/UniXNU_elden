/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Y700 Elden (SM8750P / iPadOS 17.7 21H461) SwitchAppCode DER Capability Decoder & Allowlist Filter.
 * Harvested from brunostjohn/ios-on-switch-lmao (kernel/switch/security/app_capabilities.cpp).
 * Pure scalar ARM64 (-mgeneral-regs-only, 0 FP/SIMD, 0 __DATA,__mod_init_func).
 */
#include <sys/errno.h>
#include <sys/systm.h>
#include <kern/kalloc.h>
#include <libkern/amfi/amfi.h>
#include <libkern/c++/OSArray.h>
#include <libkern/c++/OSBoolean.h>
#include <libkern/c++/OSCollectionIterator.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSSerialize.h>
#include <libkern/c++/OSString.h>

#include "EldenAppCodeEntitlements21H461.h"

static bool
elden_capability_string_valid(const OSString *value)
{
    return value != nullptr &&
           value->getLength() <= ELDEN_CAPABILITIES_MAX_SIZE &&
           strlen(value->getCStringNoCopy()) == value->getLength();
}

static bool
elden_capability_value_valid(OSObject *value, unsigned depth)
{
    if (depth > ELDEN_CAPABILITIES_MAX_DEPTH) {
        return false;
    }
    if (auto *string = OSDynamicCast(OSString, value)) {
        return elden_capability_string_valid(string);
    }
    if (OSDynamicCast(OSBoolean, value) || OSDynamicCast(OSNumber, value)) {
        return true;
    }
    if (auto *array = OSDynamicCast(OSArray, value)) {
        for (unsigned i = 0U; i < array->getCount(); ++i) {
            if (!elden_capability_value_valid(array->getObject(i), depth + 1U)) {
                return false;
            }
        }
        return true;
    }
    if (auto *dictionary = OSDynamicCast(OSDictionary, value)) {
        auto *iterator = OSCollectionIterator::withCollection(dictionary);
        if (iterator == nullptr) {
            return false;
        }
        bool valid = true;
        while (auto *key = OSDynamicCast(OSString, iterator->getNextObject())) {
            if (!elden_capability_string_valid(key) ||
                !elden_capability_value_valid(dictionary->getObject(key), depth + 1U)) {
                valid = false;
                break;
            }
        }
        iterator->release();
        return valid;
    }
    return false;
}

static bool
elden_capability_dictionary_valid(OSDictionary *dictionary)
{
    if (dictionary == nullptr || !elden_capability_value_valid(dictionary, 0U)) {
        return false;
    }
    auto *iterator = OSCollectionIterator::withCollection(dictionary);
    if (iterator == nullptr) {
        return false;
    }
    bool valid = true;
    while (auto *key = OSDynamicCast(OSString, iterator->getNextObject())) {
        const char *name = key->getCStringNoCopy();
        OSObject *value = dictionary->getObject(key);
        if (!elden_app_code_capability_key_allowed(name)) {
            valid = false;
            break;
        }
        if (elden_app_code_capability_identity_key(name)) {
            auto *string = OSDynamicCast(OSString, value);
            if (string == nullptr || !elden_app_code_capability_group_allowed(string->getCStringNoCopy())) {
                valid = false;
                break;
            }
        } else if (elden_app_code_capability_group_key(name)) {
            auto *array = OSDynamicCast(OSArray, value);
            if (array == nullptr) {
                valid = false;
                break;
            }
            for (unsigned i = 0U; i < array->getCount(); ++i) {
                auto *string = OSDynamicCast(OSString, array->getObject(i));
                if (string == nullptr || !elden_app_code_capability_group_allowed(string->getCStringNoCopy())) {
                    valid = false;
                    break;
                }
            }
            if (!valid) {
                break;
            }
        }
    }
    iterator->release();
    return valid;
}

extern "C" int
elden_app_code_capability_decode(const void *data, size_t size, struct EldenAppCodeCapabilities *result)
{
    if (!elden_app_entitlements_enabled() || amfi == nullptr || data == nullptr ||
        size == 0U || size > ELDEN_CAPABILITIES_MAX_SIZE || result == nullptr) {
        return EINVAL;
    }
    auto *object = static_cast<OSObject *>(elden_app_code_native_dictionary(data, size));
    auto *dictionary = OSDynamicCast(OSDictionary, object);
    int error = EINVAL;
    if (elden_capability_dictionary_valid(dictionary)) {
        auto *identity = OSDynamicCast(OSString, dictionary->getObject("application-identifier"));
        if (identity != nullptr && identity->getLength() < sizeof(result->identity)) {
            auto *team = OSDynamicCast(OSString, dictionary->getObject("com.apple.developer.team-identifier"));
            if (team != nullptr && team->getLength() >= sizeof(result->team)) {
                object->release();
                return EINVAL;
            }
            if (team != nullptr) {
                strlcpy(result->team, team->getCStringNoCopy(), sizeof(result->team));
            }
            strlcpy(result->identity, identity->getCStringNoCopy(), sizeof(result->identity));
            auto *serialized = OSSerialize::withCapacity(1024U);
            if (serialized == nullptr) {
                error = ENOMEM;
            } else {
                if (dictionary->serialize(serialized) && serialized->getLength() <= 1024U * 1024U) {
                    result->xml_size = serialized->getLength();
                    result->xml = kalloc_data(result->xml_size, Z_WAITOK);
                    if (result->xml != nullptr) {
                        memcpy(result->xml, serialized->text(), result->xml_size);
                        error = 0;
                    } else {
                        error = ENOMEM;
                    }
                }
                serialized->release();
            }
        }
    }
    if (object != nullptr) {
        object->release();
    }
    return error;
}
