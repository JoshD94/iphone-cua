import asyncio
import logging
import time

log = logging.getLogger("iphone_cua.web")
SAFARI = "com.apple.mobilesafari"
START_TIMEOUT_S = 45.0
CALL_TIMEOUT_S = 60.0

JS_SNAPSHOT = r"""
const max = arguments[0] || 80;
const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
const field = e => e.tagName === 'INPUT' || e.tagName === 'TEXTAREA';
const lab = e => (e.getAttribute('aria-label') || e.innerText || (field(e) ? '' : e.value) || e.placeholder || e.title || e.name || e.alt || '').trim().replace(/\s+/g, ' ').slice(0, 80);
const sel = 'a[href],button,input:not([type=hidden]),select,textarea,[role=button],[role=link],[role=tab],[role=checkbox],[role=menuitem],[contenteditable=true],summary';
const out = [];
let n = 0;
for (const e of document.querySelectorAll(sel)) {
  if (!vis(e)) continue;
  n += 1;
  e.setAttribute('data-cua', 'w' + n);
  if (out.length >= max) continue;
  const t = e.tagName.toLowerCase();
  const kind = t === 'a' ? 'link' : t === 'input' ? (e.type || 'text') : (e.getAttribute('role') || t);
  let line = 'w' + n + ' ' + kind + ' "' + lab(e) + '"';
  if ((t === 'input' || t === 'textarea') && e.value && e.type !== 'password') line += ' =' + JSON.stringify(e.value.slice(0, 40));
  if (e.type === 'checkbox' || e.type === 'radio') line += e.checked ? ' checked' : ' unchecked';
  out.push(line);
}
return [document.title, location.href, n, out];
"""

JS_FIND = r"""
const q = arguments[0];
let e = null;
if (/^w\d+$/.test(q)) e = document.querySelector('[data-cua="' + q + '"]');
if (!e) { try { e = document.querySelector(q); } catch (err) {} }
if (!e) {
  const want = q.toLowerCase();
  const fieldsOnly = arguments[3];
  const fillable = x => x.isContentEditable || ['TEXTAREA', 'SELECT'].includes(x.tagName) ||
    (x.tagName === 'INPUT' && !['button', 'submit', 'reset', 'checkbox', 'radio', 'image', 'hidden'].includes(x.type));
  const cands = [...document.querySelectorAll('a,button,input,select,textarea,label,[role],summary,[contenteditable=true]')]
    .map(x => x.tagName === 'LABEL' && x.control ? x.control : x).filter(x => !fieldsOnly || fillable(x));
  const labs = x => [x.getAttribute('aria-label'), x.innerText, x.placeholder, x.title, x.name, x.id, x.value, x.labels && x.labels[0] && x.labels[0].innerText]
    .filter(Boolean).map(v => String(v).trim().toLowerCase());
  e = cands.find(x => labs(x).includes(want)) || cands.find(x => labs(x).some(v => v.includes(want)));
}
return e;
"""

JS_CLICK = "const e = (function(){" + JS_FIND + "}).apply(null, arguments);" + r"""
if (!e) return 'not found';
e.scrollIntoView({block: 'center'});
e.click();
return 'ok';
"""

JS_FILL = "const e = (function(){" + JS_FIND + "}).apply(null, arguments);" + r"""
if (!e) return 'not found';
e.focus();
const proto = e.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
const setter = Object.getOwnPropertyDescriptor(proto, 'value');
if (setter && setter.set && (e.tagName === 'INPUT' || e.tagName === 'TEXTAREA')) setter.set.call(e, arguments[1]);
else if (e.isContentEditable) e.textContent = arguments[1];
else e.value = arguments[1];
e.dispatchEvent(new Event('input', {bubbles: true}));
e.dispatchEvent(new Event('change', {bubbles: true}));
if (arguments[2]) { const f = e.form; if (f) { f.requestSubmit ? f.requestSubmit() : f.submit(); } }
return e.value !== undefined ? e.value : e.textContent;
"""

JS_READ = r"""
const from = arguments[0] || 0;
const root = document.querySelector('main, article, [role=main]') || document.body;
const t = root.innerText.replace(/\n{3,}/g, '\n\n');
return [document.title, location.href, t.length, t.slice(from, from + 6000)];
"""

