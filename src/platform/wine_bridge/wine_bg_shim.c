#define _GNU_SOURCE
/* 见 docs/INTERFACE_LINUX.md §1.9 */
#include <dlfcn.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef struct _XDisplay Display;
typedef unsigned long XID;
typedef XID Window;
typedef XID Cursor;
typedef unsigned long Atom;
typedef unsigned long Time;
typedef int Bool;
typedef char *XPointer;

#define X_FocusIn       9
#define X_FocusOut      10
#define X_GrabSuccess   0
#define X_RevertToParent 2
#define X_Success       0
#define X_XA_WINDOW     33UL

typedef struct {
    int type;
    unsigned long serial;
    Bool send_event;
    Display *display;
    Window window;
} XAnyEventShim;

typedef union {
    int type;
    XAnyEventShim xany;
    long pad[24];
} XEventShim;

typedef Bool (*XPredicateFn)(Display *, XEventShim *, XPointer);

typedef Bool (*XCheckIfEventFn)(Display *, XEventShim *, XPredicateFn, XPointer);
typedef Bool (*XCheckTypedWindowEventFn)(Display *, Window, int, XEventShim *);
typedef int (*XWindowEventFn)(Display *, Window, long, XEventShim *);
typedef int (*XGetInputFocusFn)(Display *, Window *, int *);
typedef int (*XSetInputFocusFn)(Display *, Window, int, Time);
typedef int (*XWarpPointerFn)(Display *, Window, Window, int, int, unsigned int, unsigned int, int, int);
typedef int (*XGrabPointerFn)(Display *, Window, Bool, unsigned int, int, int, Window, Cursor, Time);
typedef int (*XUngrabPointerFn)(Display *, Time);
typedef int (*XGetWindowPropertyFn)(
    Display *, Window, Atom, long, long, Bool, Atom,
    Atom *, int *, unsigned long *, unsigned long *, unsigned char **
);
typedef Atom (*XInternAtomFn)(Display *, const char *, Bool);

static pthread_once_t g_init_once = PTHREAD_ONCE_INIT;
static XCheckIfEventFn real_XCheckIfEvent;
static XCheckTypedWindowEventFn real_XCheckTypedWindowEvent;
static XWindowEventFn real_XWindowEvent;
static XGetInputFocusFn real_XGetInputFocus;
static XSetInputFocusFn real_XSetInputFocus;
static XWarpPointerFn real_XWarpPointer;
static XGrabPointerFn real_XGrabPointer;
static XUngrabPointerFn real_XUngrabPointer;
static XGetWindowPropertyFn real_XGetWindowProperty;
static XInternAtomFn real_XInternAtom;

static _Atomic Window g_last_focus_win = 0;
static _Atomic int g_always_on = 0;
static const char *g_flag_path = NULL;
static const char *g_log_path = NULL;
static pthread_mutex_t g_state_mu = PTHREAD_MUTEX_INITIALIZER;
static int g_cached_active = 0;
static long g_last_check_ms = 0;
static Display *g_cached_atom_dpy = NULL;
static Atom g_net_active_atom = 0;

static long now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long)ts.tv_sec * 1000L + (long)(ts.tv_nsec / 1000000L);
}

static void init_syms(void) {
    real_XCheckIfEvent = (XCheckIfEventFn)dlsym(RTLD_NEXT, "XCheckIfEvent");
    real_XCheckTypedWindowEvent = (XCheckTypedWindowEventFn)dlsym(RTLD_NEXT, "XCheckTypedWindowEvent");
    real_XWindowEvent = (XWindowEventFn)dlsym(RTLD_NEXT, "XWindowEvent");
    real_XGetInputFocus = (XGetInputFocusFn)dlsym(RTLD_NEXT, "XGetInputFocus");
    real_XSetInputFocus = (XSetInputFocusFn)dlsym(RTLD_NEXT, "XSetInputFocus");
    real_XWarpPointer = (XWarpPointerFn)dlsym(RTLD_NEXT, "XWarpPointer");
    real_XGrabPointer = (XGrabPointerFn)dlsym(RTLD_NEXT, "XGrabPointer");
    real_XUngrabPointer = (XUngrabPointerFn)dlsym(RTLD_NEXT, "XUngrabPointer");
    real_XGetWindowProperty = (XGetWindowPropertyFn)dlsym(RTLD_NEXT, "XGetWindowProperty");
    real_XInternAtom = (XInternAtomFn)dlsym(RTLD_NEXT, "XInternAtom");

    const char *always = getenv("WINE_BG_SHIM_ALWAYS");
    if (always && strcmp(always, "1") == 0) {
        atomic_store(&g_always_on, 1);
    }
    const char *flag = getenv("WINE_BG_SHIM_FLAG");
    if (flag && flag[0] != '\0') {
        g_flag_path = flag;
    }
    const char *logp = getenv("WINE_BG_SHIM_LOG");
    if (logp && logp[0] != '\0') {
        g_log_path = logp;
    }
}

