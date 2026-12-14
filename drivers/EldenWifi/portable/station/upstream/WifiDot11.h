// SPDX-License-Identifier: BSD-2-Clause-Patent
// PianoWifi level 7, the 802.11 management frames of a join: the Open System authentication request, the association request
// (capability, listen interval, name, rates, the RSN element of WPA2-PSK, the spectrum-management pair on a 5 GHz network that
// asks for it), and the frames that answer or end it (the authentication answer, the association answer with its association
// identifier, a deauthentication or disassociation with its reason). Written from IEEE 802.11 (the frame formats, element
// identifiers and field orders are the standard's); nothing here comes from another driver. New code for this repository.
//
// Everything a frame from the air says is checked against the frame's own length before it is believed. Nothing here
// allocates, logs or sleeps; the owner logs lengths and status codes only (never a name or an address).
#pragma once
#include <stdint.h>
#include "WifiHw.h"
#include "WifiWmi.h"
#include "WifiHtVht.h"

namespace pianowifi {

namespace dot11detail {

inline void put16(uint8_t *at, uint32_t v)
{
  at[0] = uint8_t(v);
  at[1] = uint8_t(v >> 8);
}
inline uint32_t get16(const uint8_t *at) { return uint32_t(at[0] | at[1] << 8); }

// The 24-byte management header: frame control (type management, the subtype), duration 0, the three addresses (the
// receiver, us, the network), and the sequence control the firmware may overwrite.
inline void header(uint8_t *f, uint8_t subtype, const uint8_t *ra, const uint8_t *sa, const uint8_t *bssid, uint16_t seq)
{
  for (unsigned i = 0; i < kDot11HeaderBytes; ++i) f[i] = 0;
  f[0] = subtype;
  for (unsigned i = 0; i < 6; ++i) {
    f[4 + i] = ra[i];
    f[10 + i] = sa[i];
    f[16 + i] = bssid[i];
  }
  put16(f + 22, uint32_t(seq) << kStaFrameSeqShift);
}

}  // namespace dot11detail

// A rate as the network announces it (500 kb/s units, bit 7 "basic") is one of the band's legacy rates this radio speaks.
inline bool dot11RateIsCck(uint8_t rate)
{
  const uint8_t r = rate & 0x7f;
  return r == 2 || r == 4 || r == 11 || r == 22;
}
inline bool dot11RateIsOfdm(uint8_t rate)
{
  const uint8_t r = rate & 0x7f;
  return r == 12 || r == 18 || r == 24 || r == 36 || r == 48 || r == 72 || r == 96 || r == 108;
}
inline bool dot11RateUsable(uint8_t rate, bool band5)
{
  return dot11RateIsOfdm(rate) || (!band5 && dot11RateIsCck(rate));
}

// The rates this station offers on a band, in the network's own order: every rate it announces that the band allows (a
// 5 GHz network's CCK rates are not), its basic bit kept. None at all: the band's mandatory set (5 GHz: 6, 12 and 24 Mb/s;
// 2.4 GHz: 1, 2, 5.5 and 11), which is what a network that announced nothing still accepts.
inline uint32_t dot11OfferRates(const ScanEntry &net, bool band5, uint8_t *out, uint32_t capacity)
{
  uint32_t n = 0;
  for (uint32_t i = 0; i < net.rateCount && n < capacity; ++i)
    if (dot11RateUsable(net.rates[i], band5)) {
      bool dup = false;
      for (uint32_t k = 0; k < n; ++k) dup = dup || (out[k] & 0x7f) == (net.rates[i] & 0x7f);
      if (!dup) out[n++] = net.rates[i];
    }
  if (n) return n;
  static const uint8_t mandatory5[] = {0x8c, 0x98, 0xb0}, mandatory24[] = {0x82, 0x84, 0x8b, 0x96};
  const uint8_t *m = band5 ? mandatory5 : mandatory24;
  const uint32_t mc = band5 ? sizeof mandatory5 : sizeof mandatory24;
  for (uint32_t i = 0; i < mc && n < capacity; ++i) out[n++] = m[i];
  return n;
}

// The firmware's form of a legacy rate (the peer's association): 500 kb/s units with bit 7 marking the CCK rates, which is
// not the element's "basic" bit.
inline uint8_t dot11RateForFirmware(uint8_t rate)
{
  const uint8_t r = rate & 0x7f;
  return uint8_t(r | (dot11RateIsCck(r) ? 0x80u : 0u));
}

// ------------------------------------------------------------------------------------------------- the authentication
// Open System: the algorithm 0, the transaction sequence 1, the status 0. Returns the frame's length.
constexpr uint8_t kDot11Action = 0xd0;
constexpr uint8_t kDot11Fc1Protected = 0x40;
constexpr uint8_t kDot11ActionCatBa = 3;
constexpr uint8_t kDot11BaAddbaReq = 0, kDot11BaAddbaResp = 1, kDot11BaDelba = 2;
constexpr uint16_t kDot11AuthSae = 3;
constexpr uint32_t kDot11CcmpHdrBytes = 8;
constexpr uint8_t kDot11ActionCatSaQuery = 8, kDot11SaQueryReq = 0, kDot11SaQueryResp = 1;

inline uint32_t dot11BuildAuth(uint8_t *f, uint32_t capacity, const uint8_t *own, const uint8_t *bssid, uint16_t seq)
{
  using namespace dot11detail;
  const uint32_t bytes = kDot11HeaderBytes + kDot11AuthBodyBytes;
  if (!f || capacity < bytes || !own || !bssid) return 0;
  header(f, kDot11Auth, bssid, own, bssid, seq);
  uint8_t *body = f + kDot11HeaderBytes;
  put16(body, kDot11AuthOpen);
  put16(body + 2, 1);
  put16(body + 4, 0);
  return bytes;
}

// SAE (Dragonfly) authentication frame: algorithm 3, seq 1 (Commit) or 2 (Confirm),
// status 0 (H&P / Confirm) or 126 (H2E), followed by opaque SAE payload from user space.
inline uint32_t dot11BuildAuthSae(uint8_t *f, uint32_t capacity, const uint8_t *own, const uint8_t *bssid, uint16_t seq,
                                  uint16_t authSeq, uint16_t status, const uint8_t *saeBody, uint32_t saeBodyLen)
{
  using namespace dot11detail;
  if (!f || !own || !bssid || (saeBodyLen && !saeBody)) return 0;
  if (saeBodyLen > capacity || capacity - saeBodyLen < kDot11HeaderBytes + kDot11AuthBodyBytes) return 0;
  const uint32_t bytes = kDot11HeaderBytes + kDot11AuthBodyBytes + saeBodyLen;
  header(f, kDot11Auth, bssid, own, bssid, seq);
  uint8_t *body = f + kDot11HeaderBytes;
  put16(body, kDot11AuthSae);
  put16(body + 2, authSeq);
  put16(body + 4, status);
  for (uint32_t i = 0; i < saeBodyLen; ++i) body[kDot11AuthBodyBytes + i] = saeBody[i];
  return bytes;
}

// ----------------------------------------------------------------------------------------- the association request
struct AssocRequest {
  const uint8_t *own = nullptr, *bssid = nullptr;
  const uint8_t *ssid = nullptr;
  uint32_t ssidLength = 0;
  bool band5 = false;
  uint16_t seq = 0;
  uint16_t listenInterval = kStaListenInterval;
  const ScanEntry *net = nullptr;   // the network's capability, rates and RSN element decide what is offered
  bool rsn = false;                 // WPA2/WPA3: an RSN element of our choice goes in
  uint8_t groupCipher = kRsnCipherCcmp, pairwise = kRsnCipherCcmp, akm = kRsnAkmPsk;
  bool pmf = false, mfpRequired = false, rsnxeH2e = false;
  uint8_t groupMgmtCipher = 0;
  bool hasPmkid = false;
  uint8_t pmkid[16] = {};
  // the spectrum-management pair (5 GHz, when the network sets capability bit 8): our power range and the channels we have
  int8_t minPowerDbm = 0, maxPowerDbm = 20;
  uint8_t firstChannel = 36, channelCount = 0;
  // boot 10r: this station's HT and VHT capability elements and WMM's information element (what WifiHtVht.h chose)
  bool ht = false, vht = false, wmm = false;
};

// The capability field a station sends: an ESS station, privacy when the network has it, short preamble and short slot time
// on 2.4 GHz when the network offers them, spectrum management when the network asks for it.
inline uint16_t dot11AssocCapability(const AssocRequest &r)
{
  const uint16_t theirs = r.net ? r.net->capability : 0;
  uint16_t cap = kDot11CapEss;
  if (theirs & kDot11CapPrivacy) cap |= kDot11CapPrivacy;
  if (!r.band5) cap |= uint16_t(theirs & (kDot11CapShortPreamble | kDot11CapShortSlot));
  if (r.band5 && (theirs & kDot11CapSpectrumMgmt)) cap |= kDot11CapSpectrumMgmt;
  return cap;
}

// Returns the frame's length, 0 when it does not fit or a field is missing.
inline uint32_t dot11BuildAssocRequest(uint8_t *f, uint32_t capacity, const AssocRequest &r)
{
  using namespace dot11detail;
  if (!f || !r.own || !r.bssid || !r.ssid || !r.ssidLength || r.ssidLength > kSsidMax || !r.net) return 0;
  uint8_t rates[16] = {};
  const uint32_t rateCount = dot11OfferRates(*r.net, r.band5, rates, sizeof rates);
  const uint32_t supported = rateCount > 8 ? 8 : rateCount, extended = rateCount - supported;
  const bool spectrum = r.band5 && (r.net->capability & kDot11CapSpectrumMgmt) && r.channelCount;
  const uint32_t rsnBodyLen = r.rsn ? (r.pmf ? (20u + 2u + (r.hasPmkid ? 16u : 0u) + 4u) : 20u) : 0u;
  const uint32_t rsnxeLen = (r.rsn && r.pmf && r.rsnxeH2e) ? 3u : 0u;
  uint32_t bytes = kDot11HeaderBytes + 4 + 2 + r.ssidLength + 2 + supported + (extended ? 2 + extended : 0) +
                   (r.rsn ? 2 + rsnBodyLen : 0) + rsnxeLen + (spectrum ? 4 + 4 : 0) + (r.ht ? 2 + kDot11HtCapBytes : 0) +
                   (r.vht ? 2 + kDot11VhtCapBytes : 0) + (r.wmm ? 2 + 7 : 0);
  if (capacity < bytes) return 0;
  header(f, kDot11AssocRequest, r.bssid, r.own, r.bssid, r.seq);
  uint32_t at = kDot11HeaderBytes;
  put16(f + at, dot11AssocCapability(r));
  put16(f + at + 2, r.listenInterval);
  at += 4;
  f[at++] = kDot11ElementSsid;
  f[at++] = uint8_t(r.ssidLength);
  for (uint32_t i = 0; i < r.ssidLength; ++i) f[at++] = r.ssid[i];
  f[at++] = kDot11ElementRates;
  f[at++] = uint8_t(supported);
  for (uint32_t i = 0; i < supported; ++i) f[at++] = rates[i];
  // The standard's order for this frame: the extended rates, then the power capability and the supported channels, then RSN.
  if (extended) {
    f[at++] = kDot11ElementExtRates;
    f[at++] = uint8_t(extended);
    for (uint32_t i = 0; i < extended; ++i) f[at++] = rates[supported + i];
  }
  if (spectrum) {
    f[at++] = kDot11ElementPowerCap;
    f[at++] = 2;
    f[at++] = uint8_t(r.minPowerDbm);
    f[at++] = uint8_t(r.maxPowerDbm);
    f[at++] = kDot11ElementSupportedChannels;
    f[at++] = 2;
    f[at++] = r.firstChannel;
    f[at++] = r.channelCount;
  }
  if (r.rsn) {
    // WPA2-PSK (!r.pmf): exact 22-byte RSN element with rsnCaps=0 (zero regression).
    // WPA3-SAE / PMF (r.pmf): MFPC [| MFPR], optional PMKID, Group Mgmt Cipher (BIP-CMAC-128), and optional RSNXE.
    f[at++] = kDot11ElementRsn;
    f[at++] = uint8_t(rsnBodyLen);
    put16(f + at, 1);
    at += 2;
    const uint8_t oui[3] = {0x00, 0x0f, 0xac};
    auto suite = [&](uint8_t type) {
      for (unsigned i = 0; i < 3; ++i) f[at++] = oui[i];
      f[at++] = type;
    };
    suite(r.groupCipher);
    put16(f + at, 1);
    at += 2;
    suite(r.pairwise);
    put16(f + at, 1);
    at += 2;
    suite(r.akm);
    const uint16_t caps = r.pmf ? uint16_t(kRsnCapMfpCapable | (r.mfpRequired ? kRsnCapMfpRequired : 0u)) : 0u;
    put16(f + at, caps);
    at += 2;
    if (r.pmf) {
      put16(f + at, r.hasPmkid ? 1u : 0u);
      at += 2;
      if (r.hasPmkid) {
        for (unsigned i = 0; i < 16; ++i) f[at++] = r.pmkid[i];
      }
      suite(r.groupMgmtCipher ? r.groupMgmtCipher : kRsnCipherBipCmac128);
      if (r.rsnxeH2e) {
        f[at++] = uint8_t(kDot11ElementRsnxe);
        f[at++] = 1;
        f[at++] = kRsnxeCapH2e;
      }
    }
  }
  // HT's capability (after RSN, in the standard's order), then VHT's, then WMM's information element (a vendor element, last)
  if (r.ht) {
    f[at++] = kDot11ElementHtCap;
    f[at++] = kDot11HtCapBytes;
    uint8_t *body = f + at;
    for (uint32_t i = 0; i < kDot11HtCapBytes; ++i) body[i] = 0;
    put16(body, kOwnHtCap);
    body[2] = kOwnAmpduParams;
    body[3] = 0xff;                      // receive MCS 0-7
    body[4] = 0xff;                      // and 8-15
    body[3 + 12] = 0x01;                 // the transmit MCS set is defined (and the same)
    at += kDot11HtCapBytes;
  }
  if (r.vht) {
    f[at++] = kDot11ElementVhtCap;
    f[at++] = kDot11VhtCapBytes;
    uint8_t *body = f + at;
    put16(body, uint16_t(kOwnVhtCap & 0xffff));
    put16(body + 2, uint16_t(kOwnVhtCap >> 16));
    put16(body + 4, kOwnVhtMcsMap);      // receive MCS map, the highest rate left to the map
    put16(body + 6, 0);
    put16(body + 8, kOwnVhtMcsMap);      // transmit
    put16(body + 10, 0);
    at += kDot11VhtCapBytes;
  }
  if (r.wmm) {
    const uint8_t wmm[9] = {uint8_t(kDot11ElementVendor), 7, 0x00, 0x50, 0xf2, 0x02, 0x00, 0x01, 0x00};   // version 1, no U-APSD
    for (uint8_t b : wmm) f[at++] = b;
  }
  return at;
}

// ------------------------------------------------------------------------------------------ what comes back from the air
enum Dot11FrameKind : uint32_t {
  kDot11AnsNone = 0, kDot11AnsAuth, kDot11AnsAssoc, kDot11AnsDeauth, kDot11AnsDisassoc, kDot11AnsSaQueryReq,
  kDot11AnsAddbaReq, kDot11AnsDelba, kDot11AnsOther
};

struct Dot11Answer {
  uint32_t kind = kDot11AnsNone;
  uint16_t status = 0, reason = 0, aid = 0, capability = 0, authSeq = 0, authAlg = 0;
  bool toUs = false, fromBssid = false, broadcast = false, protectedFrame = false;
  uint8_t rates[16] = {};
  uint8_t rateCount = 0;
  bool qos = false;     // the answer carries a WMM element (we never ask for QoS, so this is noted only)
  const uint8_t *authBody = nullptr;
  uint32_t authBodyLen = 0;
  uint8_t saQueryTransId[2] = {};
  uint8_t baDialogToken = 0, baTid = 0, baPolicy = 0;
  bool baAmsdu = false, baInitiator = false;
  uint16_t baBufSize = 0, baTimeout = 0, baSsn = 0;
};

// A management frame the firmware passed up while a join runs: which of the join's answers it is, if any, and whether it
// was addressed to us by the network we are joining. The addresses themselves never leave this function.
inline Dot11Answer dot11Classify(const uint8_t *f, uint32_t length, const uint8_t *own, const uint8_t *bssid)
{
  using namespace dot11detail;
  Dot11Answer a;
  if (!f || length < kDot11HeaderBytes + 2 || (f[0] & kDot11FcTypeMask) != kDot11FcTypeManagement) return a;
  bool toUs = true, broadcast = true, from = true;
  for (unsigned i = 0; i < 6; ++i) {
    toUs = toUs && own && f[4 + i] == own[i];
    broadcast = broadcast && f[4 + i] == 0xff;
    from = from && bssid && f[10 + i] == bssid[i] && f[16 + i] == bssid[i];
  }
  a.toUs = toUs;
  a.broadcast = broadcast;
  a.fromBssid = from;
  const uint8_t subtype = f[0] & kDot11FcSubtypeMask;
  const bool prot = (f[1] & kDot11Fc1Protected) != 0;
  a.protectedFrame = prot;
  const uint8_t *body = f + kDot11HeaderBytes;
  uint32_t bodyBytes = length - kDot11HeaderBytes;
  switch (subtype) {
  case kDot11Auth:
    a.kind = kDot11AnsAuth;
    if (bodyBytes < kDot11AuthBodyBytes) return Dot11Answer{};
    a.authAlg = uint16_t(get16(body));
    a.authSeq = uint16_t(get16(body + 2));
    a.status = uint16_t(get16(body + 4));
    a.authBody = body + kDot11AuthBodyBytes;
    a.authBodyLen = bodyBytes - kDot11AuthBodyBytes;
    return a;
  case kDot11AssocResponse:
  case 0x30:   // a reassociation answer has the same body
    a.kind = kDot11AnsAssoc;
    if (bodyBytes < kDot11AssocRespFixed) return Dot11Answer{};
    a.capability = uint16_t(get16(body));
    a.status = uint16_t(get16(body + 2));
    a.aid = uint16_t(get16(body + 4) & 0x3fffu);
    for (uint32_t at = kDot11AssocRespFixed; at + 2 <= bodyBytes;) {
      const uint32_t id = body[at], bytes = body[at + 1];
      if (at + 2 + bytes > bodyBytes) break;
      if (id == kDot11ElementRates || id == kDot11ElementExtRates)
        for (uint32_t i = 0; i < bytes && a.rateCount < sizeof a.rates; ++i) a.rates[a.rateCount++] = body[at + 2 + i];
      else if (id == kDot11ElementVendor && bytes >= 4 && body[at + 2] == 0x00 && body[at + 3] == 0x50 &&
               body[at + 4] == 0xf2 && body[at + 5] == 0x02)
        a.qos = true;
      at += 2 + bytes;
    }
    return a;
  case kDot11Deauth:
  case kDot11Disassoc:
    // Firmware decrypts unicast PMF management frames in hardware but preserves FC[1].Protected
    // and the 8-byte CCMP IV header (ath12k/wmi.c:7255). Strip it before reading the reason code.
    if (prot) {
      if (bodyBytes < kDot11CcmpHdrBytes + 2) return Dot11Answer{};
      body += kDot11CcmpHdrBytes;
      bodyBytes -= kDot11CcmpHdrBytes;
    }
    a.kind = subtype == kDot11Deauth ? kDot11AnsDeauth : kDot11AnsDisassoc;
    a.reason = uint16_t(get16(body));
    return a;
  case kDot11Action:
    if (prot) {
      if (bodyBytes < kDot11CcmpHdrBytes + 4) return Dot11Answer{};
      body += kDot11CcmpHdrBytes;
      bodyBytes -= kDot11CcmpHdrBytes;
    }
    if (bodyBytes >= 4 && body[0] == kDot11ActionCatSaQuery && body[1] == kDot11SaQueryReq) {
      a.kind = kDot11AnsSaQueryReq;
      a.saQueryTransId[0] = body[2];
      a.saQueryTransId[1] = body[3];
      return a;
    }
    if (bodyBytes >= 9 && body[0] == kDot11ActionCatBa && body[1] == kDot11BaAddbaReq) {
      const uint32_t param = get16(body + 3);
      a.kind = kDot11AnsAddbaReq;
      a.baDialogToken = body[2];
      a.baAmsdu = (param & 1u) != 0;
      a.baPolicy = uint8_t((param >> 1) & 1u);
      a.baTid = uint8_t((param >> 2) & 0xfu);
      a.baBufSize = uint16_t((param >> 6) & 0x3ffu);
      a.baTimeout = uint16_t(get16(body + 5));
      a.baSsn = uint16_t((get16(body + 7) >> 4) & 0xfffu);
      return a;
    }
    if (bodyBytes >= 6 && body[0] == kDot11ActionCatBa && body[1] == kDot11BaDelba) {
      const uint32_t param = get16(body + 2);
      a.kind = kDot11AnsDelba;
      a.baInitiator = ((param >> 11) & 1u) != 0;
      a.baTid = uint8_t((param >> 12) & 0xfu);
      a.reason = uint16_t(get16(body + 4));
      return a;
    }
    a.kind = kDot11AnsOther;
    return a;
  default:
    a.kind = kDot11AnsOther;
    return a;
  }
}

// SA Query Response (IEEE 802.11w, Category=8, Action=1, Transaction ID[2]).
inline uint32_t dot11BuildSaQueryResp(uint8_t *f, uint32_t capacity, const uint8_t *own, const uint8_t *bssid,
                                      uint16_t seq, const uint8_t transId[2], bool protectedFrame)
{
  using namespace dot11detail;
  const uint32_t bytes = kDot11HeaderBytes + 4;
  if (!f || capacity < bytes || !own || !bssid || !transId) return 0;
  header(f, kDot11Action, bssid, own, bssid, seq);
  if (protectedFrame) f[1] |= kDot11Fc1Protected;
  uint8_t *body = f + kDot11HeaderBytes;
  body[0] = kDot11ActionCatSaQuery;
  body[1] = kDot11SaQueryResp;
  body[2] = transId[0];
  body[3] = transId[1];
  return bytes;
}

// ADDBA Response (IEEE 802.11 Category=3, Action=1, unprotected). Advertises amsdu=0 so single-MSDU
// deliverBuffer() never drops A-MSDU subframes while enabling full 64-MPDU A-MPDU aggregation.
inline uint32_t dot11BuildAddbaResp(uint8_t *f, uint32_t capacity, const uint8_t *own, const uint8_t *bssid,
                                    uint16_t seq, uint8_t dialogToken, uint16_t status, uint8_t tid,
                                    uint16_t bufSize, uint16_t timeout)
{
  using namespace dot11detail;
  const uint32_t bytes = kDot11HeaderBytes + 9;
  if (!f || capacity < bytes || !own || !bssid) return 0;
  header(f, kDot11Action, bssid, own, bssid, seq);
  uint8_t *body = f + kDot11HeaderBytes;
  body[0] = kDot11ActionCatBa;
  body[1] = kDot11BaAddbaResp;
  body[2] = dialogToken;
  put16(body + 3, status);
  const uint32_t param = (1u << 1) | ((uint32_t(tid) & 0xfu) << 2) | ((uint32_t(bufSize) & 0x3ffu) << 6);
  put16(body + 5, param);
  put16(body + 7, timeout);
  return bytes;
}

// A deauthentication of ours (the teardown of an association: reason 3, "leaving").
// When PMF is active and PTK is installed, set protectedFrame=true so firmware encrypts it.
inline uint32_t dot11BuildDeauth(uint8_t *f, uint32_t capacity, const uint8_t *own, const uint8_t *bssid, uint16_t seq,
                                 uint16_t reason, bool protectedFrame = false)
{
  using namespace dot11detail;
  const uint32_t bytes = kDot11HeaderBytes + 2;
  if (!f || capacity < bytes || !own || !bssid) return 0;
  header(f, kDot11Deauth, bssid, own, bssid, seq);
  if (protectedFrame) f[1] |= kDot11Fc1Protected;
  put16(f + kDot11HeaderBytes, reason);
  return bytes;
}

// The names the log gives the status and reason codes that matter for a first join (802.11's table; anything else is its
// number alone).
inline const char *dot11StatusName(uint16_t status)
{
  switch (status) {
  case 0: return "success";
  case 1: return "unspecified failure";
  case 10: return "a capability we asked for is not supported";
  case 12: return "refused for a reason outside the standard";
  case 13: return "the authentication algorithm is not supported";
  case 15: return "the authentication was refused (challenge)";
  case 17: return "the access point has no room for another station";
  case 18: return "our rates do not include all its basic rates";
  case 30: return "refused temporarily (try again later)";
  case 31: return "a robust management frame policy violation";
  case 40: return "an invalid element";
  case 43: return "an invalid key-management suite";
  case 45: return "an invalid RSN capability field";
  case 76: return "anti-clogging token required";
  case 77: return "unsupported finite cyclic group";
  case 126: return "SAE hash-to-element";
  default: return "a status of the standard's table";
  }
}

inline const char *dot11ReasonName(uint16_t reason)
{
  switch (reason) {
  case 1: return "unspecified";
  case 2: return "the previous authentication is no longer valid";
  case 3: return "the station is leaving";
  case 4: return "inactivity";
  case 6: return "a class 2 frame from a station that is not authenticated";
  case 7: return "a class 3 frame from a station that is not associated";
  case 8: return "the station left the network";
  case 14: return "a message integrity failure";
  case 15: return "the four-way handshake timed out";
  case 16: return "the group key handshake timed out";
  case 17: return "an element of the four-way handshake differs from the association";
  case 23: return "802.1X authentication failed";
  default: return "a reason of the standard's table";
  }
}

}  // namespace pianowifi
