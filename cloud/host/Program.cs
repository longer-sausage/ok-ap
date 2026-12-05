using System.Reflection;
using System.Text.Json;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace OkApCloud;

internal sealed class GameWindow : Form
{
    const string GameUrl = "https://azurpromilia.manjuu.com/cloudgame/play";
    static readonly Size GameSize = new(1920, 1080);
    // Keep the rendering surface when Windows shrinks the minimized form's client area to zero.
    readonly WebView2 view = new() { Size = GameSize };
    readonly string profile;
    readonly bool backgroundOnly;
    readonly StreamReader input = new(Console.OpenStandardInput());
    readonly StreamWriter output = new(Console.OpenStandardOutput()) { AutoFlush = true };
    readonly Dictionary<string, JsonElement> held = new();
    double? heldDocument;
    readonly SemaphoreSlim inputGate = new(1, 1);
    bool closing, closedBrowser;
    CoreWebView2 core => view.CoreWebView2;

    GameWindow(string folder, bool background)
    {
        profile = folder;
        backgroundOnly = background;
        if (background) { ShowInTaskbar = false; Opacity = 0; }
        Text = "ok-ap · 云蓝色星原";
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        ClientSize = GameSize;
        WindowState = FormWindowState.Minimized;
        Controls.Add(view);
    }

    protected override bool ShowWithoutActivation => true;

    protected override CreateParams CreateParams
    {
        get {
            var parameters = base.CreateParams;
            if (backgroundOnly) parameters.ExStyle |= 0x08000000; // WS_EX_NOACTIVATE
            return parameters;
        }
    }

    protected override async void OnFormClosing(FormClosingEventArgs e)
    {
        if (closing && !closedBrowser) { e.Cancel = true; return; }
        if (!closedBrowser && core != null)
        {
            e.Cancel = true;
            closing = true;
            try
            {
                var exited = new TaskCompletionSource();
                var environment = core.Environment;
                environment.BrowserProcessExited += (_, _) => exited.TrySetResult();
                try { await Release(); }
                catch (Exception ex) { Console.Error.WriteLine(ex.Message); }
                finally { view.Dispose(); }
                await Task.WhenAny(exited.Task, Task.Delay(3500));
            }
            finally
            {
                closedBrowser = true;
                BeginInvoke(Close);
            }
            return;
        }
        base.OnFormClosing(e);
    }

    // Capture and input use the same verified stream and visible rectangle.
    const string Surface = """
      (() => {
        if (location.origin !== 'https://azurpromilia.manjuu.com' ||
            !/^\/cloudgame\/play\/?$/.test(location.pathname)) return null;
        const host = document.getElementById('gameVideo');
        const el = host?.querySelector('video#WelinkGameVideo,canvas#WelinkGameVideo');
        if (!el) return null;
        const video = el.tagName === 'VIDEO';
        if (video && (el.readyState < 2 || el.paused || !el.videoWidth)) return null;
        const w = video ? el.videoWidth : el.width, h = video ? el.videoHeight : el.height;
        if (!w || !h || Math.abs(w/h - 16/9) > 0.025) return null;
        let {x,y,width,height} = el.getBoundingClientRect();
        if (getComputedStyle(el).objectFit === 'contain') {
          const k = Math.min(width/w,height/h);
          x += (width-w*k)/2; y += (height-h*k)/2; width=w*k; height=h*k;
        }
        if (width < 16 || height < 9 || Math.abs(width/height - 16/9) > .025 ||
            x < -.5 || y < -.5 || x+width > innerWidth+.5 || y+height > innerHeight+.5 ||
            !host.contains(document.elementFromPoint(x+width/2,y+height/2))) return null;
        return {el,host,x,y,width,height};
      })()
      """;

    async Task<JsonElement> Evaluate(string code)
    {
        var json = await core.ExecuteScriptAsync(code);
        return JsonSerializer.Deserialize<JsonElement>(json);
    }

