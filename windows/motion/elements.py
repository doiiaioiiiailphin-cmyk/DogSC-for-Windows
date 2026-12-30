"""HTMLMotion.swift element identities, drawing styles and post-seek inspection.

The renderer and the isolated inspection world share the same key algorithm.
Neither IPC nor a host object is ever exposed to the authored page.
"""

KEYS = r"""
  function keyOf(el) {
    if (el.id) return '#' + el.id;
    if (el.dataset.param) return 'param:' + el.dataset.param;
    if (el.dataset.name) return 'name:' + el.dataset.name;
    const parts = [];
    for (let n = el; n && n !== document.body; n = n.parentElement)
      parts.unshift(Array.prototype.indexOf.call(n.parentElement.children, n));
    return 'path:' + parts.join('.');
  }
  const ownsText = el => [...el.childNodes].some(n => n.nodeType === 3 && n.nodeValue.trim())
                     || el.querySelector(':scope > .dogsc-unit');
  const full = r => r.width >= innerWidth * .95 && r.height >= innerHeight * .95;
  const painted = c => (c.backgroundColor && c.backgroundColor !== 'rgba(0, 0, 0, 0)'
                          && c.backgroundColor !== 'transparent')
                      || (c.backgroundImage || 'none') !== 'none';
  function backdrop() {
    for (const node of [document.body, ...document.body.querySelectorAll(':scope > *, :scope > * > *')])
      if (full(node.getBoundingClientRect()) && painted(getComputedStyle(node))) return node;
    return document.body;
  }
  function elements() {
    const nodes = [];
    for (const el of document.body.querySelectorAll('*')) {
      if (el.closest('.dogsc-unit,[data-dogsc-bglayer]') ||
          ['SCRIPT','STYLE','META','BR','TEMPLATE','LINK','NOSCRIPT'].includes(el.tagName)) continue;
      const tag = el.tagName.toLowerCase();
      if (tag !== 'svg' && el.closest('svg')) continue;
      const cs = getComputedStyle(el);
      if (cs.display === 'none') continue;
      const named = el.id || el.dataset.param || el.dataset.name;
      const text = ownsText(el);
      if (full(el.getBoundingClientRect()) && !text) continue;
      const picture = ['svg','img','canvas','video'].includes(tag);
      const border = ['Top','Right','Bottom','Left'].some(k =>
        parseFloat(cs['border'+k+'Width']) > 0 && cs['border'+k+'Style'] !== 'none'
        && cs['border'+k+'Color'] !== 'rgba(0, 0, 0, 0)');
      if (named || text || picture || (el.children.length <= 1 &&
          (border || painted(cs) || (cs.boxShadow && cs.boxShadow !== 'none')))) nodes.push(el);
    }
    return nodes;
  }
"""

APPLY = (
    KEYS
    + r"""
  function elementEdits(edits) {
    const labels = [], fades = [];
    const set = (el, key, val) => el.style.setProperty(key, String(val), 'important');
    const embedded = value => typeof value === 'string' && /^data:image\/[\w.+-]+;base64,[\da-z+/=\s]+$/i.test(value);
    const bg = edits.background;
    if (bg) {
      const el = backdrop();
      if (bg.hidden) set(el,'background','transparent');
      else {
        if (bg.fill) {
          set(el,'background-color',bg.fill);
          set(el,'background-image','none');
        }
        if (embedded(bg.image)) {
          const layer = document.createElement('div');
          layer.dataset.dogscBglayer = '';
          layer.style.cssText = 'inset:0;z-index:-1;pointer-events:none;background:center/cover no-repeat';
          layer.style.position = el === document.body ? 'fixed' : 'absolute';
          layer.style.backgroundImage = 'url("' + bg.image + '")';
          set(el,'isolation','isolate');
          if (el !== document.body && getComputedStyle(el).position === 'static') set(el,'position','relative');
          for (const node of el.children) {
            if (full(node.getBoundingClientRect()) &&
                (node.tagName === 'CANVAS' || getComputedStyle(node).backgroundImage !== 'none'))
              set(node,'visibility','hidden');
          }
          el.append(layer);
        }
      }
    }
    if (!Object.keys(edits).length) return;
    for (const el of elements()) {
      const key = keyOf(el);
      if (!Object.hasOwn(edits,key)) continue;
      const e = edits[key], svg = el.tagName.toLowerCase() === 'svg';
      if (!e || typeof e !== 'object') continue;
      if (typeof e.text === 'string' && [...el.children].every(n => n.classList.contains('dogsc-unit'))) {
        el.textContent = e.text;
        labels.push([el,e.text]);
        el.removeAttribute('data-split-done');
      }
      if (e.color) set(el,'color',e.color);
      if (e.fontFamily || e.fontWeight) {
        for (const node of [el, ...el.querySelectorAll('*')]) {
          if (node !== el && !ownsText(node)) continue;
          if (e.fontFamily) set(node,'font-family',JSON.stringify(e.fontFamily)+',sans-serif');
          if (e.fontWeight) set(node,'font-weight',e.fontWeight);
        }
      }
      if (e.fill) {
        const cs = getComputedStyle(el);
        const edge = !painted(cs) && parseFloat(cs.borderTopWidth)+parseFloat(cs.borderLeftWidth) > 0;
        set(el,svg?'fill':edge?'border-color':'background-color',e.fill);
      }
      if (e.radius != null) set(el,'border-radius',e.radius+'px');
      if (e.strokeColor || e.strokeWidth != null) {
        const width = e.strokeWidth ?? 2, color = e.strokeColor || 'currentColor';
        if (svg) {
          set(el,'stroke',color);
          set(el,'stroke-width',width);
        } else {
          set(el,'outline',width>0 ? width+'px solid '+color : 'none');
          set(el,'outline-offset',(-width)+'px');
        }
      }
      if (e.dx || e.dy) set(el,'translate',(e.dx||0)+'px '+(e.dy||0)+'px');
      if (e.rotation) set(el,'rotate',e.rotation+'deg');
      if (e.scale != null && e.scale !== 1) set(el,'scale',e.scale);
      if (e.opacity != null && e.opacity !== 1) {
        fades.push([el,e.opacity]);
        set(el,'opacity',e.opacity);
      }
      if (e.hidden) set(el,'visibility','hidden');
      if (embedded(e.image)) {
        if (el.tagName === 'IMG') el.src=e.image;
        else set(el,'background-image','url("'+e.image+'")');
      }
    }
    // Scripts frequently replace textContent and opacity from dogsc.seek().
    // Apply only authored overrides after each seek, preserving the animation.
    window.__dogscElementEdits = { finish() {
      for (const [el,text] of labels)
        if (!el.childElementCount && el.textContent !== text) el.textContent=text;
      for (const [el,factor] of fades) {
        if (el.style.getPropertyPriority('opacity') !== 'important')
          set(el,'opacity', Number(getComputedStyle(el).opacity) * factor);
      }
    }};
  }
"""
)

