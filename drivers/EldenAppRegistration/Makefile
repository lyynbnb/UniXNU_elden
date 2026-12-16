# SPDX-License-Identifier: BSD-2-Clause-Patent
# Standalone iPadOS 17.7 (21H461) cross-build recipe for elden-appregd.
# Requires iPhoneOS 17.x SDK (set IOS_SDK) and clang/ldid (or codesign on macOS).

CLANG ?= clang++
IOS_SDK ?= $(shell xcrun --sdk iphoneos --show-sdk-path 2>/dev/null)
LDID ?= ldid
OUT ?= elden-appregd

SRCS := \
	elden_app_registration.mm \
	elden_appregd.mm \
	elden_installer_handler.mm \
	elden_package_records.mm \
	elden_steady_state.mm

OBJCXXFLAGS := \
	-target arm64-apple-ios17.0 \
	-isysroot $(IOS_SDK) \
	-O2 \
	-Wall \
	-Wextra \
	-Werror \
	-std=c++20 \
	-fobjc-arc \
	-Wl,-segalign,0x1000

LDFLAGS := \
	-lc++ \
	-framework Foundation \
	-framework Security

.PHONY: all clean

all: $(OUT)

$(OUT): $(SRCS) elden_app_registration.h elden_installer_handler.h elden_package_records.h elden_steady_state.h elden_uicache_options.h elden-appregd.entitlements
	$(CLANG) $(OBJCXXFLAGS) $(SRCS) $(LDFLAGS) -o $@
	$(LDID) -Selden-appregd.entitlements $@

clean:
	rm -f $(OUT)