    // CDP delivers trusted input to the browser's current target. Mark our CDP
    // events with a reserved timestamp so a capture listener can check the
    // destination at delivery, including in newly navigated documents/frames.
    const string InputGuard = """
      (() => {
        const surface = () => SURFACE;
        const [seconds, millis] = crypto.getRandomValues(new Uint32Array(2));
        const stamp = 4102444800 + seconds + millis % 1000 / 1000; // Unix seconds after 2100-01-01
        const grants = new Map();
        const pressed = new Map(), receipts = new Set();
        const editable = el => el?.closest('input,textarea,[contenteditable],iframe');
        const keyTarget = (host, el) => el && !editable(el) && !el.closest('button,a[href]') &&
          (el === document.body || el === document.documentElement || host.contains(el));
        const canRelease = (id, token) => {
          const g = pressed.get(id), focus = document.activeElement;
          if (token !== stamp || !g || location.pathname !== g.path ||
              document.getElementById('gameVideo') !== g.host || !g.host.contains(g.el) ||
              !g.target.isConnected || editable(g.target) || editable(focus)) return false;
          const current = g.host.querySelector('video#WelinkGameVideo,canvas#WelinkGameVideo');
          if (current && current !== g.el) return false;
          return focus === g.focus || keyTarget(g.host, focus) || (id.startsWith('mouse:') && focus === g.target);
        };
        Object.defineProperty(window, '__okApReleaseState', {value:(id, token) => {
          if (token !== stamp) return 'replaced';
          if (receipts.has('up' + id)) return 'delivered';
          return canRelease(id, token) ? 'ready' : null;
        }});
        Object.defineProperty(window, '__okApReceived', {value:(action, id, token) => {
          if (token !== stamp) return null;
          return action === 'up' ? receipts.has('up' + id) : receipts.delete('down' + id);
        }});
        Object.defineProperty(window, '__okApArm', {value:(id, px, py) => {
          const s = surface();
          if (!s || window !== top) return null;
          const focus = document.activeElement;
          const x = s.x + s.width*px/1920, y = s.y + s.height*py/1080;
          const target = id === 'mouse' ? document.elementFromPoint(x,y) : focus;
          if (!target || editable(target) || !(id === 'mouse' ? s.host.contains(target) : keyTarget(s.host, target))) return null;
          grants.set(id, {el:s.el, host:s.host, focus, target, path:location.pathname});
          return [x,y,stamp];
        }});
        function guard(e) {
          if (!e.isTrusted || e.timeStamp < performance.now() + 3600000) return;
          const key = e instanceof KeyboardEvent;
          const id = key ? 'key:' + e.code : 'mouse:' + ['left','middle','right'][e.button];
          const up = ['keyup','mouseup','pointerup'].includes(e.type);
          const grant = up ? pressed.get(id) : grants.get(key ? id : 'mouse');
          let allowed;
          if (up) {
            allowed = canRelease(id, stamp) && (key ? keyTarget(grant.host, e.target) &&
              e.target === document.activeElement : e.composedPath().includes(grant.target));
          } else {
            const s = grant && surface();
            allowed = s && s.el === grant.el && e.composedPath().includes(grant.target) &&
              (key ? grant.focus === document.activeElement && keyTarget(s.host, e.target)
                   : grant.target === document.elementFromPoint(e.clientX,e.clientY));
          }
          if (allowed && Math.abs(performance.timeOrigin + e.timeStamp - stamp*1000) < 25) {
            if (e.type === 'keydown' || e.type === 'mousedown') {
              pressed.set(id, grant);
              receipts.delete('up' + id);
              receipts.add('down' + id);
            } else if (e.type === 'keyup' || e.type === 'mouseup') {
              pressed.delete(id);
              receipts.add('up' + id);
            }
            Object.defineProperty(e, 'timeStamp', {value:performance.now()});
            return;
          }
          e.preventDefault();
          e.stopImmediatePropagation();
        }
        for (const type of ['keydown','keypress','keyup','pointerdown','pointerup','pointermove',
             'pointerover','pointerout','pointerenter','pointerleave','mousedown','mouseup','mousemove',
             'mouseover','mouseout','mouseenter','mouseleave','wheel','click','auxclick','dblclick','contextmenu'])
          window.addEventListener(type, guard, {capture:true, passive:false});
      })()
      """;

