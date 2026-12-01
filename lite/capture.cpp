#include "capture.h"

#include <algorithm>
#include <cwchar>
#include <cstdlib>

namespace lite {

bool isGameWindow(HWND window) {
    if (!window || !IsWindowVisible(window) || IsIconic(window)) return false;
    wchar_t cls[64]{};
    if (!GetClassNameW(window, cls, 64) || wcscmp(cls, L"UnityWndClass") != 0) return false;
    DWORD pid = 0;
    GetWindowThreadProcessId(window, &pid);
    HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!process) return false;
    wchar_t path[1024];
    DWORD size = 1024;
    const BOOL found = QueryFullProcessImageNameW(process, 0, path, &size);
    CloseHandle(process);
    if (!found) return false;
    const wchar_t* name = wcsrchr(path, L'\\');
    name = name ? name + 1 : path;
    return _wcsicmp(name, L"AzurPromilia.exe") == 0 || _wcsicmp(name, L"AzurPromiliaJP.exe") == 0;
}

BindResult ScreenReader::bind(HWND game) {
    RECT bounds{};
    POINT origin{};
    if (!game || game != GetForegroundWindow() || IsIconic(game) ||
        !GetClientRect(game, &bounds) || !ClientToScreen(game, &origin) ||
        bounds.right < 1 || bounds.bottom < 1) return BindResult::unavailable;
    if (std::abs(bounds.right * 9 - bounds.bottom * 16) > 32) return BindResult::wrongAspectRatio;
    if (!screen_) screen_ = GetDC(nullptr);
    if (screen_ && !memory_) memory_ = CreateCompatibleDC(screen_);
    if (!memory_) return BindResult::unavailable;
    game_ = game;
    origin_ = origin;
    client_ = {bounds.right, bounds.bottom};
    return BindResult::ready;
}

bool ScreenReader::stillCurrent() const {
    RECT bounds{};
    POINT origin{};
    return game_ && GetForegroundWindow() == game_ && !IsIconic(game_) &&
        GetClientRect(game_, &bounds) && ClientToScreen(game_, &origin) &&
        bounds.right == client_.cx && bounds.bottom == client_.cy &&
        origin.x == origin_.x && origin.y == origin_.y;
}

bool ScreenReader::reserve(int w, int h) {
    if (bitmap_ && capacityW_ >= w && capacityH_ >= h) return true;
    const int width = std::max(capacityW_, w);
    const int height = std::max(capacityH_, h);
    BITMAPINFO info{};
    info.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    info.bmiHeader.biWidth = width;
    info.bmiHeader.biHeight = -height;
    info.bmiHeader.biPlanes = 1;
    info.bmiHeader.biBitCount = 32;
    info.bmiHeader.biCompression = BI_RGB;
    void* bits = nullptr;
    HBITMAP replacement = CreateDIBSection(screen_, &info, DIB_RGB_COLORS, &bits, nullptr, 0);
    if (!replacement) return false;
    HGDIOBJ previous = SelectObject(memory_, replacement);
    if (!previous || previous == HGDI_ERROR) {
        DeleteObject(replacement);
        return false;
    }
    if (bitmap_) DeleteObject(bitmap_);
    else original_ = previous;
    bitmap_ = replacement;
    pixels_ = static_cast<std::uint32_t*>(bits);
    capacityW_ = width;
    capacityH_ = height;
    return true;
}

Image ScreenReader::read(Rect r) {
    if (!memory_ || r.w <= 0 || r.h <= 0 || r.x < 0 || r.y < 0 ||
        r.x + r.w > 1920 || r.y + r.h > 1080 || !reserve(r.w, r.h)) return {};
    const int x = MulDiv(r.x, client_.cx, 1920);
    const int y = MulDiv(r.y, client_.cy, 1080);
    const int w = MulDiv(r.x + r.w, client_.cx, 1920) - x;
    const int h = MulDiv(r.y + r.h, client_.cy, 1080) - y;
    const int sx = x + origin_.x;
    const int sy = y + origin_.y;
    POINT first{sx, sy};
    POINT last{sx + w - 1, sy + h - 1};
    if (w <= 0 || h <= 0 || !MonitorFromPoint(first, MONITOR_DEFAULTTONULL) ||
        !MonitorFromPoint(last, MONITOR_DEFAULTTONULL)) return {};
    BOOL copied;
    if (w == r.w && h == r.h) {
        copied = BitBlt(memory_, 0, 0, r.w, r.h, screen_, sx, sy, SRCCOPY);
    } else {
        SetStretchBltMode(memory_, HALFTONE);
        SetBrushOrgEx(memory_, 0, 0, nullptr);
        copied = StretchBlt(memory_, 0, 0, r.w, r.h, screen_, sx, sy, w, h, SRCCOPY);
    }
    if (!copied || !GdiFlush()) return {};
    return {pixels_, capacityW_, r};
}

ClickResult ScreenReader::click(Point p) {
    if (originalCursor_ || !stillCurrent() || p.x < 0 || p.x >= 1920 || p.y < 0 || p.y >= 1080)
        return ClickResult::skipped;
    const int x = MulDiv(p.x, client_.cx, 1920);
    const int y = MulDiv(p.y, client_.cy, 1080);
    const POINT screenPoint{origin_.x + x, origin_.y + y};
    if (GetAncestor(WindowFromPoint(screenPoint), GA_ROOT) != game_) return ClickResult::skipped;
    // Match the regular interaction backend: Unity reads the cursor in addition
    // to the posted client coordinates. Restore it only if the user hasn't moved.
    POINT previous{};
    if (!GetCursorPos(&previous) || !SetCursorPos(screenPoint.x, screenPoint.y)) return ClickResult::skipped;
    originalCursor_ = previous;
    clickCursor_ = screenPoint;
    const LPARAM position = MAKELPARAM(x, y);
    if (!stillCurrent()) {
        finishCursorMove();
        return ClickResult::skipped;
    }
    BOOL posted = PostMessageW(game_, WM_LBUTTONDOWN, MK_LBUTTON, position);
    if (posted) {
        Sleep(10);
        // Balance a posted press even if focus changed during its hold.
        posted = PostMessageW(game_, WM_LBUTTONUP, 0, position);
    }
    if (posted) return ClickResult::posted;
    const DWORD error = GetLastError();
    finishCursorMove();
    return error == ERROR_ACCESS_DENIED ? ClickResult::accessDenied : ClickResult::skipped;
}

void ScreenReader::finishCursorMove() {
    if (!originalCursor_) return;
    const POINT previous = *originalCursor_;
    originalCursor_.reset();
    POINT current{};
    if (GetCursorPos(&current) && current.x == clickCursor_.x && current.y == clickCursor_.y && stillCurrent())
        SetCursorPos(previous.x, previous.y);
}

void ScreenReader::release() {
    finishCursorMove();
    if (original_) SelectObject(memory_, original_);
    if (bitmap_) DeleteObject(bitmap_);
    if (memory_) DeleteDC(memory_);
    if (screen_) ReleaseDC(nullptr, screen_);
    bitmap_ = nullptr;
    original_ = nullptr;
    memory_ = screen_ = nullptr;
    pixels_ = nullptr;
    game_ = nullptr;
    capacityW_ = capacityH_ = 0;
}

} // namespace lite
