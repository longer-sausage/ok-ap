(() => {
  function rectangle(el) {
    const video = el.tagName === 'VIDEO';
    const w = video ? el.videoWidth : el.width, h = video ? el.videoHeight : el.height;
    let {x,y,width,height} = el.getBoundingClientRect();
    if (getComputedStyle(el).objectFit === 'contain') {
      const aspect = w && h ? w/h : 16/9;
      const fitted = Math.min(width, height*aspect);
      x += (width-fitted)/2; y += (height-fitted/aspect)/2; width=fitted; height=fitted/aspect;
    }
    if (width < 16 || height < 9 || Math.abs(width/height - 16/9) > .025 ||
        x < -.5 || y < -.5 || x+width > innerWidth+.5 || y+height > innerHeight+.5) return null;
    return {x,y,width,height};
  }
  function surface() {
    if (window !== top || location.origin !== 'https://azurpromilia.manjuu.com' ||
        !/^\/cloudgame\/play\/?$/.test(location.pathname)) return null;
    const host = document.getElementById('gameVideo');
    const el = host?.querySelector('video#WelinkGameVideo,canvas#WelinkGameVideo');
    if (!el) return null;
    const video = el.tagName === 'VIDEO';
    if (video && (el.readyState < 2 || el.paused)) return null;
    const w = video ? el.videoWidth : el.width, h = video ? el.videoHeight : el.height;
    const rect = rectangle(el);
    if (!w || !h || Math.abs(w/h - 16/9) > .025 || !rect ||
        !host.contains(document.elementFromPoint(rect.x+rect.width/2, rect.y+rect.height/2))) return null;
    return {el,host,...rect};
  }
  const newStamp = () => {
    const [seconds, millis] = crypto.getRandomValues(new Uint32Array(2));
    return 4102444800 + seconds + millis % 1000 / 1000;
  };
  // Grants belong to a surface. An accepted press belongs to its document
  // until its matching release. Each dispatch has a distinct CDP timestamp.
  const documentStamp = newStamp();
  let stamp = documentStamp, sequence = stamp, lastSurface, focusLoan;
  const grants = new Map(), pressed = new Map();
  function currentSurface() {
    const s = surface();
    if (s) {
      if (lastSurface && (s.el !== lastSurface.el || s.host !== lastSurface.host)) {
        stamp = newStamp(); grants.clear();
      }
      lastSurface = s;
    }
    return s;
  }
  Object.defineProperty(window, '__okApSurface', {value:() => {
    const s = currentSurface();
    return s ? {...s, stamp} : null;
  }});
  Object.defineProperty(window, '__okApResume', {value:() => {
    if (window !== top || location.origin !== 'https://azurpromilia.manjuu.com' ||
        location.pathname.replace(/\/$/, '') !== '/cloudgame') return false;
    const button = [...document.querySelectorAll('button')].find(b =>
      b.innerText.trim() === '继续游戏' && !b.disabled && b.offsetWidth);
    if (button) button.click();
    return !!button;
  }});
  Object.defineProperty(window, '__okApText', {value:text => {
    const s = currentSurface();
    return !focusLoan && !!s && s.host.contains(document.activeElement) && document.execCommand('insertText', false, text);
  }});
  const editable = el => el?.closest('input,textarea,[contenteditable],iframe');
  const keyTarget = (host, el) => el && !editable(el) && !el.closest('button,a[href]') &&
    (el === document.body || el === document.documentElement || host.contains(el));
  const sameSurface = g => location.pathname === g.path && document.getElementById('gameVideo') === g.host &&
    g.host.querySelector('video#WelinkGameVideo,canvas#WelinkGameVideo') === g.el;
  const safeFocus = g => !editable(document.activeElement) && (document.activeElement === g.focus ||
    keyTarget(g.host, document.activeElement) || document.activeElement === g.target);
  function keyReleaseTarget(g, el, s) {
    if (!g.target.isConnected) return !!s && keyTarget(s.host,el);
    return keyTarget(g.host,g.target) &&
      (g.target === document.body || g.target === document.documentElement || document.getElementById('gameVideo') === g.host) &&
      keyTarget(g.host,el) && (el === g.target || sameSurface(g));
  }
  function restoreFocus(loan) {
    if (focusLoan !== loan) return;
    focusLoan = null;
    clearTimeout(loan.timer);
    if (document.activeElement !== loan.target) return;
    let doc = document;
    for (const el of loan.focusPath) {
      if (!el.isConnected || el.ownerDocument !== doc) break;
      el.focus({preventScroll:true});
      if (doc.activeElement !== el) break;
      doc = el.contentDocument;
    }
  }
  function focusForRelease(g, target, s) {
    const previous = document.activeElement;
    if (focusLoan || !previous || !target || !keyReleaseTarget(g,target,s)) return null;
    const focusPath = [previous];
    for (let el = previous; el.tagName === 'IFRAME' && el.contentDocument?.activeElement;) {
      el = el.contentDocument.activeElement;
      focusPath.push(el);
    }
    const loan = focusLoan = {focusPath,target};
    // Borrow focus only for a trusted CDP keyup on the authorized game target.
    // Never leave focus borrowed if dispatch stalls or the target changes.
    loan.timer = setTimeout(() => restoreFocus(loan), 300);
    if (target === document.body) previous.blur();
    else target.focus({preventScroll:true});
    if (document.activeElement === target) return loan;
    restoreFocus(loan);
    return null;
  }
  const dragTarget = (g, hit) => !!hit && g.host.contains(hit) && g.target.contains(hit) && !editable(hit);
  const liveDrag = g => g.stamp === stamp && sameSurface(g) && g.target.isConnected && g.host.contains(g.target);
  const blocksInput = g => g.releasing || (g.id.startsWith('mouse:') && !liveDrag(g));
  const project = (r, px, py) => [r.x+r.width*px/1920, r.y+r.height*py/1080];
  const atPoint = (r, g, e) => {
    if (!r) return false;
    const [x,y] = project(r,g.px,g.py);
    return Math.abs(e.clientX-x) <= 1 && Math.abs(e.clientY-y) <= 1;
  };
  const slot = (action, id) => action === 'up' ? 'up:'+id : id.startsWith('key:') ? id : 'mouse';
  const modifiers = (add, remove) => {
    let mask = 0;
    for (const id of [...pressed.keys(), add]) {
      if (!id || id === remove) continue;
      if (/^key:Control(Left|Right)$/.test(id)) mask |= 2;
      if (/^key:Alt(Left|Right)$/.test(id)) mask |= 1;
      if (/^key:Shift(Left|Right)$/.test(id)) mask |= 8;
    }
    return mask;
  };
  const buttons = (add, remove) => {
    let mask = 0;
    for (const [id,bit] of [['mouse:left',1],['mouse:right',2],['mouse:middle',4]])
      if (id !== remove && (id === add || pressed.has(id))) mask |= bit;
    return mask;
  };
  function arm(action, id, grant, x, y) {
    const token = ++sequence;
    const g = {...grant, stamp, token, action, id, result:null, notify:null};
    grants.set(slot(action,id), g);
    const add = action === 'down' ? id : null, remove = action === 'up' ? id : null;
    return {x,y,stamp,documentStamp,token,held:pressed.get(id)?.token,
            modifiers:modifiers(add,remove),buttons:buttons(add,remove)};
  }
  Object.defineProperty(window, '__okApArm', {value:(action, id, px, py, until) => {
    const s = currentSurface();
    if (!s || focusLoan) return null;
    const pending = [...pressed.values()].find(blocksInput);
    if (pending) return {stamp,documentStamp,pending:pending.id};
    const key = id.startsWith('key:'), focus = document.activeElement;
    const [x,y] = project(s,px,py);
    const target = key ? focus : document.elementFromPoint(x,y);
    if (!target || editable(target) || !(key ? keyTarget(s.host,target) : s.host.contains(target))) return null;
    if (action === 'move' && [...pressed.values()].some(g =>
        g.id.startsWith('mouse:') && (!safeFocus(g) || !dragTarget(g,target)))) return null;
    return arm(action,id,{el:s.el,host:s.host,focus,target,path:location.pathname,px,py,until},x,y);
  }});
  Object.defineProperty(window, '__okApMouseCurrent', {value:(id, doc, owner) => {
    currentSurface();
    const g = pressed.get(id) ?? grants.get(slot('down',id));
    return doc === documentStamp && g?.token === owner && liveDrag(g);
  }});
  Object.defineProperty(window, '__okApReleaseState', {value:(id, doc, owner, px, py, redirect) => {
    const s = currentSurface();
    if (doc !== documentStamp) return 'replaced';
    const pending = grants.get(slot('down',id));
    const g = pressed.get(id);
    if (pending?.id === id && pending.action === 'down' && (pending.token === owner || g?.token === owner))
      grants.delete(slot('down',id));
    if (!g || g.token !== owner) return 'unpressed';
    g.releasing = true;
    if (location.pathname !== g.path) return null;
    if (id.startsWith('key:')) {
      let loan;
      const fallback = !g.target.isConnected;
      if (!keyReleaseTarget(g,document.activeElement,s)) {
        const target = fallback ? [s?.el,s?.host].find(el => el && (el.tabIndex >= 0 || el.hasAttribute('tabindex'))) : g.target;
        if (!redirect || !(loan = focusForRelease(g,target,s))) return null;
      }
      return arm('up',id,{...g,owner,loan,keyTarget:document.activeElement,fallbackSurface:fallback ? s.el : null},0,0);
    }
    const replacement = g.stamp !== stamp || !sameSurface(g);
    if (replacement && !s) return null;
    const release = replacement ? {...g,el:s.el,host:s.host,target:s.el,releaseOnly:true} : g;
    if (!release.target.isConnected || !release.host.contains(release.target) || !safeFocus(release)) return null;
    const r = rectangle(release.el);
    if (!r || editable(release.target)) return null;
    // The last confirmed point may have been covered since the move. The
    // original down point is also safe if it still hits the original target.
    const points = [[px,py],[g.px,g.py]];
    if (replacement) points.push([960,540]);
    for (const [lx,ly] of points) {
      const [x,y] = project(r,lx,ly);
      const hit = document.elementFromPoint(x,y);
      if (dragTarget(release,hit) && (!replacement || hit === release.el))
        return arm('up',id,{...release,owner,px:lx,py:ly},x,y);
    }
    return null;
  }});
  Object.defineProperty(window, '__okApReceived', {value:async (action,id,token) => {
    const g = grants.get(slot(action,id));
    if (!g || g.token !== token || g.action !== action) return null;
    if (g.result === null) {
      await new Promise(resolve => {
        const timer = setTimeout(resolve, 450);
        g.notify = () => { clearTimeout(timer); resolve(); };
      });
    }
    if (g.result === null && grants.get(slot(action,id)) === g) grants.delete(slot(action,id));
    return g.result;
  }});
  const primary = {down:['keydown','mousedown'],up:['keyup','mouseup'],move:['mousemove'],wheel:['wheel']};
  function confirmAtTarget(g, event) {
    // A capture listener between the window and the game can still stop this release.
    const target = event.target;
    const received = e => {
      if (e !== event || pressed.get(g.id)?.token !== g.owner) return;
      pressed.delete(g.id);
      g.result = true;
      g.notify?.();
    };
    target.addEventListener(event.type,received,true);
    setTimeout(() => target.removeEventListener(event.type,received,true), 0);
  }
  function guard(e) {
    if (!e.isTrusted || e.timeStamp < performance.now()+3600000) return;
    const eventTime = performance.timeOrigin+e.timeStamp;
    const s = currentSurface();
    const g = [...grants.values()].find(v => Math.abs(eventTime-v.token*1000)<25);
    const key = e instanceof KeyboardEvent;
    let allowed = false;
    if (g) {
      if (g.action === 'up') {
        allowed = location.pathname === g.path && (key ?
          g.id === 'key:'+e.code && keyReleaseTarget(g,e.target,s) && e.target === g.keyTarget && e.target === document.activeElement &&
          (!g.fallbackSurface || (s?.el === g.fallbackSurface && stamp === g.stamp)) && (!g.loan || g.loan === focusLoan) :
          sameSurface(g) && safeFocus(g) && atPoint(rectangle(g.el),g,e) && dragTarget(g,document.elementFromPoint(e.clientX,e.clientY)) &&
          (!g.releaseOnly || (s?.el === g.el && e.target === s.el && ['pointerup','mouseup'].includes(e.type))) &&
          e.composedPath().includes(g.target));
        if (primary.up.includes(e.type) || e.type === 'pointerup') allowed &&= pressed.get(g.id)?.token === g.owner;
      } else {
        allowed = !focusLoan && ![...pressed.values()].some(blocksInput) && s?.el === g.el && e.composedPath().includes(g.target) && (key ?
          g.id === 'key:'+e.code && g.focus === document.activeElement && keyTarget(s.host,e.target) :
          atPoint(s,g,e) && g.target === document.elementFromPoint(e.clientX,e.clientY));
        if (allowed && g.action === 'move') allowed = [...pressed.values()].every(p =>
          !p.id.startsWith('mouse:') || (safeFocus(p) && dragTarget(p,e.target)));
      }
      const mask = (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.shiftKey ? 8 : 0);
      const add = g.action === 'down' ? g.id : null, remove = g.action === 'up' ? g.id : null;
      if (g.action === 'down' && g.until != null && Date.now() >= g.until) allowed = false;
      allowed &&= mask === modifiers(add,remove);
      if (!key && (g.action === 'down' || g.action === 'up') && /(?:down|up)$/.test(e.type))
        allowed &&= g.id === 'mouse:' + ['left','middle','right'][e.button];
      if (!key && primary[g.action].includes(e.type)) allowed &&= e.buttons === buttons(add,remove);
      if (allowed && g.action === 'down' && e.type === 'pointerdown' && !pressed.has(g.id)) pressed.set(g.id,g);
      if (primary[g.action].includes(e.type)) {
        if (allowed && g.action === 'down' && !pressed.has(g.id)) pressed.set(g.id,g);
        if (allowed && g.action === 'up') confirmAtTarget(g,e);
        else {
          g.result = !!allowed;
          g.notify?.();
        }
        if (g.loan) setTimeout(() => restoreFocus(g.loan), 0);
      }
    }
    if (allowed) {
      Object.defineProperty(e,'timeStamp',{value:performance.now()});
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