    // The compositor can keep presenting an old <video> frame while the window
    // is minimized. Consume the decoded stream directly when WebView2 exposes it.
    const string CaptureFrame = """
        (s => {
          if (!s) return null;
          const track = s.el.srcObject?.getVideoTracks?.()[0];
          let reader = window.__okApStreamReader;
          if (reader && (reader.track !== track || reader.el !== s.el)) {
            reader.input.cancel().catch(() => {});
            reader.frame?.close();
            reader = window.__okApStreamReader = null;
          }
          if (track && !reader && typeof MediaStreamTrackProcessor === 'function') {
            const processor = new MediaStreamTrackProcessor({track, maxBufferSize:1});
            const state = {el:s.el, track, input:processor.readable.getReader(), frame:null, updated:0};
            reader = window.__okApStreamReader = state;
            (async () => {
              try {
                while (window.__okApStreamReader === state) {
                  const {done,value} = await state.input.read();
                  if (done) break;
                  if (window.__okApStreamReader !== state) { value.close(); break; }
                  state.frame?.close();
                  state.frame = value;
                  state.updated = performance.now();
                }
              } finally {
                state.frame?.close();
                state.frame = null;
                state.input.releaseLock();
              }
            })().catch(() => {});
          }
          if (reader && (!reader.frame || performance.now() - reader.updated > 650)) return null;
          const canvas = window.__okApFrame ??= document.createElement('canvas');
          if (canvas.width !== 1920) { canvas.width=1920; canvas.height=1080; }
          const sampled = performance.now();
          canvas.getContext('2d').drawImage(reader ? reader.frame : s.el,0,0,1920,1080);
          const jpeg = canvas.toDataURL('image/jpeg',.95).split(',')[1];
          if (reader) return performance.now() - reader.updated <= 650 ? jpeg : null;
          // A canvas has no frame-arrival event. A changed image proves a draw
          // occurred after the previous sample, even if polling was suspended.
          const prior = window.__okApSample;
          let updated = -Infinity;
          if (prior?.el === s.el && prior.track === track)
            updated = prior.jpeg === jpeg ? prior.updated : prior.sampled;
          window.__okApSample = {el:s.el, track, jpeg, sampled, updated};
          return performance.now() - updated <= 650 ? jpeg : null;
        })
        """;

    async Task<object?> HandleRequest(JsonElement request)
    {
        var op = request.GetProperty("op").GetString();
        if (op == "release") return await Release();
        if (op == "status")
            return await Evaluate("Boolean(" + Surface + ")");
        if (op == "capture_info")
            return await Evaluate("""
                (s => s && ({surface:s.el.tagName, track:!!s.el.srcObject?.getVideoTracks?.().length,
                  direct:!!window.__okApStreamReader?.frame, hidden:document.hidden,
                  ageMs:performance.now() - (window.__okApStreamReader?.updated || window.__okApSample?.updated)}))
                """ + "(" + Surface + ")");
        if (op == "resume")
            return await Evaluate("""
                (() => {
                  if (location.origin !== 'https://azurpromilia.manjuu.com' ||
                      location.pathname.replace(/\/$/, '') !== '/cloudgame') return false;
                  const button = [...document.querySelectorAll('button')].find(e =>
                    e.innerText.trim()==='继续游戏' && !e.disabled && e.offsetWidth);
                  if (button) button.click();
                  return !!button;
                })()
                """);
        if (op == "text")
        {
            var text = request.GetProperty("args").GetProperty("text").GetString();
            return await Evaluate("(s => !!s && s.host.contains(document.activeElement) && " +
                "document.execCommand('insertText',false," + JsonSerializer.Serialize(text) + "))(" + Surface + ")");
        }
        if (op == "frame")
        {
#if CLOUD_FIXTURE
            if (request.GetProperty("args").TryGetProperty("delayMs", out var delay)) await Task.Delay(delay.GetInt32());
#endif
            return await Evaluate(CaptureFrame + "(" + Surface + ")");
        }
        if (op != "key" && op != "mouse") throw new ArgumentException("未知云端操作");
        await inputGate.WaitAsync();
        try { return await SendInput(op == "key", request.GetProperty("args")); }
        finally { inputGate.Release(); }
    }

