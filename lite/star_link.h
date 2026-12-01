#pragma once

#include "vision.h"
#include <cstdint>
#include <optional>
#include <vector>

namespace lite {

struct StarLinkState {
    bool inScene = false;
    std::optional<std::uint64_t> lastClick;
    // Storage is allocated only after the scene icon appears, then reused between frames.
    std::vector<std::uint8_t> mask, dilated;
    std::vector<std::uint16_t> component;
};

std::optional<Point> starLinkStep(Reader& reader, StarLinkState& state, std::uint64_t now);

} // namespace lite