JS_TEXT_PRESENT = "return document.body.innerText.toLowerCase().includes(arguments[0].toLowerCase());"


class Web:
    def __init__(self, connect, release=None, check=None):
        self.connect = connect
        self.check = check or (lambda: None)
        self.release = release
        self.svc = None
        self.session = None
        self.timings = {}

    async def ensure(self):
        self.check()
        if self.session is not None:
            return self.session
        from pymobiledevice3.services.webinspector import WebinspectorService
        t0 = time.time()
        rsd = await self.connect()
        self.check()
        try:
            async with asyncio.timeout(START_TIMEOUT_S):
                self.svc = svc = WebinspectorService(lockdown=rsd)
                await svc.connect()
                self.check()
                app = await svc.open_app(SAFARI, timeout=8)
                self.check()
                self.session = session = await svc.automation_session(app)
                await session.start_session()
                self.check()
        except BaseException:
            await self.close()
            raise
        self.timings["session_start_s"] = round(time.time() - t0, 2)
        return session

    async def close(self):
        s, svc = self.session, self.svc
        self.session = self.svc = None
        if s is not None:
            try:
                await asyncio.wait_for(s.stop_session(), 5)
            except Exception as e:
                log.info("web session stop: %r", e)
            if self.release is not None:
                try:
                    await asyncio.wait_for(self.release(SAFARI), 10)
                except Exception as e:
                    log.info("safari release: %r", e)
        if svc is not None:
            try:
                await asyncio.wait_for(svc.close(), 5)
            except Exception:
                pass

    async def js(self, script, *args):
        s = await self.ensure()
        return await asyncio.wait_for(s.execute_script(script, list(args)), CALL_TIMEOUT_S)

    async def goto(self, url):
        s = await self.ensure()
        async with asyncio.timeout(CALL_TIMEOUT_S):
            await s.navigate_broswing_context(url)
            await s.wait_for_navigation_to_complete()
        return await self.snapshot()

    async def snapshot(self, max_items=80):
        title, url, n, lines = await self.js(JS_SNAPSHOT, max_items)
        more = f" (+{n - len(lines)} more)" if n > len(lines) else ""
        return f"page \"{title}\" {url} · {n} controls{more}\n" + "\n".join(lines)

    async def wait_text(self, text, timeout=8.0, gone=False):
        end = time.time() + timeout
        while True:
            present = await self.js(JS_TEXT_PRESENT, text)
            if present != gone:
                return True
            if time.time() > end:
                raise TimeoutError(f"{'still showing' if gone else 'never saw'} {text!r} on the page after {timeout}s")
            await asyncio.sleep(0.15)

    async def run(self, step):
        if "goto" in step:
            return await self.goto(step["goto"])
        if "click" in step:
            r = await self.js(JS_CLICK, step["click"])
            if r != "ok":
                raise LookupError(f"web click: {step['click']!r} {r}")
            if step.get("expect"):
                await self.wait_text(step["expect"], float(step.get("timeout", 8)))
            return None
        if "fill" in step:
            r = await self.js(JS_FILL, step["fill"], step.get("text", ""), bool(step.get("submit")), True)
            if r == "not found":
                raise LookupError(f"web fill: {step['fill']!r} not found")
            return None
        if "read" in step:
            title, url, n, text = await self.js(JS_READ, int(step.get("from", 0)))
            return f"{title} ({url}) {n} chars\n{text}"
        if "eval" in step:
            return await self.js(step["eval"], *step.get("args", []))
        if "wait_for" in step:
            await self.wait_text(step["wait_for"], float(step.get("timeout", 8)))
            return None
        if "wait_gone" in step:
            await self.wait_text(step["wait_gone"], float(step.get("timeout", 8)), gone=True)
            return None
        if "assert" in step:
            if not await self.js(JS_TEXT_PRESENT, step["assert"]):
                raise AssertionError(f"page has no {step['assert']!r}")
            return None
        if "snapshot" in step:
            return await self.snapshot(int(step.get("max", 80)))
        if "back" in step:
            s = await self.ensure()
            async with asyncio.timeout(CALL_TIMEOUT_S):
                await s.go_back_in_browsing_context()
                await s.wait_for_navigation_to_complete()
            return None
        if "close" in step:
            await self.close()
            return None
        raise ValueError(f"unknown web step {step}")