    async Task<bool> SendInput(bool key, JsonElement args)
    {
        var type = args.GetProperty("type").GetString();
        bool down = type == (key ? "keyDown" : "mousePressed");
        bool up = type == (key ? "keyUp" : "mouseReleased");
        if (!down && !up && (key || (type != "mouseMoved" && type != "mouseWheel"))) return false;
        string id = key ? "key:" + args.GetProperty("code").GetString()
                        : "mouse:" + (args.TryGetProperty("button", out var btn) ? btn.GetString() : "");
        if (up) return !held.TryGetValue(id, out var press) || await ReleaseHeld(id, press, args);
        var fields = args.Deserialize<Dictionary<string, object>>()!;
        int limit = fields.Remove("maxHoldMs") ? args.GetProperty("maxHoldMs").GetInt32() : 0;
        int x = key ? 0 : args.GetProperty("x").GetInt32(), y = key ? 0 : args.GetProperty("y").GetInt32();
        if (x < 0 || x >= 1920 || y < 0 || y >= 1080) return false;
        var point = await Evaluate($"window.__okApArm?.({JsonSerializer.Serialize(key ? id : "mouse")},{x},{y})");
        if (closing || point.ValueKind != JsonValueKind.Array) return false;
        double stamp = point[2].GetDouble();
        if (heldDocument != stamp)
        {
            held.Clear(); // These presses belonged to a different document.
            heldDocument = stamp;
        }
        if (key && down && !held.ContainsKey(id)) fields["autoRepeat"] = false;
#if CLOUD_FIXTURE
        if (id == "key:KeyB") await Evaluate("window.fixtureChangeFocus()");
#endif
        fields["timestamp"] = stamp;
        if (!key) { fields["x"] = point[0].GetDouble(); fields["y"] = point[1].GetDouble(); }
        string method = key ? "Input.dispatchKeyEvent" : "Input.dispatchMouseEvent";
        var sent = core.CallDevToolsProtocolMethodAsync(method, JsonSerializer.Serialize(fields));
        if (down)
        {
            var pressed = JsonSerializer.SerializeToElement(fields);
            bool alreadyHeld = held.TryGetValue(id, out var oldPress);
            held[id] = pressed; // Retain ownership if transport fails after dispatch.
            if (key && limit > 0) _ = ExpireKey(id, pressed, limit);
            await sent;
            var receipt = await Received("down", id, pressed);
            if (receipt == JsonValueKind.False)
            {
                if (alreadyHeld) held[id] = oldPress;
                else held.Remove(id); // The page never accepted this press.
            }
            return receipt == JsonValueKind.True;
        }
        else if (type == "mouseMoved")
        {
            foreach (string active in held.Keys.Where(k => k.StartsWith("mouse:")).ToArray())
            {
                var last = held[active].Deserialize<Dictionary<string, object>>()!;
                last["x"] = fields["x"]; last["y"] = fields["y"]; held[active] = JsonSerializer.SerializeToElement(last);
            }
        }
        await sent;
        return true;
    }

    async Task ExpireKey(string id, JsonElement pressed, int milliseconds)
    {
        await Task.Delay(milliseconds);
        await inputGate.WaitAsync();
        try {
            if (!closing && held.TryGetValue(id, out var current) && current.Equals(pressed))
                await ReleaseHeld(id, pressed);
        }
        catch (Exception) { if (!IsDisposed && !closing) Close(); }
        finally { inputGate.Release(); }
    }

    async Task<JsonValueKind> Received(string action, string id, JsonElement pressed) =>
        (await Evaluate($"window.__okApReceived?.('{action}',{JsonSerializer.Serialize(id)},{pressed.GetProperty("timestamp")})"))
            .ValueKind;