static void shim_log(const char *fmt, ...) {
    if (!g_log_path) return;
    FILE *fp = fopen(g_log_path, "a");
    if (!fp) return;
    va_list ap;
    va_start(ap, fmt);
    vfprintf(fp, fmt, ap);
    va_end(ap);
    fputc('\n', fp);
    fclose(fp);
}

static int shim_active(void) {
    pthread_once(&g_init_once, init_syms);
    if (atomic_load(&g_always_on)) return 1;
    if (!g_flag_path) return 0;

    long t = now_ms();
    pthread_mutex_lock(&g_state_mu);
    if (t - g_last_check_ms >= 50) {
        int next = (access(g_flag_path, F_OK) == 0) ? 1 : 0;
        if (next != g_cached_active) {
            shim_log("active=%d focus_win=0x%lx", next, (unsigned long)atomic_load(&g_last_focus_win));
        }
        g_cached_active = next;
        g_last_check_ms = t;
    }
    int active = g_cached_active;
    pthread_mutex_unlock(&g_state_mu);
    return active;
}

static void note_event(const XEventShim *ev) {
    if (!ev) return;
    if (ev->type == X_FocusIn && ev->xany.window != 0) {
        Window prev = atomic_exchange(&g_last_focus_win, ev->xany.window);
        if (prev != ev->xany.window) {
            shim_log("FocusIn win=0x%lx", (unsigned long)ev->xany.window);
        }
    }
}

static Atom net_active_atom(Display *dpy) {
    if (!dpy || !real_XInternAtom) return 0;
    pthread_mutex_lock(&g_state_mu);
    if (g_cached_atom_dpy != dpy || g_net_active_atom == 0) {
        g_cached_atom_dpy = dpy;
        g_net_active_atom = real_XInternAtom(dpy, "_NET_ACTIVE_WINDOW", 1);
    }
    Atom a = g_net_active_atom;
    pthread_mutex_unlock(&g_state_mu);
    return a;
}

static Bool swallow_focus_out_pred(Display *dpy, XEventShim *ev, XPointer arg) {
    (void)dpy;
    (void)arg;
    return (ev && ev->type == X_FocusOut) ? 1 : 0;
}

static void drain_focus_out(Display *dpy) {
    if (!real_XCheckIfEvent) return;
    XEventShim drop;
    while (real_XCheckIfEvent(dpy, &drop, swallow_focus_out_pred, NULL)) {
        shim_log("swallowed FocusOut win=0x%lx", (unsigned long)drop.xany.window);
    }
}

Bool XCheckIfEvent(Display *dpy, XEventShim *ev, XPredicateFn pred, XPointer arg) {
    pthread_once(&g_init_once, init_syms);
    if (!real_XCheckIfEvent) return 0;
    if (shim_active()) {
        drain_focus_out(dpy);
    }
    Bool ok = real_XCheckIfEvent(dpy, ev, pred, arg);
    if (!ok) return 0;
    note_event(ev);
    if (shim_active() && ev->type == X_FocusOut) {
        shim_log("swallowed matched FocusOut win=0x%lx", (unsigned long)ev->xany.window);
        return 0;
    }
    return ok;
}

Bool XCheckTypedWindowEvent(Display *dpy, Window w, int event_type, XEventShim *ev) {
    pthread_once(&g_init_once, init_syms);
    if (!real_XCheckTypedWindowEvent) return 0;
    if (shim_active() && event_type == X_FocusOut) {
        drain_focus_out(dpy);
        return 0;
    }
    Bool ok = real_XCheckTypedWindowEvent(dpy, w, event_type, ev);
    if (ok) note_event(ev);
    return ok;
}

