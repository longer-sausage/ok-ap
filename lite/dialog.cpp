#include "dialog.h"

#include <algorithm>
#include <array>
#include <cmath>

namespace lite {
namespace {

// 1920x1080 versions of SkipDialogTask's boxes, including the wide Japanese text.
constexpr Rect storyBox{1083, 770, 430, 56};
constexpr Rect closeBox{791, 836, 333, 53};
// Include the full COCO unchecked crop (x=879, width=21) at the right edge.
constexpr Rect rememberBox{829, 543, 72, 25};
constexpr Rect confirmBox{1105, 641, 43, 45};

enum Pixel : unsigned char { other, backdrop, text };
enum class Button { story, close };

Pixel classify(std::uint32_t rgb, Button button) {
    const int r = (rgb >> 16) & 255, g = (rgb >> 8) & 255, b = rgb & 255;
    const int v = std::max({r, g, b});
    const bool story = button == Button::story;
    const int textValue = story ? 170 : 200;
    if (v < (story ? 30 : 34) || (v > (story ? 110 : 52) && v < textValue)) return other;

    const int delta = v - std::min({r, g, b});
    const int saturation = (255 * delta + v / 2) / v;
    if (v >= textValue) return saturation <= (story ? 100 : 25) ? text : other;
    if (story) return saturation <= 80 ? backdrop : other;
    if (saturation < 40 || saturation > 68 || v == r) return other;

    // OpenCV's HSV hue scale is [0,180). Tutorial buttons use the cyan range [84,96].
    const int hueBase = v == g ? 60 : 120;
    const int hueDiff = v == g ? b - r : r - g;
    const int hue = (hueBase * delta + 30 * hueDiff + delta / 2) / delta;
    return hue >= 84 && hue <= 96 ? backdrop : other;
}

// The Python button detector's closing kernel is 3x1 for both normalized boxes.
void closeTextGaps(unsigned char* row, int width) {
    int previous = -1;
    for (int x = 0; x < width; ++x) {
        if (row[x] != text) continue;
        if (previous < 0 && x == 1) row[0] = text;
        if (previous >= 0 && x - previous <= 3)
            std::fill(row + previous + 1, row + x, text);
        previous = x;
    }
    if (previous == width - 2) row[width - 1] = text;
}

std::optional<Point> findTextButton(Reader& reader, Button button) {
    const bool story = button == Button::story;
    const Rect box = story ? storyBox : closeBox;
    const Image image = reader.read(box);
    if (!image.pixels || image.rect.x != box.x || image.rect.y != box.y ||
        image.rect.w != box.w || image.rect.h != box.h || image.stride < box.w) return {};

    const int left = static_cast<int>(std::nearbyint(box.w * (story ? 0.15 : 0.30)));
    const int right = static_cast<int>(std::nearbyint(box.w * (story ? 0.85 : 0.70)));
    const int top = static_cast<int>(std::nearbyint(box.h * 0.22));
    const int bottom = static_cast<int>(std::nearbyint(box.h * 0.80));
    const int centerW = right - left, centerH = bottom - top;
    const int minRow = std::max(3, static_cast<int>(std::nearbyint(centerW * 0.05)));
    const int backdropPercent = story ? 70 : 75;
    const int area = box.w * box.h;
    // Fixed-size stack scratch. Only touched rows are initialized.
    std::array<unsigned char, storyBox.w * storyBox.h> mask;
    int textCount = 0, centerCount = 0, backdropCount = 0;
    int run = 0, bandTop = 0, bandH = 0;

    for (int y = 0; y < box.h; ++y) {
        auto* row = mask.data() + y * box.w;
        const auto* source = image.pixels + y * image.stride;
        for (int x = 0; x < box.w; ++x) row[x] = classify(source[x], button);
        closeTextGaps(row, box.w);

        int rowCenter = 0;
        const bool centralRow = top <= y && y < bottom;
        for (int x = 0; x < box.w; ++x) {
            if (row[x] == text) {
                ++textCount;
                if (centralRow && left <= x && x < right) ++rowCenter;
            } else if (row[x] == backdrop) {
                ++backdropCount;
            }
        }
        // Ordinary gameplay usually fails by the first quarter of this small ROI.
        const int remaining = (box.h - y - 1) * box.w;
        if ((backdropCount + remaining) * 100 < (area - textCount) * backdropPercent) return {};

        centerCount += rowCenter;
        run = rowCenter >= minRow ? run + 1 : 0;
        if (run > bandH) {
            bandH = run;
            bandTop = y - run + 1;
        }
    }
    if (centerCount < std::max(30, static_cast<int>(std::nearbyint(centerW * centerH * 0.012))) ||
        centerCount * 100 < textCount * 55 ||
        bandH < std::max(5, static_cast<int>(std::nearbyint(centerH * 0.15)))) return {};

    int bandLeft = right, bandRight = left;
    for (int x = left; x < right; ++x) {
        int count = 0;
        for (int y = bandTop; y < bandTop + bandH && count < 2; ++y)
            count += mask[y * box.w + x] == text;
        if (count == 2) {
            bandLeft = std::min(bandLeft, x);
            bandRight = x + 1;
        }
    }
    const int bandW = bandRight - bandLeft;
    if (bandW < std::nearbyint(centerW * 0.20) || bandW < 1.2 * bandH || bandW > 40 * bandH) return {};

    int pixels = 0, sumX = 0, sumY = 0;
    for (int y = bandTop; y < bandTop + bandH; ++y) {
        for (int x = bandLeft; x < bandRight; ++x) {
            if (mask[y * box.w + x] != text) continue;
            ++pixels;
            sumX += x;
            sumY += y;
        }
    }
    const int bandArea = bandW * bandH;
    if (pixels * 100 < 8 * bandArea || pixels * 100 > 90 * bandArea) return {};
    if (std::abs(double(sumX) / (pixels * box.w) - 0.5) > 0.20 ||
        std::abs(double(sumY) / (pixels * box.h) - 0.5) > 0.28) return {};
    return Point{box.x + box.w / 2, box.y + box.h / 2};
}

} // namespace

std::optional<Point> dialogStep(Reader& reader, DialogState& state, std::uint64_t now) {
    if (now < state.nextCheck) return {};
    if (auto skip = findTemplate(reader, "skip_dialog")) {
        state.dialogUntil = now + 1000;
        state.nextCheck = now + 150;
        return skip;
    }

    if (now < state.dialogUntil) {
        if (auto unchecked = findTemplate(reader, "dialog_remember_uncheck", rememberBox)) {
            state.dialogUntil = now + 1000;
            state.nextCheck = now + 500;
            return unchecked;
        }
        auto confirm = findTextButton(reader, Button::story);
        if (!confirm && findTemplate(reader, "dialog_remember_check", rememberBox))
            confirm = findTemplate(reader, "confirm_button_2", confirmBox);
        if (confirm) {
            state.dialogUntil = now + 1000;
            state.nextCheck = now + 150;
        }
        return confirm;
    }

    auto tutorial = findTextButton(reader, Button::close);
    if (!tutorial) tutorial = findTemplate(reader, "tutorial_arrow_right");
    if (tutorial) state.nextCheck = now + 150;
    return tutorial;
}

} // namespace lite
