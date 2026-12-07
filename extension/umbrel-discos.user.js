// ==UserScript==
// @name         Umbrel Servidor
// @description  Widget de discos y ventana de la app «Servidor» dentro de Umbrel. Solo lee.
// @version      0.2.0
// @match        *://umbrel.local/*
// @match        *://umbrel/*
// @run-at       document-idle
// @grant        none
// @downloadURL  https://raw.githubusercontent.com/vmsebas/umbrel-discos/main/extension/umbrel-discos.user.js
// @updateURL    https://raw.githubusercontent.com/vmsebas/umbrel-discos/main/extension/umbrel-discos.user.js
// ==/UserScript==

// Qué hace: cambia el aspecto del widget «Discos» de la pantalla principal y, al tocarlo,
// abre una ventana dentro de Umbrel (como «Uso en vivo») en vez de otra pestaña.
// De dónde saca los datos: del propio Umbrel (widget.data de la app vmsebas-discos), con la
// sesión que ya tienes abierta. No envía nada fuera ni cambia nada en el Umbrel.

(() => {
  'use strict'
  const WIDGET_ID = 'vmsebas-servidor:discos'
  const PUERTO = 4876
  const ETIQUETA = 'Discos'
  const TOKEN_KEY = 'umbrel-auth-token'
  let detalle = null
  let ventana = null

  // ---------- datos ----------
  async function pedir(input) {
    const token = localStorage.getItem(TOKEN_KEY)
    if (!token) return null
    const r = await fetch('/trpc/widget.data?input=' + encodeURIComponent(JSON.stringify(input)), {
      headers: {Authorization: 'Bearer ' + token},
    })
    if (!r.ok) return null
    const j = await r.json()
    let d = j && j.result && j.result.data
    if (d && d.json) d = d.json
    return d || null
  }
  async function cargar() {
    try {
      const d = (await pedir({widgetId: WIDGET_ID})) || (await pedir({json: {widgetId: WIDGET_ID}}))
      if (d && d.detalle) detalle = d.detalle
    } catch (e) {}
    pintarWidget()
  }

  // ---------- formato ----------
  const fmt = (x, d = 1) => x.toLocaleString('es-ES', {minimumFractionDigits: d, maximumFractionDigits: d})
  function tam(b) {
    if (b == null) return '—'
    for (const [u, f] of [['TB', 1e12], ['GB', 1e9], ['MB', 1e6]]) if (b >= f) { const v = b / f; return fmt(v, v >= 100 ? 0 : 1) + ' ' + u }
    return b + ' B'
  }
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]))
  const COLOR = {bien: '#3ecf8e', vigilar: '#f5b041', fallo: '#ff5c5c'}

  // ---------- estilos ----------
  const CSS = `
  .vd-host{position:relative}
  .vd-host>:not(.vd-w){visibility:hidden}
  .vd-w{position:absolute;inset:0;z-index:5;display:flex;flex-direction:column;justify-content:center;gap:6px;padding:12px 16px;color:#fff;font-size:13px;border-radius:inherit;cursor:pointer;text-align:left}
  .vd-r{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1fr) auto;align-items:center;gap:8px}
  .vd-n{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:600;opacity:.92}
  .vd-b{height:6px;border-radius:9px;background:rgba(255,255,255,.14);overflow:hidden}
  .vd-b>i{display:block;height:100%;border-radius:9px;background:#fff;opacity:.85}
  .vd-v{font-variant-numeric:tabular-nums;font-weight:600;opacity:.85;white-space:nowrap}
  .vd-p{font-size:11px;opacity:.6;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .vd-dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px;vertical-align:1px}
  .vd-ov{position:fixed;inset:0;z-index:2147483000;background:rgba(0,0,0,.45);backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px);display:flex;align-items:flex-start;justify-content:center;overflow:auto;padding:5vh 12px;font-family:inherit;color:#fff}
  .vd-dl{width:100%;max-width:760px;background:rgba(20,20,28,.72);border:1px solid rgba(255,255,255,.1);border-radius:28px;padding:26px 22px}
  .vd-h{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:14px}
  .vd-h h1{font-size:28px;font-weight:700;margin:0;letter-spacing:-.5px}
  .vd-if{width:min(1240px,100%);height:86vh;border:1px solid rgba(255,255,255,.1);border-radius:22px;background:#23282E;display:block}
  .vd-x{position:fixed;bottom:4vh;left:50%;transform:translateX(-50%);width:44px;height:44px;border-radius:50%;border:0;background:rgba(40,40,48,.9);color:#fff;font-size:20px;cursor:pointer}
  .vd-c{background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.08);border-radius:20px;padding:16px;margin-top:12px}
  .vd-ch{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}
  .vd-t{font-size:17px;font-weight:600}
  .vd-m{font-size:12px;opacity:.6;margin-top:2px}
  .vd-chip{font-size:12px;font-weight:600;padding:3px 10px;border-radius:99px;white-space:nowrap}
  .vd-big{height:9px;margin:14px 0 6px}
  .vd-cf{display:flex;justify-content:space-between;font-size:12px;opacity:.75}
  .vd-g{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;margin-top:12px}
  .vd-d{background:rgba(255,255,255,.05);border-radius:12px;padding:9px 11px}
  .vd-d b{display:block;font-size:15px;font-weight:600;font-variant-numeric:tabular-nums}
  .vd-d span{font-size:11px;opacity:.6}
  .vd-a{margin-top:10px;font-size:12px;color:#f5b041}
  .vd-f{font-size:12px;opacity:.5;text-align:center;margin-top:16px}
  .vd-f a{color:inherit}
  `
  function estilos() {
    if (document.getElementById('vd-css')) return
    const s = document.createElement('style')
    s.id = 'vd-css'
    s.textContent = CSS
    document.head.appendChild(s)
  }

  // ---------- widget de la pantalla principal ----------
  function contenedores() {
    // Umbrel pinta cada widget como: <div>[caja del widget][etiqueta con el nombre]</div>
    return [...document.querySelectorAll('div.desktop')]
      .filter((e) => e.childElementCount === 0 && e.textContent.trim() === ETIQUETA && e.previousElementSibling)
      .map((e) => e.previousElementSibling)
  }
  function resumenTexto(r) {
    if (!r) return ''
    if (r.estado === 'fallo') return 'Fallo'
    if (r.avisos) return r.avisos === 1 ? '1 aviso' : `${r.avisos} avisos`
    return 'Todo bien'
  }
  function htmlWidget(ancho) {
    const ds = detalle.discos
    const corto = ancho < 230
    const filas = ds.slice(0, 3).map((d) => {
      if (!d.conectado) return `<div class="vd-r"><span class="vd-n">${esc(d.nombre)}</span><span class="vd-p">desconectado</span><span class="vd-v" style="color:${COLOR.fallo}">!</span></div>`
      const color = d.estado === 'bien' ? '' : `style="background:${COLOR[d.estado]};opacity:1"`
      return `<div class="vd-r"><span class="vd-n">${esc(d.nombre)}</span><span class="vd-b"><i ${color} data-w="${Math.max(d.pct, 2)}"></i></span><span class="vd-v">${corto ? d.pct + ' %' : tam(d.libre)}</span></div>`
    })
    const temps = ds.map((d) => d.temperatura).filter((t) => typeof t === 'number')
    const r = detalle.resumen
    const t = temps.length ? ` · ${Math.min(...temps)}–${Math.max(...temps)} °C` : ''
    const pie = `<div class="vd-p"><span class="vd-dot" style="background:${COLOR[r.estado]}"></span>${resumenTexto(r)} · ${r.conectados}/${r.total}${corto ? '' : t}</div>`
    return filas.join('') + pie
  }
  function pintarWidget() {
    if (!detalle) return
    estilos()
    for (const caja of contenedores()) {
      caja.classList.add('vd-host')
      let w = caja.querySelector(':scope > .vd-w')
      if (!w) {
        w = document.createElement('div')
        w.className = 'vd-w'
        caja.appendChild(w)
      }
      const html = htmlWidget(caja.clientWidth)
      if (w.dataset.html !== html) {
        w.dataset.html = html
        w.innerHTML = html
        w.querySelectorAll('i[data-w]').forEach((i) => (i.style.width = i.dataset.w + '%'))
      }
    }
  }

  // ---------- ventana ----------
  function abrir() {
    if (ventana) return
    estilos()
    ventana = document.createElement('div')
    ventana.className = 'vd-ov'
    // La app entera dentro de Umbrel: misma máquina, otro puerto; la sesión de Umbrel vale.
    ventana.innerHTML = `<iframe class="vd-if" src="${location.protocol}//${location.hostname}:${PUERTO}/" title="Servidor"></iframe><button class="vd-x" aria-label="Cerrar">✕</button>`
    ventana.addEventListener('click', (e) => {
      if (e.target === ventana || e.target.closest('.vd-x')) return cerrar()
    })
    document.body.appendChild(ventana)
  }
  function cerrar() {
    if (ventana) ventana.remove()
    ventana = null
  }

  // ---------- eventos ----------
  // En fase de captura sobre document: se adelanta al clic de Umbrel, que abriría otra pestaña.
  document.addEventListener('click', (e) => {
    const caja = e.target.closest && e.target.closest('.vd-host')
    if (!caja) return
    e.preventDefault()
    e.stopImmediatePropagation()
    abrir()
  }, true)
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') cerrar() })

  // Umbrel redibuja la pantalla a menudo: volvemos a aplicar el widget cuando cambia.
  let pendiente = false
  new MutationObserver(() => {
    if (pendiente) return
    pendiente = true
    requestAnimationFrame(() => { pendiente = false; pintarWidget() })
  }).observe(document.body, {childList: true, subtree: true})

  cargar()
  setInterval(cargar, 30000)
})()
