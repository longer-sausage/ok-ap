//go:build windows

package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

const (
	wmMouseMove   = 0x0200
	wmLButtonDown = 0x0201
	wmLButtonUp   = 0x0202
	wmRButtonDown = 0x0204
	wmRButtonUp   = 0x0205
	mkLButton     = 0x0001
	mkRButton     = 0x0002

	inputMouse    = 0
	inputKeyboard = 1

	mouseEventFMove       = 0x0001
	mouseEventFLeftDown   = 0x0002
	mouseEventFLeftUp     = 0x0004
	mouseEventFRightDown  = 0x0008
	mouseEventFRightUp    = 0x0010
	mouseEventFMiddleDown = 0x0020
	mouseEventFMiddleUp   = 0x0040
	mouseEventFWheel      = 0x0800

	keyEventFExtendedKey = 0x0001
	keyEventFKeyUp       = 0x0002
)

var (
	user32                  = syscall.NewLazyDLL("user32.dll")
	kernel32                = syscall.NewLazyDLL("kernel32.dll")
	procGetCurrentProcessId = kernel32.NewProc("GetCurrentProcessId")
	procGetCurrentThreadId  = kernel32.NewProc("GetCurrentThreadId")
	procGetForegroundWindow = user32.NewProc("GetForegroundWindow")
	procSetForegroundWindow = user32.NewProc("SetForegroundWindow")
	procBringWindowToTop    = user32.NewProc("BringWindowToTop")
	procAttachThreadInput   = user32.NewProc("AttachThreadInput")
	procGetCursorPos        = user32.NewProc("GetCursorPos")
	procSetCursorPos        = user32.NewProc("SetCursorPos")
	procEnumWindows         = user32.NewProc("EnumWindows")
	procIsWindowVisible     = user32.NewProc("IsWindowVisible")
	procGetWindowTextW      = user32.NewProc("GetWindowTextW")
	procGetClassNameW       = user32.NewProc("GetClassNameW")
	procGetWindowThreadPID  = user32.NewProc("GetWindowThreadProcessId")
	procGetClientRect       = user32.NewProc("GetClientRect")
	procClientToScreen      = user32.NewProc("ClientToScreen")
	procPostMessageW        = user32.NewProc("PostMessageW")
	procMapVirtualKeyW      = user32.NewProc("MapVirtualKeyW")
	procSendInput           = user32.NewProc("SendInput")
)

type point struct {
	x int32
	y int32
}

type rect struct {
	left   int32
	top    int32
	right  int32
	bottom int32
}

// amd64 Windows INPUT struct is 40 bytes: uint32 type + 4 bytes padding + 32-byte union.
type mouseInput struct {
	dx          int32
	dy          int32
	mouseData   uint32
	dwFlags     uint32
	time        uint32
	_pad        uint32
	dwExtraInfo uintptr
}

type keybdInput struct {
	wVk         uint16
	wScan       uint16
	dwFlags     uint32
	time        uint32
	_pad        uint32
	dwExtraInfo uintptr
}

type inputStruct struct {
	inputType uint32
	_pad      uint32
	data      [32]byte
}

func makeMouseInput(dx, dy int32, mouseData, flags uint32) inputStruct {
	var in inputStruct
	in.inputType = inputMouse
	mi := (*mouseInput)(unsafe.Pointer(&in.data[0]))
	mi.dx = dx
	mi.dy = dy
	mi.mouseData = mouseData
	mi.dwFlags = flags
	return in
}

func makeKeyInput(vk, scan uint16, flags uint32) inputStruct {
	var in inputStruct
	in.inputType = inputKeyboard
	ki := (*keybdInput)(unsafe.Pointer(&in.data[0]))
	ki.wVk = vk
	ki.wScan = scan
	ki.dwFlags = flags
	return in
}

func resolveScanCode(vk, scan uint16) uint16 {
	if scan != 0 {
		return scan
	}
	mapped, _, _ := procMapVirtualKeyW.Call(uintptr(vk), 0)
	return uint16(mapped)
}

