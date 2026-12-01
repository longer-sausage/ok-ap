#pragma once

#include <cstdint>
#include <optional>

namespace lite {

// All detector coordinates are relative to a 1920 × 1080 game client.
struct Rect { int x, y, w, h; };
struct Point { int x, y; };

struct Image {
    const std::uint32_t* pixels;
    int stride; // pixels per row, including padding
    Rect rect;
    std::uint32_t at(int x, int y) const {
        return pixels[(y - rect.y) * stride + (x - rect.x)];
    }
    explicit operator bool() const { return pixels != nullptr; }
};

class Reader {
public:
    virtual ~Reader() = default;
    // pixels are 0x00RRGGBB and valid until the next read.
    virtual Image read(Rect region) = 0;
};

std::optional<Point> findTemplate(Reader& reader, const char* name, Rect search = {});

} // namespace lite
