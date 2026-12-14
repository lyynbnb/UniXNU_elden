// SPDX-License-Identifier: BSD-2-Clause-Patent
// Y700-Elden (TB322FC) default-off driver levels for libEldenVideo.a.
#pragma once

namespace pianoboot {
constexpr unsigned kDefaultVideoLevel = 0;   // Inert unless elden-video=1..6 is passed.
constexpr unsigned kDefaultSensorsLevel = 0; // Elden uses EldenMotion, not PianoSensors.
}