type request struct {
	Cmd      string `json:"cmd"`
	Hwnd     string `json:"hwnd"`
	X        int32  `json:"x"`
	Y        int32  `json:"y"`
	Dx       int32  `json:"dx"`
	Dy       int32  `json:"dy"`
	Button   string `json:"button"`
	VK       uint16 `json:"vk"`
	Scan     uint16 `json:"scan"`
	Extended bool   `json:"extended"`
	Delta    int32  `json:"delta"`
	Steps    int    `json:"steps"`
	DelayMs  int    `json:"delay_ms"`
}

type winEntry struct {
	Hwnd   string `json:"hwnd"`
	Title  string `json:"title"`
	Class  string `json:"class"`
	PID    uint32 `json:"pid"`
	X      int32  `json:"x"`
	Y      int32  `json:"y"`
	Width  int32  `json:"width"`
	Height int32  `json:"height"`
}

func parseHwnd(s string) (uintptr, error) {
	s = strings.TrimSpace(s)
	base := 10
	if strings.HasPrefix(s, "0x") || strings.HasPrefix(s, "0X") {
		s = s[2:]
		base = 16
	}
	v, err := strconv.ParseUint(s, base, 64)
	return uintptr(v), err
}

func makeLParam(x, y int32) uintptr {
	lo := uintptr(uint16(int16(x)))
	hi := uintptr(uint16(int16(y)))
	return lo | (hi << 16)
}

func getWindowText(hwnd uintptr) string {
	buf := make([]uint16, 256)
	n, _, _ := procGetWindowTextW.Call(hwnd, uintptr(unsafe.Pointer(&buf[0])), uintptr(len(buf)))
	if n == 0 {
		return ""
	}
	return syscall.UTF16ToString(buf[:n])
}

func getClassName(hwnd uintptr) string {
	buf := make([]uint16, 256)
	n, _, _ := procGetClassNameW.Call(hwnd, uintptr(unsafe.Pointer(&buf[0])), uintptr(len(buf)))
	if n == 0 {
		return ""
	}
	return syscall.UTF16ToString(buf[:n])
}

func listWindows() []winEntry {
	var out []winEntry
	cb := syscall.NewCallback(func(hwnd, _ uintptr) uintptr {
		vis, _, _ := procIsWindowVisible.Call(hwnd)
		if vis == 0 {
			return 1
		}
		var pid uint32
		procGetWindowThreadPID.Call(hwnd, uintptr(unsafe.Pointer(&pid)))
		var rc rect
		procGetClientRect.Call(hwnd, uintptr(unsafe.Pointer(&rc)))
		pt := point{0, 0}
		procClientToScreen.Call(hwnd, uintptr(unsafe.Pointer(&pt)))
		out = append(out, winEntry{
			Hwnd:   fmt.Sprintf("0x%x", hwnd),
			Title:  getWindowText(hwnd),
			Class:  getClassName(hwnd),
			PID:    pid,
			X:      pt.x,
			Y:      pt.y,
			Width:  rc.right - rc.left,
			Height: rc.bottom - rc.top,
		})
		return 1
	})
	procEnumWindows.Call(cb, 0)
	return out
}

func getCursor() [2]int32 {
	var pt point
	procGetCursorPos.Call(uintptr(unsafe.Pointer(&pt)))
	return [2]int32{pt.x, pt.y}
}

func mouseButtonFlag(button string, down bool) (uint32, bool) {
	switch strings.ToLower(strings.TrimSpace(button)) {
	case "", "left":
		if down {
			return mouseEventFLeftDown, true
		}
		return mouseEventFLeftUp, true
	case "right":
		if down {
			return mouseEventFRightDown, true
		}
		return mouseEventFRightUp, true
	case "middle":
		if down {
			return mouseEventFMiddleDown, true
		}
		return mouseEventFMiddleUp, true
	default:
		return 0, false
	}
}

