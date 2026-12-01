#include "star_link.h"

#include <algorithm>
#include <cmath>

namespace lite {
namespace {

// Normalized 1920x1080 coordinates used by StarLinkAssistTask.
constexpr Rect roi{907, 478, 123, 128};
constexpr int stride = roi.w + 2;
constexpr int capacity = stride * (roi.h + 2);
static_assert(capacity < 65536);

// Encode the original OpenCV HSV intervals as distinct bits, so morphology
// can close gaps within one color without joining differently colored edges.
std::uint8_t glowColor(std::uint32_t rgb) {
    const int r = (rgb >> 16) & 255, g = (rgb >> 8) & 255, b = rgb & 255;
    const int high = std::max({r, g, b}), delta = high - std::min({r, g, b});
    if (high < 190 || delta * 255 + high / 2 < 110 * high) return 0;

    int hue = high == r ? g - b : high == g ? 2 * delta + b - r : 4 * delta + r - g;
    if (hue < 0) hue += 6 * delta;
    hue = (30 * hue + delta / 2) / delta;
    if (hue <= 14 || hue >= 160) return 1;
    if (hue <= 34) return 2;
    return hue <= 95 ? 4 : 0;
}

bool buildMask(const Image& image, StarLinkState& state) {
    auto& mask = state.mask;
    mask.resize(capacity);
    bool found = false;
    for (int y = 0; y < roi.h; ++y) {
        for (int x = 0; x < roi.w; ++x) {
            auto color = glowColor(image.at(roi.x + x, roi.y + y));
            mask[(y + 1) * stride + x + 1] = color;
            found |= color != 0;
        }
    }
    if (!found) return false;

    // A cross is the 3x3 elliptical kernel. Outside the ROI, dilation
    // sees zero and erosion sees all color bits, matching OpenCV's borders.
    auto& dilated = state.dilated;
    dilated.resize(capacity, 0xff);
    for (int y = 1; y <= roi.h; ++y) {
        for (int i = y * stride + 1; i <= y * stride + roi.w; ++i) {
            dilated[i] = mask[i] | mask[i - 1] | mask[i + 1] | mask[i - stride] | mask[i + stride];
        }
    }
    for (int y = 1; y <= roi.h; ++y) {
        for (int i = y * stride + 1; i <= y * stride + roi.w; ++i) {
            mask[i] = (dilated[i] & dilated[i - 1] & dilated[i + 1] & dilated[i - stride] & dilated[i + stride]) != 0;
        }
    }
    return true;
}

void collectComponent(StarLinkState& state, int first) {
    constexpr int neighbors[]{-stride-1, -stride, -stride+1, -1, 1, stride-1, stride, stride+1};
    auto& component = state.component;
    component.clear();
    component.push_back(static_cast<std::uint16_t>(first));
    state.mask[first] = 2;
    for (std::size_t head = 0; head < component.size(); ++head) {
        for (int offset : neighbors) {
            int next = component[head] + offset;
            if (state.mask[next] == 1) {
                state.mask[next] = 2;
                component.push_back(static_cast<std::uint16_t>(next));
            }
        }
    }
}

// Test whether a component contains a filled disk wider than an arc band.
// Thin bands fail the four axial samples immediately. Only candidates with
// thick interiors need the exact disk scan, avoiding a full distance map.
bool tooThick(const StarLinkState& state, double maxThickness) {
    const int reach = static_cast<int>(maxThickness);
    const double limitSquared = maxThickness * maxThickness;
    for (int i : state.component) {
        int x = i % stride, y = i / stride;
        // As with cv::distanceTransform, only zeros inside the ROI count.
        auto marked = [&](int dx, int dy) {
            int px = x + dx, py = y + dy;
            return px < 1 || px > roi.w || py < 1 || py > roi.h || state.mask[py * stride + px] == 2;
        };
        if (!marked(-reach, 0) || !marked(reach, 0) || !marked(0, -reach) || !marked(0, reach)) continue;
        bool solid = true;
        for (int dy = -reach; dy <= reach && solid; ++dy) {
            int width = static_cast<int>(std::sqrt(limitSquared - dy * dy));
            for (int dx = -width; dx <= width; ++dx) {
                if (!marked(dx, dy)) {
                    solid = false;
                    break;
                }
            }
        }
        if (solid) return true;
    }
    return false;
}

void fitComponent(const StarLinkState& state, double& bestScore, std::optional<Point>& best) {
    const double n = static_cast<double>(state.component.size());
    if (n < 60) return;

    // Center the normal equations for x*x + y*y = 2*cx*x + 2*cy*y + c.
    double sumX = 0, sumY = 0, sumXX = 0, sumYY = 0, sumXY = 0, sumXQ = 0, sumYQ = 0;
    int minX = roi.w, minY = roi.h, maxX = 0, maxY = 0;
    for (int i : state.component) {
        const int x = i % stride - 1, y = i / stride - 1;
        const int q = x * x + y * y;
        sumX += x; sumY += y;
        sumXX += x * x; sumYY += y * y; sumXY += x * y;
        sumXQ += x * q; sumYQ += y * q;
        minX = std::min(minX, x); maxX = std::max(maxX, x);
        minY = std::min(minY, y); maxY = std::max(maxY, y);
    }
    const int w = maxX - minX + 1, h = maxY - minY + 1;
    if (w * w + h * h < 40 * 40) return;

    const double mx = sumX / n, my = sumY / n, q = sumXX + sumYY;
    const double xx = sumXX - mx * sumX, yy = sumYY - my * sumY, xy = sumXY - mx * sumY;
    const double xq = sumXQ - mx * q, yq = sumYQ - my * q;
    const double det = xx * yy - xy * xy;
    if (det <= 0) return;
    const double cx = (xq * yy - yq * xy) / (2 * det), cy = (yq * xx - xq * xy) / (2 * det);
    if (cx < 0 || cx >= roi.w || cy < 0 || cy >= roi.h) return;
    const double r2 = (xx + yy) / n + (cx - mx) * (cx - mx) + (cy - my) * (cy - my);
    if (r2 < 30 * 30 || r2 > 90 * 90) return;
    const double radius = std::sqrt(r2);

    double residual = 0;
    for (int i : state.component) {
        const double dx = (i % stride - 1) - cx, dy = (i / stride - 1) - cy;
        residual += std::abs(std::sqrt(dx * dx + dy * dy) - radius);
    }
    residual /= n;
    if (residual > std::min(6.0, 0.12 * radius)) return;
    const double score = n / (1.0 + residual);
    if (score <= bestScore || tooThick(state, 0.35 * radius)) return;
    bestScore = score;
    best = Point{roi.x + static_cast<int>(std::lround(cx)), roi.y + static_cast<int>(std::lround(cy))};
}

} // namespace

std::optional<Point> starLinkStep(Reader& reader, StarLinkState& state, std::uint64_t now) {
    state.inScene = findTemplate(reader, "star_link_icon").has_value();
    if (!state.inScene || (state.lastClick && now - *state.lastClick < 350)) return {};

    Image image = reader.read(roi);
    if (!image.pixels || image.rect.x != roi.x || image.rect.y != roi.y ||
        image.rect.w != roi.w || image.rect.h != roi.h || !buildMask(image, state)) return {};

    std::optional<Point> best;
    double bestScore = 0;
    for (int y = 1; y <= roi.h; ++y) {
        for (int i = y * stride + 1; i <= y * stride + roi.w; ++i) {
            if (state.mask[i] != 1) continue;
            collectComponent(state, i);
            fitComponent(state, bestScore, best);
        }
    }
    if (best) state.lastClick = now;
    return best;
}

} // namespace lite
