"""Offline playback glue shared by the standalone asset and the frame worker.

Windows adaptation of DogSC's HTMLMotionPage, HTMLMotion and DogSCMotion
contracts. The helper itself is read from the original app's Resources.
"""
from .elements import APPLY

# Keep this before any author-controlled HTML. Even a source without a <head>
# must have its restrictions applied before the browser sees its first element.
CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data:; font-src data:; media-src 'none'; object-src 'none'; "
    "connect-src 'none'; frame-src 'none'; worker-src 'none'; base-uri 'none'; "
    "form-action 'none'; manifest-src 'none'"
)
POLICY_TAG = '<meta id="dogsc-policy" http-equiv="Content-Security-Policy" content="' + CSP + '">'

# Installed at DocumentCreation in the isolated rendering process. The HTML
# never sees a Qt object, a path, an output filename, or a network bridge.
CONTROLLED = r"""
(() => {
  Object.defineProperty(window,'__dogscTimelineControlled',{value:true});
  for (const key of ['RTCPeerConnection','webkitRTCPeerConnection','RTCDataChannel',
      'WebTransport','WebSocket','EventSource','Worker','SharedWorker','open',
      'showOpenFilePicker','showSaveFilePicker','showDirectoryPicker','print']) {
    Object.defineProperty(window, key, {value:undefined, configurable:false});
  }
  window.__dogscPageError = '';
  addEventListener('error', () => { window.__dogscPageError = 'script'; });
  addEventListener('unhandledrejection', () => { window.__dogscPageError = 'script'; });
})();
"""

PLAYER = r"""
<script id="dogsc-browser-preview">
(() => {
  const read = (key) => JSON.parse(document.getElementById(key)?.textContent || '{}');
  function splitText() {
    if (!document.getElementById('dogsc-split-style')) {
      const s = document.createElement('style');
      s.id = 'dogsc-split-style';
      s.textContent = ':where(span).dogsc-unit {padding:.4em;margin:-.4em}' +
        ':where([data-split]>span.dogsc-unit) {display:inline-block}';
      document.head.prepend(s);
    }
    const chars = new Intl.Segmenter(undefined, {granularity:'grapheme'});
    for (const el of document.querySelectorAll('[data-split]')) {
      if (el.hasAttribute('data-split-done')) continue;
      const text = el.textContent;
      const parts = el.dataset.split === 'words' ? text.split(/(\s+)/) :
          Array.from(chars.segment(text), part => part.segment);
      const length = parts.filter(x => x.trim()).length;
      const svg = el.namespaceURI === 'http://www.w3.org/2000/svg';
      el.replaceChildren();
      let i = 0;
      for (const part of parts) {
        if (!part.trim()) { el.append(part); continue; }
        const unit = svg ? document.createElementNS(el.namespaceURI,'tspan') : document.createElement('span');
        unit.setAttribute('class','dogsc-unit');
        unit.textContent = part;
        unit.style.setProperty('--i',i++);
        unit.style.setProperty('--n',length);
        el.append(unit);
      }
      el.dataset.splitDone = '';
    }
  }
""" + APPLY + r"""
  async function prepare() {
    const fields = Object.fromEntries(Object.entries(read('dogsc-params')).map(([k,v])=>[k,String(v)]));
    const s = document.createElement('style');
    document.head.appendChild(s);
    s.sheet.insertRule('*, *::before, *::after, :root {}',0);
    const decl = s.sheet.cssRules[0].style;
    for (const [key,value] of Object.entries(fields)) {
      decl.setProperty('--'+key,value,'important');
      document.documentElement.style.setProperty('--'+key,value);
    }
    for (const el of document.querySelectorAll('[data-param]')) {
      const key = el.dataset.param;
      if (Object.hasOwn(fields,key)) {
        el.textContent = fields[key];
        el.removeAttribute('data-split-done');
      }
    }
    splitText();
    await window.dogsc?.params?.(fields);
    elementEdits(read('dogsc-element-edits'));
    splitText();
    document.body.getBoundingClientRect();
    await Promise.all([document.fonts.ready,...Array.from(document.images, i=>i.decode())]);
  }
  let ready;
  async function seek(t) {
    await (ready ??= prepare());
    await window.dogsc?.seek?.(t);
    for (const a of document.getAnimations()) {
      a.pause();
      a.currentTime=t*1000;
    }
    window.__dogscElementEdits?.finish?.();
    document.body.getBoundingClientRect();
    await document.fonts.ready;
  }
  if (window.__dogscTimelineControlled) {
    window.__dogscDraw = async (t) => {
      window.__dogscDrawState = 'pending';
      try {
        await seek(t);
        await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
        window.__dogscDrawState = window.__dogscPageError || 'ready';
      } catch { window.__dogscDrawState='seek'; }
    };
  } else {
    const duration = Number(document.querySelector('meta[name="dogsc-duration"]')?.content) || 3;
    let start;
    async function frame(now) {
      start ??= now;
      await seek(((now-start)/1000)%duration);
      requestAnimationFrame(frame);
    }
    addEventListener('load',()=>requestAnimationFrame(frame),{once:true});
  }
})();
</script>""".strip()
