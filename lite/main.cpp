#include "capture.h"
#include "dialog.h"
#include "star_link.h"

#include <algorithm>

namespace {
using namespace lite;

constexpr wchar_t kClass[] = L"OkApLiteOverlay";
constexpr UINT kForegroundChanged = WM_APP + 1;
constexpr UINT_PTR kScanTimer = 1;
constexpr UINT_PTR kRetryHook = 2;
constexpr int kDialogId = 101, kStarId = 102;

struct Overlay {
    HWND window{}, dialogButton{}, starButton{}, game{};
    HFONT font{};
    HWINEVENTHOOK hook{};
    ScreenReader screen;
    StarLinkState star{};
    DialogState dialog{};
    bool dialogsOn{}, starOn{}, inputDenied{};
    UINT interval{};
    std::uint64_t nextDialog{}, nextStar{}, restoreAt{};
    const wchar_t* title{};

    void caption(const wchar_t* value) {
        if (title && wcscmp(title, value) == 0) return;
        title = value;
        SetWindowTextW(window, value);
    }

    void schedule(UINT ms) {
        if (interval == ms) return;
        if (ms) SetTimer(window, kScanTimer, ms, nullptr);
        else KillTimer(window, kScanTimer);
        interval = ms;
    }

    void detach() {
        schedule(0);
        game = nullptr;
        screen.release();
        star = {};
        dialog = {};
        nextDialog = nextStar = restoreAt = 0;
        inputDenied = false;
    }

    void refresh() {
        HWND foreground = GetForegroundWindow();
        if (game && game == foreground && !IsIconic(game)) return;
        detach();
        if (!(dialogsOn || starOn)) {
            caption(L"ok-ap");
        } else if (isGameWindow(foreground)) {
            game = foreground;
            caption(L"ok-ap · 已连接");
            schedule(50);
        } else {
            caption(L"ok-ap · 等待游戏");
        }
    }

    void scan() {
        if (!game || game != GetForegroundWindow() || IsIconic(game)) {
            refresh();
            return;
        }
        const auto now = GetTickCount64();
        // Unity may consume the posted click on its next game frame. Leave
        // the cursor there briefly without blocking the window message loop.
        if (restoreAt) {
            if (now < restoreAt) {
                schedule(static_cast<UINT>(restoreAt - now));
                return;
            }
            screen.finishCursorMove();
            restoreAt = 0;
        }
        const auto binding = screen.bind(game);
        if (binding != BindResult::ready) {
            star = {};
            dialog = {};
            screen.release();
            inputDenied = false;
            caption(binding == BindResult::wrongAspectRatio ? L"ok-ap · 请设为 16:9 窗口" : L"ok-ap · 等待画面");
            schedule(1000);
            return;
        }
        if (!inputDenied) caption(L"ok-ap · 已连接");
        std::optional<Point> action;
        if (starOn && now >= nextStar) {
            action = starLinkStep(screen, star, now);
            nextStar = now + (star.inScene ? 65 : 250);
        }
        if (!action && dialogsOn && now >= nextDialog) {
            action = dialogStep(screen, dialog, now);
            nextDialog = now + 250;
        }
        if (action) {
            const auto result = screen.click(*action);
            if (result == ClickResult::accessDenied) {
                inputDenied = true;
                caption(L"ok-ap · 请以管理员运行");
            } else if (result == ClickResult::posted) {
                inputDenied = false;
                caption(L"ok-ap · 已连接");
                restoreAt = GetTickCount64() + 100;
                schedule(100);
                return;
            }
        }
        // Re-arm for the next due detector, so star-link bursts do not
        // increase the number of story scans or idle wake-ups.
        auto due = dialogsOn ? nextDialog : nextStar;
        if (starOn) due = std::min(due, nextStar);
        const auto end = GetTickCount64();
        schedule(static_cast<UINT>(std::clamp<ULONGLONG>(due > end ? due - end : 1, 16, 250)));
    }
};

Overlay app;

void CALLBACK foregroundEvent(HWINEVENTHOOK, DWORD, HWND foreground, LONG, LONG, DWORD, DWORD) {
    PostMessageW(app.window, kForegroundChanged, reinterpret_cast<WPARAM>(foreground), 0);
}

void registerForegroundHook() {
    if (!app.hook) app.hook = SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND,
        nullptr, foregroundEvent, 0, 0, WINEVENT_OUTOFCONTEXT);
    if (app.hook) KillTimer(app.window, kRetryHook);
    else SetTimer(app.window, kRetryHook, 1500, nullptr);
}

void toggled() {
    app.dialogsOn = SendMessageW(app.dialogButton, BM_GETCHECK, 0, 0) == BST_CHECKED;
    app.starOn = SendMessageW(app.starButton, BM_GETCHECK, 0, 0) == BST_CHECKED;
    app.detach();
    if (app.dialogsOn || app.starOn) {
        registerForegroundHook();
    } else {
        KillTimer(app.window, kRetryHook);
        if (app.hook) UnhookWinEvent(app.hook);
        app.hook = nullptr;
    }
    app.refresh();
}