    async Task<bool> ReleaseHeld(string id, JsonElement pressed, JsonElement? args = null)
    {
        var state = await Evaluate($"window.__okApReleaseState?.({JsonSerializer.Serialize(id)},{pressed.GetProperty("timestamp")})");
        if (state.ValueKind != JsonValueKind.String) return false;
        if (state.GetString() is "delivered" or "replaced") return held.Remove(id);
#if CLOUD_FIXTURE
        if (id == "key:KeyV") await Evaluate("window.fixtureChangeFocusOnce()");
#endif
        var fields = pressed.Deserialize<Dictionary<string, object>>()!;
        bool key = id.StartsWith("key:");
        fields.Remove("autoRepeat");
        fields["type"] = key ? "keyUp" : "mouseReleased";
        fields["modifiers"] = args?.GetProperty("modifiers").GetInt32() ?? 0;
        if (!key) fields["buttons"] = args?.GetProperty("buttons").GetInt32() ?? 0;
        await core.CallDevToolsProtocolMethodAsync(key ? "Input.dispatchKeyEvent" : "Input.dispatchMouseEvent",
                                                   JsonSerializer.Serialize(fields));
        if (await Received("up", id, pressed) != JsonValueKind.True) return false;
        held.Remove(id);
        return true;
    }

    async Task<bool> Release()
    {
        await inputGate.WaitAsync();
        try {
            foreach (var id in held.Keys.ToArray()) await ReleaseHeld(id, held[id]);
            return held.Count == 0;
        }
        finally { inputGate.Release(); }
    }

    protected override async void OnShown(EventArgs e)
    {
        base.OnShown(e);
        try
        {
            view.Size = GameSize;
            var options = new CoreWebView2EnvironmentOptions(
                "--disable-backgrounding-occluded-windows --disable-renderer-backgrounding --disable-background-timer-throttling");
            options.ExclusiveUserDataFolderAccess = true;
            await view.EnsureCoreWebView2Async(await CoreWebView2Environment.CreateAsync(null, profile, options));
            core.Settings.AreHostObjectsAllowed = false; core.Settings.IsWebMessageEnabled = false;
            core.Settings.IsZoomControlEnabled = false;
            core.Settings.AreBrowserAcceleratorKeysEnabled = false;
            core.NewWindowRequested += (_, args) => {
                if (backgroundOnly || !args.IsUserInitiated) args.Handled = true;
            };
            await core.AddScriptToExecuteOnDocumentCreatedAsync(
                "Element.prototype.requestPointerLock=()=>Promise.reject(new DOMException('后台云游戏','NotAllowedError'));");
            await core.AddScriptToExecuteOnDocumentCreatedAsync(InputGuard.Replace("SURFACE", Surface));
            await core.CallDevToolsProtocolMethodAsync("Emulation.setFocusEmulationEnabled", "{\"enabled\":true}");
#if CLOUD_FIXTURE
            // 测试构建只访问本地固定页面，生产程序不含页面替换入口。
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
            core.WebResourceRequested += (_, ev) => {
                var path=Path.Combine(AppContext.BaseDirectory,"fixture.html");
                ev.Response=core.Environment.CreateWebResourceResponse(File.OpenRead(path),200,"OK","Content-Type: text/html; charset=utf-8");
            };
#endif
            core.Navigate(GameUrl);
            var build = typeof(GameWindow).Assembly.GetCustomAttributes<AssemblyMetadataAttribute>()
                                          .Single(a => a.Key == "CloudHostBuild").Value;
            await output.WriteLineAsync(JsonSerializer.Serialize(new { hwnd = Handle.ToInt64(), build }));
            var next = Task.Run(input.ReadLine);
            while (await next is string line)
            {
                next = Task.Run(input.ReadLine);
                try
                {
                    var request = JsonSerializer.Deserialize<JsonElement>(line);
                    if (request.GetProperty("op").GetString() == "close") break;
                    var work = HandleRequest(request);
                    if (await Task.WhenAny(work, next) == next && await next == null) break;
                    var value = await work;
                    await output.WriteLineAsync(JsonSerializer.Serialize(new { value }));
                }
                catch (Exception ex) { await output.WriteLineAsync(JsonSerializer.Serialize(new { error = ex.Message })); }
            }
        }
        catch (Exception ex)
        {
            try { await output.WriteLineAsync(JsonSerializer.Serialize(new { error = ex.Message })); } catch (IOException) { }
        }
        finally { if (!IsDisposed) Close(); }
    }

    [STAThread]
    static void Main(string[] args)
    {
        if (args.Length is < 1 or > 2 || (args.Length == 2 && args[1] != "--background")) return;
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();
        Application.Run(new GameWindow(Path.GetFullPath(args[0]), args.Length == 2));
    }
}
