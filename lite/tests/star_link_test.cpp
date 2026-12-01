#include "../star_link.h"

#include <cmath>
#include <cstdio>
#include <cstring>
#include <stdexcept>
#include <vector>

namespace {
using namespace lite;

constexpr Rect roi{907, 478, 123, 128};
constexpr Point center{962, 542};
constexpr int rowStride = roi.w + 5; // exercise cropped, non-contiguous rows

void require(bool result, const char* message) {
    if (!result) throw std::runtime_error(message);
}

struct Fixture : Reader {
    bool scene = true, missing = false;
    int reads = 0, gateChecks = 0;
    std::vector<std::uint32_t> pixels = std::vector<std::uint32_t>(rowStride * roi.h);

    Image read(Rect r) override {
        ++reads;
        require(r.x == roi.x && r.y == roi.y && r.w == roi.w && r.h == roi.h, "unexpected capture area");
        return missing ? Image{} : Image{pixels.data(), rowStride, r};
    }

    void draw(std::uint32_t color, bool disk = false, bool fullRing = false, double radius = 52.0) {
        for (int y = 0; y < roi.h; ++y) {
            for (int x = 0; x < roi.w; ++x) {
                int dx = x + roi.x - center.x, dy = y + roi.y - center.y;
                double distance = std::sqrt(dx * dx + dy * dy);
                bool target = disk ? distance <= radius :
                    std::abs(distance - radius) <= 2.5 && (fullRing || dx >= distance / 2);
                pixels[y * rowStride + x] = target ? color : 0x1e1e1e;
            }
        }
    }
};

void testGateAndCooldown() {
    Fixture f;
    StarLinkState state;
    f.scene = false;
    f.draw(0x00ff00);
    require(!starLinkStep(f, state, 0) && !state.inScene && f.reads == 0, "absent icon must skip ROI capture");
    f.scene = true;
    auto hit = starLinkStep(f, state, 0);
    require(hit.has_value() && state.inScene, "green arc should match at time zero");
    require(std::abs(hit->x - center.x) <= 4 && std::abs(hit->y - center.y) <= 4, "click should be at fitted circle center");
    require(!starLinkStep(f, state, 349) && f.reads == 1, "ignore persistent target until cooldown expires");
    require(starLinkStep(f, state, 350).has_value(), "cooldown should expire at exactly 350 ms");
    f.scene = false;
    require(!starLinkStep(f, state, 351) && !state.inScene, "leaving scene during cooldown must update state");
    require(f.gateChecks == 5, "each tick must check the scene icon");
}

void testTargets() {
    for (auto color : {0x00ff00, 0xffd400, 0xff2400, 0xff0060}) {
        Fixture f;
        StarLinkState state;
        f.draw(color);
        require(starLinkStep(f, state, 0).has_value(), "green, yellow and both red hue ranges should match");
    }
    Fixture f;
    StarLinkState state;
    f.draw(0x00ff00, false, true);
    require(starLinkStep(f, state, 0).has_value(), "closed circle should match");
    f.draw(0x00ff00, true);
    require(!starLinkStep(f, state, 350), "filled disk must not match");
    // The circle fit still passes with this bright patch attached to the ring.
    // Its thick interior should independently disqualify the component.
    f.draw(0x00ff00, false, true);
    for (int y = 0; y < roi.h; ++y) {
        for (int x = 0; x < roi.w; ++x) {
            int dx = x + roi.x - center.x - 46, dy = y + roi.y - center.y;
            if (dx * dx + dy * dy <= 20 * 20) f.pixels[y * rowStride + x] = 0x00ff00;
        }
    }
    require(!starLinkStep(f, state, 350), "thick patch on a ring must not match");
    f.draw(0x0000ff);
    require(!starLinkStep(f, state, 351), "blue hue must not match");
    f.draw(0x607560);
    require(!starLinkStep(f, state, 352), "dull colors must not match");
    f.draw(0x00ff00, false, true, 12);
    require(!starLinkStep(f, state, 353), "small ring is outside supported radius");
    f.missing = true;
    require(!starLinkStep(f, state, 354), "empty capture must not match");
}
} // namespace

// Scene matching is tested by the native vision tests. This stub exercises
// both sides of the gate while leaving the arc detector fully enabled.
namespace lite {
std::optional<Point> findTemplate(Reader& reader, const char* name, Rect) {
    require(std::strcmp(name, "star_link_icon") == 0, "wrong scene icon");
    auto& fixture = static_cast<Fixture&>(reader);
    ++fixture.gateChecks;
    return fixture.scene ? std::optional<Point>{{10, 10}} : std::nullopt;
}
} // namespace lite

int main() {
    try {
        testGateAndCooldown();
        testTargets();
        return 0;
    } catch (const std::exception& error) {
        std::fprintf(stderr, "star_link_test: %s\n", error.what());
        return 1;
    }
}