func handle(req request, quitCh chan struct{}) map[string]any {
	switch req.Cmd {
	case "ping":
		pid, _, _ := procGetCurrentProcessId.Call()
		fg, _, _ := procGetForegroundWindow.Call()
		return map[string]any{
			"ok":     true,
			"pid":    uint32(pid),
			"fg":     fmt.Sprintf("0x%x", fg),
			"cursor": getCursor(),
		}
	case "list_windows":
		return map[string]any{
			"ok":      true,
			"windows": listWindows(),
		}
	case "key_down", "key_up":
		scan := resolveScanCode(req.VK, req.Scan)
		var flags uint32
		if req.Extended {
			flags |= keyEventFExtendedKey
		}
		if req.Cmd == "key_up" {
			flags |= keyEventFKeyUp
		}
		in := makeKeyInput(req.VK, scan, flags)
		sent, _, err := procSendInput.Call(1, uintptr(unsafe.Pointer(&in)), unsafe.Sizeof(in))
		return map[string]any{
			"ok":   sent == 1,
			"sent": sent,
			"err":  fmt.Sprintf("%v", err),
		}
	case "mouse_move_abs":
		r, _, err := procSetCursorPos.Call(uintptr(req.X), uintptr(req.Y))
		return map[string]any{"ok": r != 0, "err": fmt.Sprintf("%v", err)}
	case "mouse_move_rel":
		steps := req.Steps
		if steps < 1 {
			steps = 1
		}
		baseDx, remDx := req.Dx/int32(steps), req.Dx%int32(steps)
		baseDy, remDy := req.Dy/int32(steps), req.Dy%int32(steps)
		var totalSent uintptr
		for i := 0; i < steps; i++ {
			mdx, mdy := baseDx, baseDy
			if remDx > 0 {
				mdx++
				remDx--
			} else if remDx < 0 {
				mdx--
				remDx++
			}
			if remDy > 0 {
				mdy++
				remDy--
			} else if remDy < 0 {
				mdy--
				remDy++
			}
			in := makeMouseInput(mdx, mdy, 0, mouseEventFMove)
			sent, _, _ := procSendInput.Call(1, uintptr(unsafe.Pointer(&in)), unsafe.Sizeof(in))
			totalSent += sent
			if req.DelayMs > 0 {
				time.Sleep(time.Duration(req.DelayMs) * time.Millisecond)
			}
		}
		return map[string]any{
			"ok":    totalSent == uintptr(steps),
			"sent":  totalSent,
			"steps": steps,
		}
	case "post_mouse_down":
		hwnd, err := parseHwnd(req.Hwnd)
		if err != nil || hwnd == 0 {
			return map[string]any{"ok": false, "error": "invalid hwnd"}
		}
		lp := makeLParam(req.X, req.Y)
		msgID, wParam := uintptr(wmLButtonDown), uintptr(mkLButton)
		if strings.EqualFold(req.Button, "right") {
			msgID, wParam = wmRButtonDown, mkRButton
		}
		r1, _, e1 := procPostMessageW.Call(hwnd, wmMouseMove, 0, lp)
		r2, _, e2 := procPostMessageW.Call(hwnd, msgID, wParam, lp)
		return map[string]any{
			"ok":  r1 != 0 && r2 != 0,
			"r":   []uintptr{r1, r2},
			"err": fmt.Sprintf("%v|%v", e1, e2),
		}
	case "post_mouse_up":
		hwnd, err := parseHwnd(req.Hwnd)
		if err != nil || hwnd == 0 {
			return map[string]any{"ok": false, "error": "invalid hwnd"}
		}
		lp := makeLParam(req.X, req.Y)
		msgID := uintptr(wmLButtonUp)
		if strings.EqualFold(req.Button, "right") {
			msgID = wmRButtonUp
		}
		r1, _, e1 := procPostMessageW.Call(hwnd, msgID, 0, lp)
		return map[string]any{
			"ok":  r1 != 0,
			"r":   []uintptr{r1},
			"err": fmt.Sprintf("%v", e1),
		}
	case "mouse_down", "mouse_up":
		flag, ok := mouseButtonFlag(req.Button, req.Cmd == "mouse_down")
		if !ok {
			return map[string]any{"ok": false, "error": "invalid button: " + req.Button}
		}
		in := makeMouseInput(0, 0, 0, flag)
		sent, _, err := procSendInput.Call(1, uintptr(unsafe.Pointer(&in)), unsafe.Sizeof(in))
		return map[string]any{
			"ok":   sent == 1,
			"sent": sent,
			"err":  fmt.Sprintf("%v", err),
		}
	case "mouse_wheel":
		in := makeMouseInput(0, 0, uint32(req.Delta*120), mouseEventFWheel)
		sent, _, err := procSendInput.Call(1, uintptr(unsafe.Pointer(&in)), unsafe.Sizeof(in))
		return map[string]any{
			"ok":   sent == 1,
			"sent": sent,
			"err":  fmt.Sprintf("%v", err),
		}
	case "focus":
		hwnd, err := parseHwnd(req.Hwnd)
		if err != nil || hwnd == 0 {
			return map[string]any{"ok": false, "error": "invalid hwnd"}
		}
		curTid, _, _ := procGetCurrentThreadId.Call()
		fgHwnd, _, _ := procGetForegroundWindow.Call()
		var fgTid, targetTid uint32
		if fgHwnd != 0 {
			ret, _, _ := procGetWindowThreadPID.Call(fgHwnd, 0)
			fgTid = uint32(ret)
		}
		ret, _, _ := procGetWindowThreadPID.Call(hwnd, 0)
		targetTid = uint32(ret)
		attachedFg := false
		if fgTid != 0 && uintptr(fgTid) != curTid {
			r, _, _ := procAttachThreadInput.Call(curTid, uintptr(fgTid), 1)
			attachedFg = r != 0
		}
		attachedTarget := false
		if targetTid != 0 && uintptr(targetTid) != curTid && targetTid != fgTid {
			r, _, _ := procAttachThreadInput.Call(curTid, uintptr(targetTid), 1)
			attachedTarget = r != 0
		}
		defer func() {
			if attachedTarget {
				procAttachThreadInput.Call(curTid, uintptr(targetTid), 0)
			}
			if attachedFg {
				procAttachThreadInput.Call(curTid, uintptr(fgTid), 0)
			}
		}()
		procBringWindowToTop.Call(hwnd)
		procSetForegroundWindow.Call(hwnd)
		newFg, _, _ := procGetForegroundWindow.Call()
		return map[string]any{
			"ok": newFg == hwnd,
			"fg": fmt.Sprintf("0x%x", newFg),
		}
	case "quit":
		select {
		case <-quitCh:
		default:
			close(quitCh)
		}
		return map[string]any{"ok": true}
	default:
		return map[string]any{"ok": false, "error": "unknown cmd: " + req.Cmd}
	}
}

func main() {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		fmt.Printf("ERROR listen: %v\n", err)
		_ = os.Stdout.Sync()
		os.Exit(1)
	}
	defer ln.Close()

	_, port, _ := net.SplitHostPort(ln.Addr().String())
	fmt.Printf("READY %s\n", port)
	_ = os.Stdout.Sync()

	quitCh := make(chan struct{})
	go func() {
		<-quitCh
		time.Sleep(20 * time.Millisecond)
		_ = ln.Close()
	}()

	for {
		conn, err := ln.Accept()
		if err != nil {
			select {
			case <-quitCh:
				return
			default:
				continue
			}
		}
		go func(c net.Conn) {
			defer c.Close()
			sc := bufio.NewScanner(c)
			enc := json.NewEncoder(c)
			for sc.Scan() {
				var req request
				if err := json.Unmarshal(sc.Bytes(), &req); err != nil {
					_ = enc.Encode(map[string]any{"ok": false, "error": err.Error()})
					continue
				}
				_ = enc.Encode(handle(req, quitCh))
				if req.Cmd == "quit" {
					return
				}
			}
		}(conn)
	}
}