# Read in ApplicationWorld, with pristine JS built-ins. Bound the reply even
# for large pages and omit oversized text rather than allowing a truncated edit.
MEASURE = (
    "(() => {"
    + KEYS
    + r"""
  const hex = (color, background=false) => {
    const m = (color || '').match(/\d+(\.\d+)?/g);
    if (!m || m.length < 3 || (!background && m.length > 3 && +m[3] === 0)) return null;
    return '#' + m.slice(0,3).map(v => Math.min(255,Math.round(+v)).toString(16).padStart(2,'0')).join('').toUpperCase();
  };
  const background = backdrop();
  const found = [{key:'background',name:'背景',kind:'background',text:null,
    x:0,y:0,w:innerWidth,h:innerHeight,fill:hex(getComputedStyle(background).backgroundColor,true)}];
  let budget = 1024*1024;
  for (const el of elements()) {
    if (found.length > 1024 || budget <= 0) break;
    const key = keyOf(el), r = el.getBoundingClientRect();
    if (key.length > 1024 || r.width < 1 || r.height < 1 || (r.width <= 2 && r.height <= 2)) continue;
    const cs=getComputedStyle(el), tag=el.tagName.toLowerCase();
    const value = ownsText(el) && [...el.children].every(n => n.classList.contains('dogsc-unit')) ? el.textContent : null;
    const text = value && value.length <= 32767 ? value : null;
    const image = tag === 'img' || (cs.backgroundImage || '').includes('url(');
    const kind = image ? 'image' : text ? 'text' : tag === 'svg' ? 'shape' : 'box';
    const radius = (parseFloat(cs.borderTopLeftRadius) || 0) *
        (cs.borderTopLeftRadius.includes('%') ? Math.min(r.width,r.height)/100 : 1);
    const round = radius >= Math.min(r.width,r.height)/2 - 1;
    const ring = !hex(cs.backgroundColor) && parseFloat(cs.borderTopWidth)>0;
    const title = image ? '图片' : tag === 'svg' ? '图形' : Math.min(r.width,r.height)<=8 ? '线条'
        : round && ring ? '圆环' : round ? r.width<60 ? '圆点':'圆形' : '色块';
    const caption = el.dataset.name || el.dataset.param || (el.id && !/^[a-z]{1,3}\d*$/i.test(el.id) && el.id)
        || (text ? Array.from(text.trim()).slice(0,18).join('') : null);
    const name = caption || title;
    let visible = cs.visibility === 'visible';
    for (let p=el; visible && p; p=p.parentElement) visible=getComputedStyle(p).opacity!=='0';
    const element = {key, kind, name:Array.from(name).slice(0,128).join(''), automaticName:!caption, text,
      x:r.x, y:r.y, w:r.width, h:r.height, visible, param:el.dataset.param || null,
      color:text ? hex(cs.color) : null, fontFamily:text ? cs.fontFamily.slice(0,256) : null,
      fontWeight:text ? parseInt(cs.fontWeight) || 400 : null,
      fill:tag === 'svg' ? hex(cs.fill) : hex(cs.backgroundColor)
           || (parseFloat(cs.borderTopWidth)>0 && hex(cs.borderTopColor))
           || (parseFloat(cs.borderLeftWidth)>0 && hex(cs.borderLeftColor)) || null};
    const size = JSON.stringify(element).length;
    if (size > budget) break;
    budget -= size;
    found.push(element);
  }
  return JSON.stringify(found);
})()
"""
)
