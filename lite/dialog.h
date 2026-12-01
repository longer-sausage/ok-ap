#pragma once

#include "vision.h"

#include <cstdint>
#include <optional>

namespace lite {

struct DialogState {
    std::uint64_t nextCheck = 0;
    std::uint64_t dialogUntil = 0;
};

// The caller delivers at most one click per step, then supplies a fresh frame.
std::optional<Point> dialogStep(Reader& reader, DialogState& state, std::uint64_t now);

} // namespace lite
