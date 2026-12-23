/* The timeline editor (CapCut-style). Uses $, api, uploadFile, esc, JOBS,
   refreshJobs and showTab from index.html.

   Time model, the same as studio/timeline.py: clip i lasts (out-in)/speed
   (an image: dur); a transition of d seconds overlaps clip i and i+1. */
(function () {
  'use strict';
  var TRANS = [['none', 'חיתוך'], ['fade', 'התמזגות'], ['fadeblack', 'דרך שחור'], ['fadewhite', 'דרך לבן'], ['dissolve', 'פיזור'],
    ['slideleft', 'החלקה שמאלה'], ['slideright', 'החלקה ימינה'], ['slideup', 'החלקה למעלה'], ['wipeleft', 'ניגוב'],
    ['circleopen', 'עיגול נפתח'], ['radial', 'רדיאלי'], ['smoothleft', 'גלישה'], ['pixelize', 'פיקסלים'], ['zoomin', 'זום']];
  var LOOKS = [['', 'ללא'], ['vivid', 'חי'], ['bright', 'בהיר'], ['warm', 'חם'], ['cool', 'קר'], ['cinema', 'קולנועי'], ['vintage', "וינטג'"], ['bw', 'שחור לבן']];
  var LOOK_CSS = { vivid: 'saturate(1.35) contrast(1.08)', bright: 'brightness(1.08) saturate(1.1)', warm: 'sepia(.18) saturate(1.15)',
    cool: 'hue-rotate(-8deg) saturate(.95) brightness(1.02)', cinema: 'contrast(1.12) saturate(.9)', vintage: 'sepia(.35) saturate(.85)', bw: 'grayscale(1) contrast(1.12)' };
  var STYLES = [['shadow', 'צל'], ['box', 'רקע כהה'], ['color', 'רקע צבעוני'], ['outline', 'קו מתאר'], ['neon', 'ניאון']];
  var ANIMS = [['none', 'ללא'], ['fade', 'הופעה'], ['slide', 'החלקה'], ['pop', 'קפיצה']];
  var ASPECT = { '9:16': 9 / 16, '1:1': 1, '4:5': 4 / 5, '16:9': 16 / 9 };

  var P = null, PID = null, SEL = null, T = 0, PPS = 60, playing = false, clock = null, hist = [], fut = [], saveTimer = null;
  var exportJob = null, media = [], zoomed = false;
  var stage = $('ed-stage'), lay = $('ed-lay'), tlin = $('ed-tlin'), tl = $('ed-tl');
  var slots = [0, 1].map(function (i) {
    var el = $('ed-s' + i);
    return { el: el, v: el.querySelector('video'), img: el.querySelector('img'), cv: el.querySelector('canvas'), clip: null };
  });
  var audios = {};

  function uid() { return Math.random().toString(36).slice(2, 10); }
  function fmt(t) { t = Math.max(0, t); var m = Math.floor(t / 60), s = t - m * 60; return m + ':' + (s < 10 ? '0' : '') + s.toFixed(1); }
  function num(v, lo, hi, d) { v = parseFloat(v); if (isNaN(v)) return d; return Math.min(hi, Math.max(lo, v)); }
  function clone(o) { return JSON.parse(JSON.stringify(o)); }

  /* ---------- the model ---------- */
  function clen(c) { return c.kind === 'image' ? c.dur : (c.out - c.in) / c.speed; }
  function layout() {
    var t = 0, cs = P.clips;
    cs.forEach(function (c, i) {
      c._start = t; c._len = clen(c);
      var nx = cs[i + 1], d = 0;
      if (nx && c.trans && c.trans.type !== 'none') d = Math.min(c.trans.dur, 0.45 * c._len, 0.45 * clen(nx));
      c._td = d < 0.05 ? 0 : d;
      t += c._len - c._td;
    });
    P._total = t;
    return t;
  }
  function total() { return P._total || 0; }
  function find(id) {
    var all = [['clip', P.clips], ['text', P.texts], ['stk', P.stickers], ['aud', P.audio]];
    for (var k = 0; k < all.length; k++) for (var i = 0; i < all[k][1].length; i++) if (all[k][1][i].id === id) return { type: all[k][0], item: all[k][1][i], list: all[k][1], i: i };
    return null;
  }

  /* ---------- history + saving ---------- */
  function snap() { var c = clone(P); return JSON.stringify(c, function (k, v) { return k.charAt(0) === '_' ? undefined : v; }); }
  function commit() {             // call BEFORE a change: keeps the state to go back to
    hist.push(snap()); if (hist.length > 120) hist.shift(); fut = [];
    syncUndo();
  }
  function changed(full) {
    layout();
    if (!zoomed && (total() + 1) * PPS > tl.clientWidth) fitZoom();      // keep the whole film in view until the user zooms
    if (full !== false) renderTL(); renderInsp(); renderPreview(); save();
  }
  function syncUndo() { $('ed-undo').disabled = !hist.length; $('ed-redo').disabled = !fut.length; }
  function undo() { if (!hist.length) return; fut.push(snap()); P = JSON.parse(hist.pop()); fixSel(); changed(); syncUndo(); }
  function redo() { if (!fut.length) return; hist.push(snap()); P = JSON.parse(fut.pop()); fixSel(); changed(); syncUndo(); }
  function fixSel() { if (SEL && !find(SEL)) SEL = null; }
  function save() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(function () { if (PID) api('PUT', '/api/projects/' + PID, JSON.parse(snap())).catch(function () {}); }, 600);
  }

  /* ---------- projects ---------- */
  function blank() { return { name: 'פרויקט חדש', aspect: '9:16', quality: 1080, fit: 'blur', duck: true, subs: false, media: [], clips: [], texts: [], stickers: [], audio: [] }; }
  function load(id, pr) {
    PID = id; P = Object.assign(blank(), pr || {}); SEL = null; hist = []; fut = []; T = 0;
    try { localStorage.setItem('ed-project', id); } catch (e) {}
    $('ed-name').value = P.name; $('ed-aspect').value = P.aspect;
    zoomed = false; layout(); renderBin(); fitZoom(); renderTL(); renderInsp(); renderPreview(); syncUndo();
  }
  function openProject(id) { return api('GET', '/api/projects/' + id).then(function (j) { load(j.id, j.project); }); }
  function newProject() { return api('POST', '/api/projects').then(function (j) { load(j.id, j.project); }); }
  function boot() {
    var last = null;
    try { last = localStorage.getItem('ed-project'); } catch (e) {}
    (last ? openProject(last) : Promise.reject()).catch(function () {
      return api('GET', '/api/projects').then(function (j) { return j.projects.length ? openProject(j.projects[0].id) : newProject(); });
    });
  }
  $('ed-name').addEventListener('change', function () { commit(); P.name = this.value.trim() || 'פרויקט'; save(); });
  $('ed-new').addEventListener('click', function () { newProject(); });
  $('ed-projects').addEventListener('click', function (e) {
    e.stopPropagation();
    var old = document.querySelector('.ed-projs'); if (old) { old.remove(); return; }
    api('GET', '/api/projects').then(function (j) {
      var box = document.createElement('div'); box.className = 'ed-projs';
      box.innerHTML = j.projects.map(function (p) {
        return '<div data-id="' + p.id + '"><b>' + esc(p.name) + '</b><small>' + p.clips + ' קליפים · ' + new Date(p.saved * 1000).toLocaleDateString('he-IL') + '</small>'
          + '<button class="btn red" data-del="' + p.id + '" title="מחק">×</button></div>';
      }).join('') || '<div>אין פרויקטים</div>';
      var r = e.target.getBoundingClientRect();
      box.style.top = (r.bottom + window.scrollY + 4) + 'px'; box.style.right = (document.documentElement.clientWidth - r.right) + 'px';
      document.body.appendChild(box);
      box.addEventListener('click', function (ev) {
        ev.stopPropagation();
        var d = ev.target.dataset.del;
        if (d) { if (confirm('למחוק את הפרויקט?')) api('DELETE', '/api/projects/' + d).then(function () { box.remove(); if (d === PID) boot(); }); return; }
        var row = ev.target.closest('[data-id]'); if (row) { box.remove(); openProject(row.dataset.id); }
      });
    });
  });
  document.addEventListener('click', function () { var o = document.querySelector('.ed-projs'); if (o) o.remove(); });
  $('ed-aspect').addEventListener('change', function () { commit(); P.aspect = this.value; changed(); });

  /* ---------- media bin ---------- */
  function mediaOf(src) {
    return (P.media || []).concat(media).filter(function (m) { return m.token === src; })[0];
  }
  function itemHTML(m, i, from) {
    var th = m.kind === 'video' ? (m.thumb ? 'background-image:url(' + esc(m.thumb) + ')' : '') : m.kind === 'image' ? 'background-image:url(' + esc(m.url) + ')' : '';
    var icon = m.kind === 'audio' ? '♪' : m.kind === 'video' && !m.thumb ? '▶' : '';
    var add = m.kind === 'image' ? '<button data-add="clip" title="הוסף כקליפ">+</button><button class="alt" data-add="stk" title="הוסף כמדבקה / לוגו">★</button>'
      : '<button data-add="' + (m.kind === 'audio' ? 'aud' : 'clip') + '" title="הוסף לציר">+</button>' + (m.kind === 'video' && m.info && m.info.has_audio ? '<button class="alt" data-add="aud" title="רק הסאונד, כמוזיקה">♪</button>' : '');
    return '<div class="ed-item" draggable="true" data-from="' + from + '" data-i="' + i + '"><div class="th" style="' + th + '">' + icon + '</div>'
      + (m.info && m.info.duration ? '<span class="du">' + fmt(m.info.duration) + '</span>' : '')
      + '<div class="ad">' + add + '</div><div class="nm" title="' + esc(m.name) + '">' + esc(m.name || '') + '</div></div>';
  }
  function results() {
    return (window.JOBS || []).filter(function (j) { return j.status === 'done' && j.token; }).map(function (j) {
      var r = j.result || {};
      return { token: j.token, url: j.url, thumb: j.thumb, kind: 'video', name: j.title, info: { duration: r.duration || 0, width: r.width, height: r.height, has_audio: true } };
    });
  }
  function renderBin() {
    $('ed-items').innerHTML = (P.media || []).map(function (m, i) { return itemHTML(m, i, 'p'); }).join('') || '<div class="ed-hint" style="grid-column:1/-1">עוד לא הועלה כלום</div>';
    media = results();
    $('ed-results').innerHTML = media.map(function (m, i) { return itemHTML(m, i, 'r'); }).join('') || '<div class="ed-hint" style="grid-column:1/-1">תוצאות מהלשוניות האחרות יופיעו כאן</div>';
  }
  function binItem(el) { var i = +el.dataset.i; return el.dataset.from === 'p' ? P.media[i] : media[i]; }
  ['ed-items', 'ed-results'].forEach(function (id) {
    $(id).addEventListener('click', function (e) {
      var b = e.target.closest('button[data-add]'), it = e.target.closest('.ed-item'); if (!it) return;
      var m = binItem(it); if (!m) return;
      add(m, b ? b.dataset.add : (m.kind === 'audio' ? 'aud' : 'clip'));
    });
    $(id).addEventListener('dragstart', function (e) {
      var it = e.target.closest('.ed-item'); if (!it) return;
      e.dataTransfer.setData('text/x-ed', it.dataset.from + ':' + it.dataset.i);
    });
  });
  function add(m, as, at) {
    commit();
    var id = uid();
    if (as === 'clip') {
      var c = { id: id, src: m.token, url: m.url, thumb: m.thumb || '', name: m.name, kind: m.kind === 'image' ? 'image' : 'video', in: 0, out: (m.info && m.info.duration) || 3,
        srcDur: (m.info && m.info.duration) || 0, dur: 3, speed: 1, volume: 1, mute: false, fit: '', mirror: false, look: '', bright: 0, contrast: 1, sat: 1, zoom: 1,
        kenburns: m.kind === 'image', trans: { type: 'none', dur: 0.5 }, hasAudio: !!(m.info && m.info.has_audio) };
      if (at == null) P.clips.push(c); else P.clips.splice(at, 0, c);
    } else if (as === 'stk') {
      var tot = total(), s0 = tot > 0.5 ? Math.min(T, tot - 0.5) : 0;
      P.stickers.push({ id: id, src: m.token, url: m.url, name: m.name, start: s0, end: tot > 0.5 ? tot : 3, x: 0.82, y: 0.1, w: 0.22, anim: 'pop' });
    } else {
      var d = (m.info && m.info.duration) || 30;
      P.audio.push({ id: id, src: m.token, url: m.url, name: m.name, start: P.audio.length ? 0 : 0, in: 0, out: d, srcDur: d, volume: 0.8, fade_in: 0, fade_out: 1 });
    }
    SEL = id; changed();
  }
  function remember(j) {
    P.media = P.media || [];
    if (!P.media.some(function (m) { return m.token === j.token; })) P.media.push(j);
  }
  (function () {
    var up = $('ed-up'), inp = document.createElement('input');
    inp.type = 'file'; inp.multiple = true; inp.accept = 'video/*,image/*,audio/*,.mp4,.mov,.m4v,.webm,.mkv,.mp3,.m4a,.wav,.png,.jpg,.jpeg,.webp';
    inp.style.display = 'none'; document.body.appendChild(inp);
    function take(files) {
      var bar = up.querySelector('.bar'), chain = Promise.resolve();
      Array.prototype.slice.call(files || []).forEach(function (f) {
        chain = chain.then(function () {
          return uploadFile(f, null, function (p) { bar.style.width = p * 100 + '%'; }).then(function (j) {
            var m = { token: j.token, url: j.url, kind: j.kind, name: j.name, info: j.info || {} };
            if (m.kind === 'video') m.thumb = '/api/filmstrip?n=2&token=' + encodeURIComponent(j.token);
            if (m.kind === 'audio') m.info.duration = 0;
            remember(m); renderBin(); save();
            if (m.kind === 'audio') probeAudio(m);
          });
        });
      });
      chain.catch(function (e) { alert(e.message); }).then(function () { bar.style.width = 0; });
    }
    up.addEventListener('click', function () { inp.value = ''; inp.click(); });
    inp.addEventListener('change', function () { take(inp.files); });
    ['dragover', 'dragenter'].forEach(function (n) { up.addEventListener(n, function (e) { e.preventDefault(); up.classList.add('over'); }); });
    ['dragleave', 'drop'].forEach(function (n) { up.addEventListener(n, function (e) { e.preventDefault(); up.classList.remove('over'); }); });
    up.addEventListener('drop', function (e) { take(e.dataTransfer.files); });
  })();
  function probeAudio(m) {              // the browser knows an audio file's length
    var a = new Audio(); a.preload = 'metadata'; a.src = m.url;
    a.onloadedmetadata = function () { m.info.duration = a.duration || 0; renderBin(); save(); };
  }

  /* ---------- the timeline ---------- */
  function lanes(list) {           // overlapping items go on separate rows
    var rows = [];
    list.slice().sort(function (a, b) { return a.start - b.start; }).forEach(function (it) {
      var end = it.end != null ? it.end : it.start + (it.out - it.in);
      for (var r = 0; r < rows.length; r++) if (rows[r] <= it.start + 1e-3) { rows[r] = end; it._lane = r; return; }
      it._lane = rows.length; rows.push(end);
    });
    return Math.max(1, rows.length);
  }
  function fitZoom() { var w = tl.clientWidth || 900; PPS = Math.max(8, Math.min(300, (w - 40) / Math.max(5, total() + 2))); }
  function renderTL() {
    var tot = total(), W = Math.max(tl.clientWidth, (tot + 4) * PPS);
    var h = '<div class="ed-ruler" id="ed-ruler" style="width:' + W + 'px">';
    var step = PPS > 120 ? 0.5 : PPS > 50 ? 1 : PPS > 20 ? 2 : PPS > 10 ? 5 : 10;
    for (var s = 0; s * PPS < W; s += step) h += '<i style="left:' + s * PPS + 'px"' + (Math.round(s * 100) % Math.round(step * 200) && step < 1 ? ' class="mn"' : '') + '>' + (s % 1 ? '' : fmt(s).replace('.0', '')) + '</i>';
    h += '</div>';
    var tl1 = lanes(P.texts), tl2 = lanes(P.stickers), tl4 = lanes(P.audio.map(function (a) { a.end = a.start + (a.out - a.in); return a; }));
    h += '<div class="ed-trk" style="height:' + (tl1 * 26 + 6) + 'px"><span class="lbl">טקסט</span>' + P.texts.map(function (x) {
      return blk(x, 'text', x.start, x.end, 3 + x._lane * 26, 22, esc(x.text.split('\n')[0]));
    }).join('') + '</div>';
    if (P.stickers.length) h += '<div class="ed-trk" style="height:' + (tl2 * 26 + 6) + 'px"><span class="lbl">מדבקות</span>' + P.stickers.map(function (x) {
      return blk(x, 'stk', x.start, x.end, 3 + x._lane * 26, 22, '★ ' + esc(x.name || ''));
    }).join('') + '</div>';
    h += '<div class="ed-trk" style="height:78px"><span class="lbl">וידאו</span>';
    P.clips.forEach(function (c, i) {
      var bg = c.kind === 'image' ? 'background-image:url(' + esc(c.url) + ');background-size:auto 100%' : 'background-image:url(/api/filmstrip?n=10&token=' + encodeURIComponent(c.src) + ')';
      if (c.kind === 'video' && c.srcDur) {              // show the trimmed part of the strip
        var full = c.srcDur / c.speed * PPS;
        bg += ';background-size:' + full + 'px 100%;background-position:' + (-c.in / c.speed * PPS) + 'px 0;background-repeat:no-repeat';
      }
      h += blk(c, 'clip', c._start, c._start + c._len, 4, 70, esc(c.name || ''), bg,
        (c.speed !== 1 ? '<span class="sp">' + c.speed + 'x</span>' : '') + (c.mute ? '<span class="sp" style="left:auto;right:6px">🔇</span>' : ''));
      if (i < P.clips.length - 1) {
        var x = (c._start + c._len - c._td / 2) * PPS;
        h += '<button class="ed-tr' + (c.trans.type !== 'none' ? ' on' : '') + '" data-tr="' + c.id + '" style="left:' + x + 'px" title="מעבר: ' + esc(trName(c.trans.type)) + '">' + (c.trans.type !== 'none' ? '⧓' : '|') + '</button>';
      }
    });
    if (!P.clips.length) h += '<div class="ed-empty">לחצו + על סרטון או תמונה בצד, או גררו אותם לכאן</div>';
    h += '</div>';
    h += '<div class="ed-trk" style="height:' + (tl4 * 40 + 6) + 'px"><span class="lbl">מוזיקה</span>' + P.audio.map(function (a) {
      return blk(a, 'aud', a.start, a.start + (a.out - a.in), 3 + a._lane * 40, 36, '♪ ' + esc(a.name || ''),
        'background-image:url(/api/wave?token=' + encodeURIComponent(a.src) + ');background-size:' + (a.srcDur / Math.max(0.01, a.out - a.in) * 100) + '% 100%;background-position:' + (a.srcDur > a.out - a.in ? (a.in / Math.max(0.01, a.srcDur - (a.out - a.in)) * 100) : 0) + '% 0');
    }).join('') + '</div>';
    h += '<div class="ed-ph" id="ed-ph"></div>';
    tlin.style.width = W + 'px';
    tlin.innerHTML = h;
    movePH();
    $('ed-split').disabled = !clipAt(T);
    $('ed-del').disabled = $('ed-dup').disabled = !SEL;
  }
  function trName(t) { return (TRANS.filter(function (x) { return x[0] === t; })[0] || ['', ''])[1]; }
  function blk(it, type, a, b, top, hgt, name, bg, extra) {
    return '<div class="ed-blk ' + type + (SEL === it.id ? ' sel' : '') + '" data-id="' + it.id + '" style="left:' + a * PPS + 'px;width:' + Math.max(6, (b - a) * PPS) + 'px;top:' + top + 'px;height:' + hgt + 'px;' + (bg || '') + '">'
      + '<span class="h l" data-h="l"></span><span class="nm">' + name + '</span>' + (extra || '') + '<span class="h r" data-h="r"></span></div>';
  }
  function movePH() { var ph = $('ed-ph'); if (ph) ph.style.left = T * PPS + 'px'; $('ed-time').textContent = fmt(T) + ' / ' + fmt(total()); }
  function clipAt(t) { for (var i = P.clips.length - 1; i >= 0; i--) { var c = P.clips[i]; if (t >= c._start && t < c._start + c._len) return c; } return null; }

  // dragging on the timeline: seek, move, trim, reorder
  var drag = null;
  tlin.addEventListener('pointerdown', function (e) {
    var tr = e.target.closest('.ed-tr');
    if (tr) { SEL = tr.dataset.tr; inspTab = 'trans'; renderTL(); renderInsp(); return; }
    var b = e.target.closest('.ed-blk');
    var x0 = e.clientX, rect = tlin.getBoundingClientRect();
    if (!b) {            // the ruler or an empty spot: move the playhead
      pause(); seek((e.clientX - rect.left) / PPS);
      drag = { seek: true };
      if (!e.target.closest('#ed-ruler')) { SEL = null; inspTab = ''; renderTL(); renderInsp(); }
      tlin.setPointerCapture(e.pointerId); return;
    }
    var f = find(b.dataset.id); if (!f) return;
    if (SEL !== f.item.id) { SEL = f.item.id; inspTab = ''; renderInsp(); }
    tlin.querySelectorAll('.ed-blk.sel').forEach(function (x) { x.classList.remove('sel'); }); b.classList.add('sel');
    $('ed-del').disabled = $('ed-dup').disabled = false;
    drag = { f: f, h: e.target.dataset.h || '', x0: x0, orig: clone(f.item), el: b, before: snap(), moved: false };
    tlin.setPointerCapture(e.pointerId);
  });
  tlin.addEventListener('pointermove', function (e) {
    if (!drag) return;
    var rect = tlin.getBoundingClientRect();
    if (drag.seek) { seek((e.clientX - rect.left) / PPS); return; }
    var dt = (e.clientX - drag.x0) / PPS, it = drag.f.item, o = drag.orig, type = drag.f.type;
    if (Math.abs(e.clientX - drag.x0) > 3) drag.moved = true;
    if (!drag.moved) return;
    if (type === 'clip') {
      if (drag.h === 'l' && it.kind === 'video') it.in = num(o.in + dt * o.speed, 0, o.out - 0.1, o.in);
      else if (drag.h === 'r' && it.kind === 'video') it.out = num(o.out + dt * o.speed, o.in + 0.1, it.srcDur || 1e9, o.out);
      else if (drag.h === 'r') it.dur = num(o.dur + dt, 0.3, 60, o.dur);
      else if (drag.h === 'l') it.dur = num(o.dur - dt, 0.3, 60, o.dur);
      else { drag.el.style.transform = 'translateX(' + (e.clientX - drag.x0) + 'px)'; drag.el.style.zIndex = 9; drag.el.style.opacity = .85; return; }
    } else if (type === 'aud') {
      var len = o.out - o.in;
      if (drag.h === 'l') { var d = num(dt, -Math.min(o.in, o.start), len - 0.2, 0); it.start = o.start + d; it.in = o.in + d; }
      else if (drag.h === 'r') it.out = num(o.out + dt, o.in + 0.2, it.srcDur || 1e9, o.out);
      else it.start = snapT(Math.max(0, o.start + dt), len);
    } else {
      if (drag.h === 'l') it.start = num(o.start + dt, 0, o.end - 0.2, o.start);
      else if (drag.h === 'r') it.end = num(o.end + dt, o.start + 0.2, 1e9, o.end);
      else { var L = o.end - o.start; it.start = snapT(Math.max(0, o.start + dt), L); it.end = it.start + L; }
    }
    layout(); renderTL(); renderPreview();
  });
  function snapT(t, len) {          // stick to the playhead and to clip edges
    var marks = [T, 0].concat(P.clips.map(function (c) { return c._start; }), P.clips.map(function (c) { return c._start + c._len; }));
    var tol = 8 / PPS, best = t;
    marks.forEach(function (m) { if (Math.abs(t - m) < tol) best = m; else if (Math.abs(t + len - m) < tol) best = m - len; });
    return Math.max(0, best);
  }
  function endDrag(e) {
    if (!drag) return;
    var d = drag; drag = null;
    if (d.seek) return;
    if (!d.moved) { renderInsp(); return; }
    if (d.f.type === 'clip' && !d.h) {          // reorder by where the clip was dropped
      var rect = tlin.getBoundingClientRect(), x = (e.clientX - rect.left) / PPS, c = d.f.item;
      var center = c._start + (e.clientX - d.x0) / PPS + c._len / 2, cs = P.clips.filter(function (k) { return k !== c; }), at = cs.length;
      for (var i = 0; i < cs.length; i++) if (center < cs[i]._start + cs[i]._len / 2) { at = i; break; }
      P.clips = cs; P.clips.splice(at, 0, c);
    }
    hist.push(d.before); fut = []; syncUndo();
    changed();
  }
  tlin.addEventListener('pointerup', endDrag);
  tlin.addEventListener('pointercancel', endDrag);
  tl.addEventListener('dragover', function (e) { if (e.dataTransfer.types.indexOf('text/x-ed') >= 0) e.preventDefault(); });
  tl.addEventListener('drop', function (e) {
    var d = e.dataTransfer.getData('text/x-ed'); if (!d) return;
    e.preventDefault();
    var p = d.split(':'), m = p[0] === 'p' ? P.media[+p[1]] : media[+p[1]]; if (!m) return;
    var t = (e.clientX - tlin.getBoundingClientRect().left) / PPS;
    if (m.kind === 'audio') { add(m, 'aud'); var a = find(SEL).item; a.start = Math.max(0, t); changed(); return; }
    var at = P.clips.length;
    for (var i = 0; i < P.clips.length; i++) if (t < P.clips[i]._start + P.clips[i]._len / 2) { at = i; break; }
    add(m, 'clip', at);
  });
  tl.addEventListener('wheel', function (e) {
    if (!e.ctrlKey) return;
    e.preventDefault(); zoom(e.deltaY < 0 ? 1.25 : 0.8);
  }, { passive: false });
  function zoom(k) { zoomed = true; PPS = Math.max(4, Math.min(400, PPS * k)); renderTL(); var ph = T * PPS - tl.clientWidth / 2; tl.scrollLeft = Math.max(0, ph); }
  $('ed-zin').addEventListener('click', function () { zoom(1.4); });
  $('ed-zout').addEventListener('click', function () { zoom(1 / 1.4); });
  $('ed-zfit').addEventListener('click', function () { zoomed = false; fitZoom(); renderTL(); });

  /* ---------- tools ---------- */
  function split() {
    var c = (SEL && find(SEL) && find(SEL).type === 'clip' && find(SEL).item) || clipAt(T);
    if (!c || T <= c._start + 0.05 || T >= c._start + c._len - 0.05) return;
    commit();
    var k = P.clips.indexOf(c), b = clone(c); b.id = uid();
    if (c.kind === 'image') { var d1 = T - c._start; b.dur = c.dur - d1; c.dur = d1; }
    else { var at = c.in + (T - c._start) * c.speed; b.in = at; c.out = at; }
    c.trans = { type: 'none', dur: 0.5 };
    P.clips.splice(k + 1, 0, b); SEL = b.id; changed();
  }
  function del() {
    var f = SEL && find(SEL); if (!f) return;
    commit(); f.list.splice(f.i, 1); SEL = null; changed();
  }
  function dup() {
    var f = SEL && find(SEL); if (!f) return;
    commit(); var c = clone(f.item); c.id = uid();
    if (f.type === 'text' || f.type === 'stk') { var L = c.end - c.start; c.start = c.end; c.end = c.start + L; }
    if (f.type === 'aud') c.start += c.out - c.in;
    f.list.splice(f.i + 1, 0, c); SEL = c.id; changed();
  }
  function addText() {
    commit();
    var t = { id: uid(), text: 'הקלידו כאן', start: T, end: T + 3, x: 0.5, y: 0.5, size: 0.075, color: '#ffffff', bg: '#7c5cff', style: 'shadow', anim: 'pop', weight: 800 };
    if (total() && t.end > total()) { t.end = total(); t.start = Math.max(0, t.end - 3); }
    P.texts.push(t); SEL = t.id; changed();
    setTimeout(function () { var ta = $('ed-insp').querySelector('textarea'); if (ta) { ta.focus(); ta.select(); } }, 30);
  }
  $('ed-split').addEventListener('click', split);
  $('ed-del').addEventListener('click', del);
  $('ed-dup').addEventListener('click', dup);
  $('ed-addtext').addEventListener('click', addText);
  $('ed-undo').addEventListener('click', undo);
  $('ed-redo').addEventListener('click', redo);
  document.addEventListener('keydown', function (e) {
    if (!document.body.classList.contains('ed-on')) return;
    var tag = (e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    var k = e.key.toLowerCase();
    if ((e.ctrlKey || e.metaKey) && k === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); }
    else if ((e.ctrlKey || e.metaKey) && k === 'y') { e.preventDefault(); redo(); }
    else if ((e.ctrlKey || e.metaKey) && k === 'd') { e.preventDefault(); dup(); }
    else if (k === ' ') { e.preventDefault(); toggle(); }
    else if (k === 's' || k === 'ד') split();
    else if (k === 'delete' || k === 'backspace') { e.preventDefault(); del(); }
    else if (k === 'arrowleft') { pause(); seek(T - (e.shiftKey ? 1 : 1 / 30)); }
    else if (k === 'arrowright') { pause(); seek(T + (e.shiftKey ? 1 : 1 / 30)); }
    else if (k === 'home') { pause(); seek(0); }
  });

  /* ---------- the inspector ---------- */
  var inspTab = '';
  function slider(key, label, lo, hi, step, val, fmtv) {
    return '<label>' + label + '<span class="val" data-v="' + key + '">' + (fmtv ? fmtv(val) : val) + '</span></label><input type="range" data-k="' + key + '" min="' + lo + '" max="' + hi + '" step="' + step + '" value="' + val + '">';
  }
  function chips(key, opts, val) {
    return '<div class="ed-chips" data-chips="' + key + '">' + opts.map(function (o) { return '<button data-c="' + o[0] + '" class="' + (String(val) === String(o[0]) ? 'on' : '') + '">' + o[1] + '</button>'; }).join('') + '</div>';
  }
  function sel(key, opts, val) { return '<select data-k="' + key + '">' + opts.map(function (o) { return '<option value="' + o[0] + '"' + (String(val) === String(o[0]) ? ' selected' : '') + '>' + o[1] + '</option>'; }).join('') + '</select>'; }
  function numIn(key, val, step) { return '<input type="number" data-k="' + key + '" step="' + (step || 0.1) + '" value="' + (+val).toFixed(2) + '">'; }
  function pct(v) { return Math.round(v * 100) + '%'; }
  function renderInsp() {
    var f = SEL && find(SEL), h = '';
    if (!f) {
      h = '<h4>הגדרות הסרטון</h4><label>איכות</label>' + sel('p.quality', [[1080, '1080p'], [720, '720p']], P.quality)
        + '<label>התאמת קליפים לפורמט</label>' + sel('p.fit', [['blur', 'כל התמונה על רקע מטושטש'], ['crop', 'חיתוך למילוי'], ['fit', 'כל התמונה, פסים שחורים']], P.fit)
        + '<label class="chk"><input type="checkbox" data-k="p.subs"' + (P.subs ? ' checked' : '') + '><span>כתוביות אוטומטיות מהדיבור (עברית)</span></label>'
        + '<label class="chk"><input type="checkbox" data-k="p.duck"' + (P.duck ? ' checked' : '') + '><span>להנמיך את המוזיקה כשמדברים</span></label>'
        + '<div class="note">בחרו קליפ, טקסט או מוזיקה בציר כדי לערוך אותם.<br>קיצורים: רווח נגן/עצור · S פיצול · Delete מחיקה · Ctrl+Z ביטול · Ctrl+D שכפול · Ctrl+גלגלת זום.</div>';
    } else if (f.type === 'clip' && inspTab === 'trans') {
      var c = f.item, nx = P.clips[f.i + 1];
      h = '<h4>מעבר אל הקליפ הבא</h4>' + (nx ? chips('trans.type', TRANS, c.trans.type) + slider('trans.dur', 'משך', 0.1, 2, 0.05, c.trans.dur, function (v) { return (+v).toFixed(2) + ' שנ\''; })
        + '<button class="btn" data-act="trans-all" style="margin-top:10px">אותו מעבר בין כל הקליפים</button>' : '<div class="ed-hint">זה הקליפ האחרון</div>')
        + '<button class="btn" data-act="back" style="margin-top:10px">חזרה להגדרות הקליפ</button>';
    } else if (f.type === 'clip') {
      var c2 = f.item;
      h = '<h4>' + (c2.kind === 'image' ? 'תמונה' : 'קליפ') + ': ' + esc(c2.name || '') + '</h4>';
      if (c2.kind === 'video') h += '<div class="row"><div><label>התחלה במקור</label>' + numIn('in', c2.in) + '</div><div><label>סוף במקור</label>' + numIn('out', c2.out) + '</div></div>'
        + '<label>מהירות</label>' + chips('speed', [[0.25, '0.25x'], [0.5, '0.5x'], [0.75, '0.75x'], [1, '1x'], [1.5, '1.5x'], [2, '2x'], [3, '3x']], c2.speed)
        + slider('volume', 'עוצמת סאונד', 0, 2, 0.05, c2.volume, pct)
        + '<label class="chk"><input type="checkbox" data-k="mute"' + (c2.mute ? ' checked' : '') + '><span>השתק את הקליפ</span></label>';
      else h += '<label>משך (שניות)</label>' + numIn('dur', c2.dur) + '<label class="chk"><input type="checkbox" data-k="kenburns"' + (c2.kenburns ? ' checked' : '') + '><span>זום איטי פנימה</span></label>';
      h += '<label>מסנן</label>' + chips('look', LOOKS, c2.look)
        + slider('bright', 'בהירות', -0.4, 0.4, 0.01, c2.bright, function (v) { return Math.round(v * 100); })
        + slider('contrast', 'ניגודיות', 0.4, 1.8, 0.01, c2.contrast, pct)
        + slider('sat', 'רוויה', 0, 2.5, 0.01, c2.sat, pct)
        + slider('zoom', 'זום', 1, 3, 0.01, c2.zoom, function (v) { return (+v).toFixed(2) + 'x'; })
        + '<label>התאמה לפורמט</label>' + sel('fit', [['', 'כמו בפרויקט'], ['blur', 'רקע מטושטש'], ['crop', 'חיתוך למילוי'], ['fit', 'פסים שחורים']], c2.fit)
        + '<label class="chk"><input type="checkbox" data-k="mirror"' + (c2.mirror ? ' checked' : '') + '><span>תמונת ראי</span></label>'
        + (f.i < P.clips.length - 1 ? '<button class="btn" data-act="trans" style="margin-top:8px">מעבר לקליפ הבא: ' + esc(trName(c2.trans.type)) + '</button>' : '')
        + '<button class="btn" data-act="reset" style="margin-top:8px">איפוס מסננים</button>';
    } else if (f.type === 'text') {
      var t = f.item;
      h = '<h4>טקסט</h4><textarea data-k="text" dir="auto">' + esc(t.text) + '</textarea>'
        + '<label>סגנון</label>' + chips('style', STYLES, t.style)
        + '<div class="row"><div><label>צבע הטקסט</label><input type="color" data-k="color" value="' + esc(t.color) + '"></div>'
        + '<div' + (t.style === 'color' ? '' : ' class="hide"') + '><label>צבע הרקע</label><input type="color" data-k="bg" value="' + esc(t.bg) + '"></div></div>'
        + slider('size', 'גודל', 0.025, 0.2, 0.001, t.size, function (v) { return Math.round(v * 1000) / 10; })
        + '<label>עובי</label>' + chips('weight', [[400, 'רגיל'], [600, 'בינוני'], [800, 'עבה'], [900, 'הכי עבה']], t.weight)
        + '<label>מיקום</label>' + chips('pos', [['0.14', 'למעלה'], ['0.5', 'באמצע'], ['0.78', 'למטה']], '') + '<div class="ed-hint">אפשר גם לגרור את הטקסט בתצוגה</div>'
        + '<label>אנימציה</label>' + chips('anim', ANIMS, t.anim)
        + '<div class="row"><div><label>מופיע ב-</label>' + numIn('start', t.start) + '</div><div><label>נעלם ב-</label>' + numIn('end', t.end) + '</div></div>';
    } else if (f.type === 'stk') {
      var s = f.item;
      h = '<h4>מדבקה / לוגו</h4>' + slider('w', 'גודל', 0.03, 1, 0.01, s.w, pct)
        + '<label>אנימציה</label>' + chips('anim', ANIMS, s.anim)
        + '<div class="row"><div><label>מופיע ב-</label>' + numIn('start', s.start) + '</div><div><label>נעלם ב-</label>' + numIn('end', s.end) + '</div></div>'
        + '<button class="btn" data-act="whole" style="margin-top:8px">לכל אורך הסרטון</button><div class="ed-hint">גררו את המדבקה בתצוגה כדי להזיז</div>';
    } else if (f.type === 'aud') {
      var a = f.item;
      h = '<h4>מוזיקה: ' + esc(a.name || '') + '</h4>' + slider('volume', 'עוצמה', 0, 2, 0.05, a.volume, pct)
        + '<div class="row"><div><label>מתחיל בסרטון ב-</label>' + numIn('start', a.start) + '</div><div><label>מתחיל בשיר ב-</label>' + numIn('in', a.in) + '</div></div>'
        + '<div class="row"><div><label>כניסה הדרגתית</label>' + numIn('fade_in', a.fade_in) + '</div><div><label>יציאה הדרגתית</label>' + numIn('fade_out', a.fade_out) + '</div></div>'
        + '<button class="btn" data-act="fitaud" style="margin-top:8px">לאורך כל הסרטון</button>';
    }
    $('ed-insp').innerHTML = h;
  }
  var inputCommitted = false;
  $('ed-insp').addEventListener('pointerdown', function () { inputCommitted = false; });
  function setVal(k, v, el) {
    if (k.indexOf('p.') === 0) { if (!inputCommitted) { commit(); inputCommitted = true; } P[k.slice(2)] = v; changed(); return; }
    var f = find(SEL); if (!f) return;
    if (!inputCommitted) { commit(); inputCommitted = true; }
    var it = f.item;
    if (k === 'trans.type') { it.trans.type = v; if (v !== 'none' && it.trans.dur < 0.1) it.trans.dur = 0.5; }
    else if (k === 'trans.dur') it.trans.dur = +v;
    else if (k === 'pos') it.y = +v;
    else if (k === 'in' && f.type === 'clip') it.in = num(v, 0, it.out - 0.1, it.in);
    else if (k === 'out' && f.type === 'clip') it.out = num(v, it.in + 0.1, it.srcDur || 1e9, it.out);
    else if (k === 'in' && f.type === 'aud') it.in = num(v, 0, it.out - 0.2, it.in);
    else if (k === 'start') { var L = it.end != null ? it.end - it.start : 0; it.start = Math.max(0, +v || 0); if (it.end != null && f.type !== 'aud') it.end = it.start + L; }
    else if (k === 'end') it.end = Math.max(it.start + 0.2, +v || 0);
    else if (k === 'dur') it.dur = num(v, 0.3, 60, it.dur);
    else if (typeof it[k] === 'number') it[k] = +v;
    else it[k] = v;
    if (el && el.type === 'range') {      // a slider being dragged: keep the panel, refresh the rest
      layout(); renderPreview(); renderTL(); save();
      var lab = $('ed-insp').querySelector('[data-v="' + k + '"]');
      if (lab) lab.textContent = fmtLive(k, +v);
      return;
    }
    changed();
  }
  function fmtLive(k, v) {
    if (k === 'bright') return Math.round(v * 100);
    if (k === 'zoom') return v.toFixed(2) + 'x';
    if (k === 'size') return Math.round(v * 1000) / 10;
    if (k === 'trans.dur') return v.toFixed(2) + ' שנ\'';
    return Math.round(v * 100) + '%';
  }
  $('ed-insp').addEventListener('input', function (e) {
    var k = e.target.dataset.k; if (!k) return;
    if (e.target.type === 'range') setVal(k, e.target.value, e.target);
    else if (e.target.tagName === 'TEXTAREA') {
      if (!inputCommitted) { commit(); inputCommitted = true; }
      find(SEL).item.text = e.target.value; renderPreview(); save();
      var b = tlin.querySelector('[data-id="' + SEL + '"] .nm'); if (b) b.textContent = e.target.value.split('\n')[0];
    }
  });
  $('ed-insp').addEventListener('change', function (e) {
    var k = e.target.dataset.k; if (!k || e.target.type === 'range' || e.target.tagName === 'TEXTAREA') return;
    inputCommitted = false;
    var v = e.target.type === 'checkbox' ? e.target.checked : e.target.value;
    if (k === 'p.quality') v = +v;
    setVal(k, v, null);
  });
  $('ed-insp').addEventListener('focusout', function (e) { if (e.target.tagName === 'TEXTAREA') { inputCommitted = false; renderTL(); } });
  $('ed-insp').addEventListener('click', function (e) {
    var ch = e.target.closest('[data-chips]'), b = e.target.closest('button');
    if (ch && b) {
      inputCommitted = false;
      var k = ch.dataset.chips, v = b.dataset.c;
      if (['speed', 'weight'].indexOf(k) >= 0) v = +v;
      setVal(k, v, null); return;
    }
    var act = b && b.dataset.act; if (!act) return;
    var f = find(SEL);
    if (act === 'trans') { inspTab = 'trans'; renderInsp(); }
    else if (act === 'back') { inspTab = ''; renderInsp(); }
    else if (act === 'trans-all') { commit(); P.clips.forEach(function (c, i) { if (i < P.clips.length - 1) c.trans = clone(f.item.trans); }); changed(); }
    else if (act === 'reset') { commit(); Object.assign(f.item, { look: '', bright: 0, contrast: 1, sat: 1, zoom: 1, mirror: false }); changed(); }
    else if (act === 'whole') { commit(); f.item.start = 0; f.item.end = total(); changed(); }
    else if (act === 'fitaud') { commit(); f.item.start = 0; f.item.out = Math.min(f.item.srcDur || 1e9, f.item.in + total()); changed(); }
  });

  /* ---------- the preview ---------- */
  function stageSize() {
    var a = ASPECT[P.aspect];
    if (!a) { var c = P.clips[0]; a = c && c._w ? c._w / c._h : 16 / 9; }
    var view = stage.parentElement, maxW = Math.min(view.clientWidth - 24, 900), maxH = Math.max(160, view.clientHeight - 90);
    var w = maxW, h = w / a; if (h > maxH) { h = maxH; w = h * a; }
    stage.style.width = Math.round(w) + 'px'; stage.style.height = Math.round(h) + 'px';
    return { w: w, h: h };
  }
  function clipFilter(c) {
    var f = [];
    if (c.look && LOOK_CSS[c.look]) f.push(LOOK_CSS[c.look]);
    if (c.bright) f.push('brightness(' + (1 + c.bright * 1.6).toFixed(3) + ')');
    if (c.contrast !== 1) f.push('contrast(' + c.contrast + ')');
    if (c.sat !== 1) f.push('saturate(' + c.sat + ')');
    return f.join(' ') || 'none';
  }
  function show(slot, c, t, alpha) {
    slot.clip = c;
    slot.el.style.opacity = alpha;
    var isImg = c.kind === 'image', fit = c.fit || P.fit;
    slot.v.style.display = isImg ? 'none' : ''; slot.img.style.display = isImg ? '' : 'none';
    var el = isImg ? slot.img : slot.v;
    if (isImg) { if (slot.img.getAttribute('src') !== c.url) slot.img.src = c.url; if (!slot.v.paused) slot.v.pause(); }
    else if (slot.v.getAttribute('src') !== c.url) { slot.v.src = c.url; slot.v.onloadedmetadata = function () { c._w = slot.v.videoWidth; c._h = slot.v.videoHeight; }; }
    el.style.objectFit = fit === 'crop' ? 'cover' : 'contain';
    var z = c.zoom || 1, local = t - c._start;
    if (isImg && c.kenburns) z *= 1 + 0.1 * Math.min(1, Math.max(0, local / c._len));
    el.style.transform = 'scale(' + (c.mirror ? -z : z) + ',' + z + ')';
    el.style.filter = clipFilter(c);
    slot.cv.style.display = fit === 'blur' ? '' : 'none';
    slot.el.style.background = '#000';
    if (!isImg) {
      var want = c.in + local * c.speed;
      slot.v.playbackRate = c.speed;
      slot.v.muted = c.mute; slot.v.volume = Math.min(1, c.volume);
      if (!playing) { if (Math.abs(slot.v.currentTime - want) > 0.04) try { slot.v.currentTime = want; } catch (e) {} }
      else {
        if (Math.abs(slot.v.currentTime - want) > 0.3) try { slot.v.currentTime = want; } catch (e) {}
        if (slot.v.paused) slot.v.play().catch(function () {});
      }
    }
  }
  function blurBg(slot) {
    if (slot.cv.style.display === 'none' || !slot.clip) return;
    var src = slot.clip.kind === 'image' ? slot.img : slot.v;
    try { slot.cv.getContext('2d').drawImage(src, 0, 0, 48, 48); } catch (e) {}
  }
  function renderPreview() {
    if (!P) return;
    var sz = stageSize(), cur = clipAt(T), idx = cur ? P.clips.indexOf(cur) : -1, prev = idx > 0 ? P.clips[idx - 1] : null;
    var inX = prev && prev._td && T < prev._start + prev._len;          // inside a transition
    var used = [];
    if (cur) {
      var a = inX ? Math.min(1, (T - cur._start) / prev._td) : 1;
      show(slots[idx % 2], cur, T, a); used.push(idx % 2);
      if (inX) { show(slots[(idx - 1) % 2], prev, T, 1); used.push((idx - 1) % 2); slots[idx % 2].el.style.zIndex = 2; slots[(idx - 1) % 2].el.style.zIndex = 1; }
      else slots[idx % 2].el.style.zIndex = 2;
    }
    slots.forEach(function (s, i) {
      if (used.indexOf(i) < 0) {
        s.el.style.opacity = 0; if (!s.v.paused) s.v.pause();
        var nx = P.clips[idx + 1];      // get the next clip ready in the free slot
        if (nx && (idx + 1) % 2 === i && nx.kind === 'video' && s.v.getAttribute('src') !== nx.url) { s.v.src = nx.url; s.clip = null; }
        if (nx && (idx + 1) % 2 === i && nx.kind === 'video' && !playing) try { s.v.currentTime = nx.in; } catch (e) {}
      }
      blurBg(s);
    });
    // layers
    var hl = '';
    P.texts.forEach(function (t) {
      if (T < t.start || T > t.end) return;
      var k = animK(t, T), st = textCSS(t, sz.w);
      hl += '<div class="ed-txt' + (SEL === t.id ? ' sel' : '') + '" data-id="' + t.id + '" style="left:' + t.x * 100 + '%;top:' + (t.y * 100 + k.dy) + '%;opacity:' + k.a + ';' + st.box + 'transform:translate(-50%,-50%) scale(' + k.s + ')">'
        + t.text.split('\n').map(function (l) { return '<span style="' + st.span + '">' + esc(l) + '</span>'; }).join('<br>') + '</div>';
    });
    P.stickers.forEach(function (s) {
      if (T < s.start || T > s.end) return;
      var k = animK(s, T);
      hl += '<div class="ed-stk' + (SEL === s.id ? ' sel' : '') + '" data-id="' + s.id + '" style="left:' + s.x * 100 + '%;top:' + (s.y * 100 + k.dy) + '%;width:' + s.w * 100 + '%;opacity:' + k.a + ';transform:translate(-50%,-50%) scale(' + k.s + ')"><img src="' + esc(s.url) + '" draggable="false"></div>';
    });
    lay.innerHTML = hl;
    movePH();
    syncAudio();
  }
  function animK(it, t) {
    var d = Math.min(0.3, (it.end - it.start) / 3), p = Math.min(1, (t - it.start) / d), q = Math.min(1, (it.end - t) / d), r = { a: 1, s: 1, dy: 0 };
    if (it.anim === 'none') return r;
    r.a = Math.max(0, Math.min(p, q));
    if (it.anim === 'pop') r.s = 0.55 + 0.45 * Math.min(1, p);
    if (it.anim === 'slide') r.dy = 4 * (1 - Math.min(1, p));
    return r;
  }
  function textCSS(t, W) {
    var fs = t.size * W, c = t.color, span = '', box = 'font-size:' + fs.toFixed(1) + 'px;font-weight:' + t.weight + ';color:' + c + ';';
    if (t.style === 'shadow') box += 'text-shadow:0 ' + (fs * 0.04).toFixed(1) + 'px ' + (fs * 0.12).toFixed(1) + 'px rgba(0,0,0,.85);';
    else if (t.style === 'box') span = 'background:rgba(0,0,0,.66);padding:' + (fs * 0.16).toFixed(1) + 'px ' + (fs * 0.42).toFixed(1) + 'px;border-radius:' + (fs * 0.4).toFixed(1) + 'px;line-height:1.7;';
    else if (t.style === 'color') span = 'background:' + t.bg + ';padding:' + (fs * 0.16).toFixed(1) + 'px ' + (fs * 0.42).toFixed(1) + 'px;border-radius:' + (fs * 0.4).toFixed(1) + 'px;line-height:1.7;';
    else if (t.style === 'outline') box += '-webkit-text-stroke:' + (fs * 0.18).toFixed(1) + 'px #000;paint-order:stroke fill;';
    else if (t.style === 'neon') box += 'color:#fff;text-shadow:0 0 ' + (fs * 0.1).toFixed(1) + 'px ' + c + ',0 0 ' + (fs * 0.3).toFixed(1) + 'px ' + c + ',0 0 ' + (fs * 0.6).toFixed(1) + 'px ' + c + ';';
    return { box: box, span: span };
  }
  // moving text and stickers on the picture
  var mv = null;
  lay.addEventListener('pointerdown', function (e) {
    var el = e.target.closest('[data-id]'); if (!el) return;
    var f = find(el.dataset.id); if (!f) return;
    e.preventDefault();
    if (SEL !== f.item.id) { SEL = f.item.id; inspTab = ''; renderInsp(); renderTL(); }
    mv = { f: f, before: snap(), r: stage.getBoundingClientRect(), moved: false };
    lay.setPointerCapture(e.pointerId);
  });
  lay.addEventListener('pointermove', function (e) {
    if (!mv) return;
    mv.moved = true;
    mv.f.item.x = Math.min(1, Math.max(0, (e.clientX - mv.r.left) / mv.r.width));
    mv.f.item.y = Math.min(1, Math.max(0, (e.clientY - mv.r.top) / mv.r.height));
    renderPreview();
  });
  lay.addEventListener('pointerup', function () { if (mv && mv.moved) { hist.push(mv.before); fut = []; syncUndo(); save(); } mv = null; renderPreview(); });

  // audio tracks follow the playhead
  function syncAudio() {
    var keep = {};
    P.audio.forEach(function (a) {
      keep[a.id] = 1;
      var el = audios[a.id];
      if (!el) { el = audios[a.id] = new Audio(); el.preload = 'auto'; }
      if (el.getAttribute('src') !== a.url) el.src = a.url;
      var len = a.out - a.in, local = T - a.start, inside = local >= 0 && local < len;
      var v = a.volume;
      if (a.fade_in > 0 && local < a.fade_in) v *= Math.max(0, local / a.fade_in);
      if (a.fade_out > 0 && local > len - a.fade_out) v *= Math.max(0, (len - local) / a.fade_out);
      el.volume = Math.max(0, Math.min(1, v));
      if (playing && inside) {
        if (Math.abs(el.currentTime - (a.in + local)) > 0.3) try { el.currentTime = a.in + local; } catch (e) {}
        if (el.paused) el.play().catch(function () {});
      } else if (!el.paused) el.pause();
    });
    Object.keys(audios).forEach(function (k) { if (!keep[k]) { audios[k].pause(); delete audios[k]; } });
  }

  /* ---------- playback ---------- */
  function seek(t) { T = Math.max(0, Math.min(total(), t)); renderPreview(); $('ed-split').disabled = !clipAt(T); }
  function play() {
    if (!P.clips.length) return;
    if (T >= total() - 0.05) T = 0;
    playing = true; $('ed-play').textContent = '❚❚';
    var t0 = T, w0 = performance.now();
    (function tick() {
      if (!playing) return;
      T = t0 + (performance.now() - w0) / 1000;
      if (T >= total()) { T = total(); pause(); renderPreview(); return; }
      renderPreview();
      var x = T * PPS; if (x > tl.scrollLeft + tl.clientWidth - 40 || x < tl.scrollLeft) tl.scrollLeft = x - 60;
      clock = requestAnimationFrame(tick);
    })();
  }
  function pause() {
    playing = false; cancelAnimationFrame(clock); $('ed-play').textContent = '▶';
    slots.forEach(function (s) { if (!s.v.paused) s.v.pause(); });
    Object.keys(audios).forEach(function (k) { audios[k].pause(); });
  }
  function toggle() { playing ? pause() : play(); }
  $('ed-play').addEventListener('click', toggle);
  $('ed-start').addEventListener('click', function () { pause(); seek(0); tl.scrollLeft = 0; });
  $('ed-back').addEventListener('click', function () { pause(); seek(T - 1); });
  $('ed-fwd').addEventListener('click', function () { pause(); seek(T + 1); });
  window.addEventListener('resize', function () { if (P && document.body.classList.contains('ed-on')) { renderPreview(); renderTL(); } });

  /* ---------- export ---------- */
  $('ed-export').addEventListener('click', function () {
    if (!P.clips.length) { alert('הוסיפו לפחות קליפ אחד לציר'); return; }
    var b = this; b.disabled = true; pause();
    var pr = JSON.parse(snap());
    api('POST', '/api/jobs', { type: 'timeline', project: pr }).then(function (j) { exportJob = j.id; refreshJobs(); showExport(); })
      .catch(function (e) { alert(e.message); }).then(function () { b.disabled = false; });
  });
  function showExport() {
    var j = (window.JOBS || []).filter(function (x) { return x.id === exportJob; })[0], el = $('ed-exp');
    if (!j) { el.innerHTML = ''; return; }
    if (j.status === 'running' || j.status === 'queued') el.innerHTML = '<span>' + esc(j.message || 'בתור') + '</span><div class="prog"><i style="width:' + Math.round(j.progress * 100) + '%"></i></div>';
    else if (j.status === 'done') el.innerHTML = '<span class="ok">הסרטון מוכן</span><a class="btn" href="' + esc(j.url) + '?dl=1">הורדה</a><a class="btn" href="' + esc(j.url) + '" target="_blank">צפייה</a>';
    else el.innerHTML = '<span class="bad">' + esc(j.error || j.status) + '</span>';
  }

  window.EDITOR = {
    shown: function (on) {
      if (!on) { pause(); return; }
      if (!P) boot(); else { renderBin(); renderPreview(); renderTL(); }
    },
    jobs: function () { if (P) { var n = results().length; if (n !== media.length) renderBin(); } showExport(); },
    addResult: function (j) {
      var r = j.result || {};
      var m = { token: j.token, url: j.url, thumb: j.thumb, kind: 'video', name: j.title, info: { duration: r.duration || 0, width: r.width, height: r.height, has_audio: true } };
      var go = function () { add(m, 'clip'); };
      if (P) go(); else { boot(); var w = setInterval(function () { if (P) { clearInterval(w); go(); } }, 100); }
    },
    _state: function () { return { P: P, T: T, SEL: SEL, total: total() }; }
  };
})();
