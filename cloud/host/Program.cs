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
                try { await Release(); } finally { view.Dispose(); }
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

    // The compositor can keep presenting an old <video> frame while the window
    // is minimized. Consume the decoded stream directly when WebView2 exposes it.
    const string CaptureFrame = """
        (s => {
          if (!s) return null;
          const track = s.el.srcObject?.getVideoTracks?.()[0];
          let reader = window.__okApStreamReader;
          if (reader && reader.track !== track) {
            reader.input.cancel().catch(() => {});
            reader.frame?.close();
            reader = window.__okApStreamReader = null;
          }
          if (track && !reader && typeof MediaStreamTrackProcessor === 'function') {
            const processor = new MediaStreamTrackProcessor({track, maxBufferSize:1});
            const state = {track, input:processor.readable.getReader(), frame:null, updated:0};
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
          canvas.getContext('2d').drawImage(reader ? reader.frame : s.el,0,0,1920,1080);
          return canvas.toDataURL('image/jpeg',.95).split(',')[1];
        })
        """;

    async Task<object?> HandleRequest(JsonElement request)
    {
        var op = request.GetProperty("op").GetString();
        if (op == "release") { await Release(); return true; }
        if (op == "status")
            return await Evaluate("Boolean(" + Surface + ")");
        if (op == "capture_info")
            return await Evaluate("""
                (s => s && ({surface:s.el.tagName, track:!!s.el.srcObject?.getVideoTracks?.().length,
                  direct:!!window.__okApStreamReader?.frame, hidden:document.hidden,
                  ageMs:window.__okApStreamReader?.updated ? performance.now()-window.__okApStreamReader.updated : null}))
                """ + "(" + Surface + ")");
        if (op == "enter")
            return await Evaluate("""
                (() => {
                  if (location.origin !== 'https://azurpromilia.manjuu.com' ||
                      location.pathname.replace(/\/$/, '') !== '/cloudgame') return false;
                  const button = [...document.querySelectorAll('button')].find(e =>
                    ['开始游戏','继续游戏'].includes(e.innerText.trim()) && !e.disabled && e.offsetWidth);
                  if (button) button.click();
                  return !!button;
                })()
                """);
        if (op == "leave")
            return await Evaluate("""
                (() => {
                  if (location.origin !== 'https://azurpromilia.manjuu.com' ||
                      !/^\/cloudgame\/play\/?$/.test(location.pathname)) return false;
                  const visible = selector => [...document.querySelectorAll(selector)].filter(e => e.offsetWidth);
                  const prompt = visible('div[class*="_desc_"]').find(e => e.textContent.trim()==='结束串流并退出云游戏');
                  const confirm = prompt?.parentElement?.querySelector('button[class*="_confirmBtn_"]');
                  if (confirm?.innerText.trim()==='确认') { confirm.click(); return true; }
                  const exit = visible('button').find(e=>e.innerText.trim()==='退出游戏');
                  if (exit) { exit.click(); return false; }
                  visible('div[class*="_ball_"]')[0]?.click();
                  return false;
                })()
                """);
        if (op == "text")
        {
            if ((await Evaluate("Boolean(" + Surface + ")")).ValueKind != JsonValueKind.True) return false;
            await core.CallDevToolsProtocolMethodAsync("Input.insertText", request.GetProperty("args").GetRawText());
            return true;
        }
        if (op == "frame")
            return await Evaluate(CaptureFrame + "(" + Surface + ")");
        if (op != "key" && op != "mouse") throw new ArgumentException("未知云端操作");
        var args = request.GetProperty("args");
        var type = args.GetProperty("type").GetString();
        bool key = op == "key";
        bool down = type == (key ? "keyDown" : "mousePressed");
        bool up = type == (key ? "keyUp" : "mouseReleased");
        if (!down && !up && (key || (type != "mouseMoved" && type != "mouseWheel"))) return false;
        string id = key ? "key:" + args.GetProperty("code").GetString()
                        : "mouse:" + (args.TryGetProperty("button", out var btn) ? btn.GetString() : "");
        // 即使页面离开串流，也只松开本宿主实际按下的键；新输入每次核对官网画面。
        if (up && !held.ContainsKey(id)) return true;
        var fields = args.Deserialize<Dictionary<string, object>>()!;
        if (!up)
        {
            string check = key ? "(s => s && !document.activeElement?.matches('input,textarea,[contenteditable=true]') ? true : null)"
                               : """
                                 (s => {
                                   if (!s) return null;
                                   const x=s.x+s.width*PX/1920,y=s.y+s.height*PY/1080;
                                   return s.host.contains(document.elementFromPoint(x,y)) ? [x,y] : null;
                                 })
                                 """;
            if (!key)
            {
                int x = args.GetProperty("x").GetInt32(), y = args.GetProperty("y").GetInt32();
                if (x < 0 || x >= 1920 || y < 0 || y >= 1080) return false;
                check = check.Replace("PX", x.ToString()).Replace("PY", y.ToString());
            }
            var point = await Evaluate(check + "(" + Surface + ")");
            if (point.ValueKind == JsonValueKind.Null) return false;
            if (!key) { fields["x"] = point[0].GetDouble(); fields["y"] = point[1].GetDouble(); }
        }
        else if (!key)
        {
            fields["x"] = held[id].GetProperty("x"); fields["y"] = held[id].GetProperty("y");
        }
        string method = key ? "Input.dispatchKeyEvent" : "Input.dispatchMouseEvent";
        await core.CallDevToolsProtocolMethodAsync(method, JsonSerializer.Serialize(fields));
        if (down) held[id] = JsonSerializer.SerializeToElement(fields);
        else if (up) held.Remove(id);
        else if (type == "mouseMoved")
        {
            foreach (string active in held.Keys.Where(k => k.StartsWith("mouse:")).ToArray())
            {
                var last = held[active].Deserialize<Dictionary<string, object>>()!;
                last["x"] = fields["x"]; last["y"] = fields["y"]; held[active] = JsonSerializer.SerializeToElement(last);
            }
        }
        return true;
    }

    async Task Release()
    {
        foreach (var pair in held.ToArray())
        {
            bool key = pair.Key.StartsWith("key:");
            var fields = pair.Value.Deserialize<Dictionary<string, object>>()!;
            fields["type"] = key ? "keyUp" : "mouseReleased"; fields["modifiers"] = 0;
            if (!key) fields["buttons"] = 0;
            await core.CallDevToolsProtocolMethodAsync(key ? "Input.dispatchKeyEvent" : "Input.dispatchMouseEvent",
                                                       JsonSerializer.Serialize(fields));
            held.Remove(pair.Key);
        }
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
            await output.WriteLineAsync(JsonSerializer.Serialize(new { hwnd = Handle.ToInt64() }));
            while (await Task.Run(input.ReadLine) is string line)
            {
                try
                {
                    var request = JsonSerializer.Deserialize<JsonElement>(line);
                    if (request.GetProperty("op").GetString() == "close") break;
                    var value = await HandleRequest(request);
                    await output.WriteLineAsync(JsonSerializer.Serialize(new { value }));
                }
                catch (Exception ex) { await output.WriteLineAsync(JsonSerializer.Serialize(new { error = ex.Message })); }
            }
            await Release();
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
