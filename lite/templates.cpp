#include "vision.h"

#include <algorithm>
#include <cstring>

namespace lite {
namespace {

struct Edge {
    unsigned char brightX, brightY, darkX, darkY, contrast;
};

struct Reference {
    const unsigned char* samples;
    int sum;
    double energy;
};

enum class Interior { Any, Empty, Marked };

struct Pattern {
    const char* name;
    Rect box;
    Edge edges[6];
    int step, count;
    Interior interior;
    const Reference* references;
};

#include "templates.inc"

int luma(std::uint32_t pixel) {
    return (77 * ((pixel >> 16) & 255) + 150 * ((pixel >> 8) & 255) + 29 * (pixel & 255) + 128) >> 8;
}

// Squared normalized cross correlation tolerates a uniform shift in brightness.
double score(const Pattern& pattern, const std::uint32_t* top, int stride) {
    int misses = 0;
    for (const Edge& edge : pattern.edges) {
        const int bright = luma(top[edge.brightY * stride + edge.brightX]);
        const int dark = luma(top[edge.darkY * stride + edge.darkX]);
        if (bright - dark < edge.contrast && ++misses == 2) {
            return 0;
        }
    }
    int sum = 0, squares = 0, dots[2]{}, index = 0;
    for (int y = 0; y < pattern.box.h; y += pattern.step) {
        const auto* row = top + y * stride;
        for (int x = 0; x < pattern.box.w; x += pattern.step) {
            const int value = luma(row[x]);
            sum += value;
            squares += value * value;
            dots[0] += value * pattern.references[0].samples[index];
            dots[1] += value * pattern.references[1].samples[index];
            ++index;
        }
    }
    const double energy = double(pattern.count) * squares - double(sum) * sum;
    if (energy <= 0) return 0;
    double best = 0;
    for (int i = 0; i < 2; ++i) {
        const Reference& reference = pattern.references[i];
        const double correlation = double(pattern.count) * dots[i] - double(sum) * reference.sum;
        if (correlation > 0) best = std::max(best, correlation * correlation / (energy * reference.energy));
    }
    if (pattern.interior != Interior::Any && best > 0.78 * 0.78) {
        // The one-pixel ring aliases on smaller clients. Distinguish its two
        // states using the mark inside the ring, which survives resampling.
        int low = 255, high = 0;
        for (int y = pattern.box.h / 3; y < pattern.box.h * 2 / 3; ++y) {
            for (int x = pattern.box.w / 3; x < pattern.box.w * 2 / 3; ++x) {
                const int value = luma(top[y * stride + x]);
                low = std::min(low, value);
                high = std::max(high, value);
            }
        }
        if ((high - low > 55) != (pattern.interior == Interior::Marked)) return 0;
    }
    return best;
}

Rect intersect(Rect a, Rect b) {
    const int left = std::max(a.x, b.x), top = std::max(a.y, b.y);
    const auto right = std::min<std::int64_t>(std::int64_t(a.x) + a.w, std::int64_t(b.x) + b.w);
    const auto bottom = std::min<std::int64_t>(std::int64_t(a.y) + a.h, std::int64_t(b.y) + b.h);
    if (right <= left || bottom <= top) return {};
    return {left, top, int(right - left), int(bottom - top)};
}

} // namespace

std::optional<Point> findTemplate(Reader& reader, const char* name, Rect search) {
    if (!name) return {};
    const Pattern* pattern = nullptr;
    for (const auto& candidate : patterns) {
        if (std::strcmp(name, candidate.name) == 0) {
            pattern = &candidate;
            break;
        }
    }
    if (!pattern) return {};
    const Rect box = pattern->box;
    if (search.x == 0 && search.y == 0 && search.w == 0 && search.h == 0) {
        search = {box.x - 30, box.y - 18, box.w + 60, box.h + 36};
    }
    search = intersect(search, {0, 0, 1920, 1080});
    if (search.w < box.w || search.h < box.h) return {};
    const Image image = reader.read(search);
    if (!image || image.stride < image.rect.w) return {};
    search = intersect(search, image.rect);
    if (search.w < box.w || search.h < box.h) return {};

    if (box.x >= search.x && box.y >= search.y &&
        box.x + box.w <= search.x + search.w && box.y + box.h <= search.y + search.h) {
        const auto* expected = image.pixels + (box.y - image.rect.y) * image.stride + box.x - image.rect.x;
        if (score(*pattern, expected, image.stride) > 0.997) {
            return Point{box.x + box.w / 2, box.y + box.h / 2};
        }
    }
    std::optional<Point> best;
    double bestScore = pattern->interior == Interior::Any ? 0.87 * 0.87 : 0.78 * 0.78;
    for (int y = search.y; y <= search.y + search.h - box.h; ++y) {
        auto* left = image.pixels + (y - image.rect.y) * image.stride + search.x - image.rect.x;
        for (int x = search.x; x <= search.x + search.w - box.w; ++x, ++left) {
            const double current = score(*pattern, left, image.stride);
            if (current > bestScore) {
                best = Point{x + box.w / 2, y + box.h / 2};
                if (current > 0.997) return best;
                bestScore = current;
            }
        }
    }
    return best;
}

} // namespace lite