int XWindowEvent(Display *dpy, Window w, long event_mask, XEventShim *ev) {
    pthread_once(&g_init_once, init_syms);
    if (!real_XWindowEvent) return 0;
    for (;;) {
        int r = real_XWindowEvent(dpy, w, event_mask, ev);
        note_event(ev);
        if (shim_active() && ev->type == X_FocusOut) {
            shim_log("swallowed XWindowEvent FocusOut win=0x%lx", (unsigned long)ev->xany.window);
            continue;
        }
        return r;
    }
}

int XGetInputFocus(Display *dpy, Window *focus_return, int *revert_to_return) {
    pthread_once(&g_init_once, init_syms);
    if (shim_active()) {
        Window fw = atomic_load(&g_last_focus_win);
        if (fw != 0) {
            if (focus_return) *focus_return = fw;
            if (revert_to_return) *revert_to_return = X_RevertToParent;
            return 1;
        }
    }
    if (!real_XGetInputFocus) return 0;
    return real_XGetInputFocus(dpy, focus_return, revert_to_return);
}

int XSetInputFocus(Display *dpy, Window focus, int revert_to, Time time) {
    pthread_once(&g_init_once, init_syms);
    if (shim_active()) {
        if (focus > 1) {
            atomic_store(&g_last_focus_win, focus);
        }
        shim_log("blocked XSetInputFocus win=0x%lx", (unsigned long)focus);
        return 1;
    }
    if (!real_XSetInputFocus) return 0;
    return real_XSetInputFocus(dpy, focus, revert_to, time);
}

int XWarpPointer(
    Display *dpy, Window src_w, Window dest_w,
    int src_x, int src_y, unsigned int src_width, unsigned int src_height,
    int dest_x, int dest_y
) {
    pthread_once(&g_init_once, init_syms);
    if (shim_active()) {
        return 1;
    }
    if (!real_XWarpPointer) return 0;
    return real_XWarpPointer(dpy, src_w, dest_w, src_x, src_y, src_width, src_height, dest_x, dest_y);
}

int XGrabPointer(
    Display *dpy, Window grab_window, Bool owner_events,
    unsigned int event_mask, int pointer_mode, int keyboard_mode,
    Window confine_to, Cursor cursor, Time time
) {
    pthread_once(&g_init_once, init_syms);
    if (shim_active()) {
        shim_log("faked XGrabPointer win=0x%lx", (unsigned long)grab_window);
        return X_GrabSuccess;
    }
    if (!real_XGrabPointer) return X_GrabSuccess;
    return real_XGrabPointer(
        dpy, grab_window, owner_events, event_mask,
        pointer_mode, keyboard_mode, confine_to, cursor, time
    );
}

int XUngrabPointer(Display *dpy, Time time) {
    pthread_once(&g_init_once, init_syms);
    if (shim_active()) {
        return 1;
    }
    if (!real_XUngrabPointer) return 0;
    return real_XUngrabPointer(dpy, time);
}

int XGetWindowProperty(
    Display *dpy, Window w, Atom property,
    long long_offset, long long_length, Bool del, Atom req_type,
    Atom *actual_type_return, int *actual_format_return,
    unsigned long *nitems_return, unsigned long *bytes_after_return,
    unsigned char **prop_return
) {
    pthread_once(&g_init_once, init_syms);
    if (!real_XGetWindowProperty) return 1;
    int r = real_XGetWindowProperty(
        dpy, w, property, long_offset, long_length, del, req_type,
        actual_type_return, actual_format_return, nitems_return,
        bytes_after_return, prop_return
    );
    if (r == X_Success && shim_active()) {
        Window fw = atomic_load(&g_last_focus_win);
        Atom net_active = net_active_atom(dpy);
        if (fw != 0 && net_active != 0 && property == net_active &&
            actual_format_return && *actual_format_return == 32 &&
            nitems_return && *nitems_return >= 1 &&
            prop_return && *prop_return != NULL) {
            unsigned long *vals = (unsigned long *)(*prop_return);
            vals[0] = (unsigned long)fw;
            if (actual_type_return && *actual_type_return == 0) {
                *actual_type_return = X_XA_WINDOW;
            }
        }
    }
    return r;
}