void layout(UINT dpi) {
    auto px = [dpi](int value) { return MulDiv(value, dpi, 96); };
    HFONT font = CreateFontW(-px(14), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
        DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY,
        DEFAULT_PITCH, L"Microsoft YaHei UI");
    HWND buttons[] = {app.dialogButton, app.starButton};
    for (int i = 0; i < 2; ++i) {
        MoveWindow(buttons[i], px(10 + i * 91), px(3), px(90), px(32), TRUE);
        SendMessageW(buttons[i], WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
    }
    if (app.font) DeleteObject(app.font);
    app.font = font;
}

LRESULT CALLBACK windowProc(HWND hwnd, UINT message, WPARAM w, LPARAM l) {
    switch (message) {
        case WM_CREATE: {
            app.window = hwnd;
            constexpr DWORD style = WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_AUTOCHECKBOX;
            auto button = [hwnd](int id, const wchar_t* text) {
                return CreateWindowExW(0, L"BUTTON", text, style, 0, 0, 0, 0, hwnd,
                    reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)), GetModuleHandleW(nullptr), nullptr);
            };
            app.dialogButton = button(kDialogId, L"跳剧情");
            app.starButton = button(kStarId, L"辅助星结");
            if (!app.dialogButton || !app.starButton) return -1;
            layout(GetDpiForWindow(hwnd));
            return 0;
        }
        case WM_COMMAND:
            if (HIWORD(w) == BN_CLICKED && (LOWORD(w) == kDialogId || LOWORD(w) == kStarId))
                toggled();
            return 0;
        case kForegroundChanged:
            // A rapid switch away and back still ends the previous attachment.
            if (app.game && app.game != reinterpret_cast<HWND>(w)) {
                app.screen.cancelCursorMove();
                app.detach();
            }
            app.refresh();
            return 0;
        case WM_TIMER:
            if (w == kScanTimer && app.interval) app.scan();
            else if (w == kRetryHook && (app.dialogsOn || app.starOn)) {
                registerForegroundHook();
                app.refresh();
            }
            return 0;
        case WM_DPICHANGED: {
            auto* bounds = reinterpret_cast<RECT*>(l);
            SetWindowPos(hwnd, nullptr, bounds->left, bounds->top,
                bounds->right - bounds->left, bounds->bottom - bounds->top,
                SWP_NOZORDER | SWP_NOACTIVATE);
            layout(HIWORD(w));
            return 0;
        }
        case WM_DESTROY:
            KillTimer(hwnd, kRetryHook);
            if (app.hook) UnhookWinEvent(app.hook);
            app.hook = nullptr;
            app.detach();
            if (app.font) DeleteObject(app.font);
            PostQuitMessage(0);
            return 0;
    }
    return DefWindowProcW(hwnd, message, w, l);
}
} // namespace

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, PWSTR, int) {
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    HANDLE singleton = CreateMutexW(nullptr, FALSE, L"Local\\OkApNativeLiteOverlay");
    if (!singleton) return 1;
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        if (HWND existing = FindWindowW(kClass, nullptr))
            ShowWindow(existing, SW_SHOWNOACTIVATE);
        CloseHandle(singleton);
        return 0;
    }
    WNDCLASSW windowClass{};
    windowClass.lpfnWndProc = windowProc;
    windowClass.hInstance = instance;
    windowClass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    windowClass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_BTNFACE + 1);
    windowClass.lpszClassName = kClass;
    if (!RegisterClassW(&windowClass)) return 1;
    const UINT dpi = GetDpiForSystem();
    constexpr DWORD style = WS_CAPTION | WS_SYSMENU;
    constexpr DWORD exStyle = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE;
    RECT bounds{0, 0, MulDiv(194, dpi, 96), MulDiv(38, dpi, 96)};
    AdjustWindowRectExForDpi(&bounds, style, FALSE, exStyle, dpi);
    RECT work{};
    SystemParametersInfoW(SPI_GETWORKAREA, 0, &work, 0);
    HWND hwnd = CreateWindowExW(exStyle, kClass, L"ok-ap", style,
        work.left + MulDiv(20, dpi, 96), work.top + MulDiv(90, dpi, 96),
        bounds.right - bounds.left, bounds.bottom - bounds.top, nullptr, nullptr, instance, nullptr);
    if (!hwnd) return 1;
    ShowWindow(hwnd, SW_SHOWNOACTIVATE);
    MSG msg{};
    BOOL result;
    while ((result = GetMessageW(&msg, nullptr, 0, 0)) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }
    CloseHandle(singleton);
    return result == -1 ? 1 : static_cast<int>(msg.wParam);
}
