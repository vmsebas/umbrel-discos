"""Umbrel Discos: capacidad (y más adelante salud) de los discos del Umbrel.

Solo biblioteca estándar. Solo lee: statvfs, /proc y /sys. Nunca escribe en los discos;
lo único que escribe es su propio estado en DATA_DIR (lista de discos vistos).
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

EXTERNAL = os.environ.get("DISCOS_EXTERNAL", "/mnt/external")
DATA_DIR = os.environ.get("DISCOS_DATA", "/data")
PROC = os.environ.get("DISCOS_PROC", "/proc")
SYS = os.environ.get("DISCOS_SYS", "/sys")
PORT = int(os.environ.get("DISCOS_PORT", "3000"))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
ESTADO = os.path.join(DATA_DIR, "estado.json")
INTERVALO_ACTIVIDAD = 5  # segundos

SECTOR = 512


# ---------- formato en español ----------

def num(x, dec=1):
    s = f"{x:,.{dec}f}"  # 1,234.5
    return s.replace(",", " ").replace(".", ",").replace(" ", ".")


def tam(b):
    """Bytes en unidades decimales (como los fabricantes): 1,9 TB, 250 GB."""
    for unidad, f in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6)):
        if b >= f:
            v = b / f
            return f"{num(v, 0 if v >= 100 else 1)} {unidad}"
    return f"{int(b)} B"


def velocidad(bps):
    if bps < 0.05e6:
        return "0 MB/s"
    return f"{num(bps / 1e6, 1)} MB/s"


# ---------- montajes y dispositivos ----------

def _unescape(s):
    # mountinfo escapa espacios y otros como \040
    out, i = "", 0
    while i < len(s):
        if s[i] == "\\" and i + 3 < len(s) and s[i + 1:i + 4].isdigit():
            out += chr(int(s[i + 1:i + 4], 8))
            i += 4
        else:
            out += s[i]
            i += 1
    return out


def montajes():
    """{punto_de_montaje: dispositivo} a partir de /proc/self/mountinfo."""
    res = {}
    try:
        with open(os.path.join(PROC, "self", "mountinfo")) as f:
            for linea in f:
                izq, _, der = linea.partition(" - ")
                campos = izq.split()
                dcho = der.split()
                if len(campos) < 5 or len(dcho) < 2:
                    continue
                res[_unescape(campos[4])] = dcho[1]
    except OSError:
        pass
    return res


def _leer(ruta):
    try:
        with open(ruta) as f:
            return f.read().strip()
    except OSError:
        return ""


def disco_de(dispositivo):
    """/dev/sdb1 -> 'sdb' (disco entero), usando /sys/class/block."""
    if not dispositivo.startswith("/dev/"):
        return None
    nombre = os.path.basename(os.path.realpath(dispositivo)) if os.path.exists(dispositivo) else os.path.basename(dispositivo)
    base = os.path.join(SYS, "class", "block", nombre)
    if not os.path.exists(base):
        return None
    if os.path.exists(os.path.join(base, "partition")):
        padre = os.path.basename(os.path.dirname(os.path.realpath(base)))
        return padre or None
    return nombre


def info_disco(disco):
    if not disco:
        return {}
    d = os.path.join(SYS, "block", disco)
    modelo = " ".join(x for x in (_leer(os.path.join(d, "device", "vendor")),
                                  _leer(os.path.join(d, "device", "model"))) if x)
    rot = _leer(os.path.join(d, "queue", "rotational"))
    tamano = _leer(os.path.join(d, "size"))
    return {
        "dispositivo": disco,
        "modelo": modelo,
        "tamano_disco": int(tamano) * SECTOR if tamano.isdigit() else None,
        # Ojo: por USB casi todo dice rotational=1; solo sirve como pista.
        "rotacional": rot == "1" if rot else None,
    }


def capacidad(ruta):
    st = os.statvfs(ruta)
    total = st.f_blocks * st.f_frsize
    libre = st.f_bavail * st.f_frsize
    usado = total - st.f_bfree * st.f_frsize
    return total, usado, libre


# ---------- actividad (/proc/diskstats) ----------

class Actividad:
    def __init__(self):
        self.prev = None
        self.t = None
        self.ritmos = {}
        self.lock = threading.Lock()

    def _leer(self):
        res = {}
        try:
            with open(os.path.join(PROC, "diskstats")) as f:
                for linea in f:
                    p = linea.split()
                    if len(p) >= 10:
                        res[p[2]] = (int(p[5]), int(p[9]))  # sectores leídos, escritos
        except OSError:
            pass
        return res

    def muestrear(self):
        ahora, datos = time.monotonic(), self._leer()
        with self.lock:
            if self.prev is not None and ahora > self.t:
                dt = ahora - self.t
                self.ritmos = {
                    k: ((v[0] - self.prev[k][0]) * SECTOR / dt, (v[1] - self.prev[k][1]) * SECTOR / dt)
                    for k, v in datos.items() if k in self.prev
                }
            self.prev, self.t = datos, ahora

    def de(self, disco):
        with self.lock:
            return self.ritmos.get(disco, (0.0, 0.0))

    def bucle(self):
        while True:
            self.muestrear()
            time.sleep(INTERVALO_ACTIVIDAD)


ACT = Actividad()


# ---------- estado guardado (discos vistos) ----------

LOCK_ESTADO = threading.Lock()


def leer_estado():
    try:
        with open(ESTADO) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"vistos": {}}


def guardar_estado(e):
    tmp = ESTADO + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(e, f, ensure_ascii=False, indent=1)
        os.replace(tmp, ESTADO)
    except OSError:
        pass


# ---------- salud (SMART) ----------
#
# Prudencia con el USB: una consulta por disco cada INTERVALO_SMART, nunca dos a la vez,
# con tiempo límite, solo lectura (`smartctl -a --json`), nunca autotests. El SSD del
# sistema queda fuera salvo DISCOS_SMART_SISTEMA=1, porque un fallo USB ahí tumba Umbrel.

import subprocess
import urllib.error
import urllib.request

import panel

DEV = os.environ.get("DISCOS_DEV", "/host-dev")
INTERVALO_SMART = int(os.environ.get("DISCOS_SMART_MIN", "30")) * 60
SMART_SISTEMA = os.environ.get("DISCOS_SMART_SISTEMA", "0") == "1"
SMART = {}          # disco ("sdb") -> datos
LOCK_SMART = threading.Lock()


def _attr(tabla, ident):
    for a in tabla:
        if a.get("id") == ident:
            return (a.get("raw") or {}).get("value")
    return None


def _autotest(j):
    """El último autotest SMART: {ok: True|False|None (cancelado), texto, horas, largo}, o None si no hay."""
    tabla = ((j.get("ata_smart_self_test_log") or {}).get("standard") or {}).get("table") or []
    if not tabla:
        return None
    t = tabla[0]
    st = t.get("status") or {}
    codigo = (st.get("value") or 0) >> 4      # nibble alto: resultado; bajo: % que faltaba
    ok = True if codigo == 0 else None if codigo in (1, 2, 15) else False
    return {"ok": ok, "texto": st.get("string", ""), "horas": t.get("lifetime_hours"),
            "largo": "xtended" in ((t.get("type") or {}).get("string") or "")}


def _atributos(j):
    """Tabla SMART completa con nombre en español, explicación y estado (bien/ojo/mal)."""
    res = []
    for a in (j.get("ata_smart_attributes") or {}).get("table") or []:
        ident = a.get("id")
        nombre, texto, critico = panel.ATRIBUTOS.get(ident, (a.get("name", "").replace("_", " "), "", False))
        raw = (a.get("raw") or {}).get("value")
        valor, umbral = a.get("value"), a.get("thresh") or 0
        estado = "mal" if umbral and valor is not None and valor <= umbral else \
            "ojo" if critico and raw else "bien"
        res.append({"id": ident, "nombre": nombre, "texto": texto, "valor": valor, "peor": a.get("worst"),
                    "umbral": umbral, "raw": raw, "estado": estado})
    return res


def _autotests(j):
    res = []
    for t in (((j.get("ata_smart_self_test_log") or {}).get("standard") or {}).get("table") or [])[:10]:
        st = t.get("status") or {}
        codigo = (st.get("value") or 0) >> 4
        res.append({"tipo": "largo" if "xtended" in ((t.get("type") or {}).get("string") or "") else "corto",
                    "ok": True if codigo == 0 else None if codigo in (1, 2, 15) else False,
                    "texto": st.get("string", ""), "horas": t.get("lifetime_hours")})
    return res


def _en_curso(j):
    """% hecho del autotest que está corriendo ahora, o None."""
    st = ((j.get("ata_smart_data") or {}).get("self_test") or {}).get("status") or {}
    if ((st.get("value") or 0) >> 4) == 15:
        return 100 - (st.get("remaining_percent") or 0)
    return None


def leer_smart(disco):
    ruta = os.path.join(DEV, disco)
    if not os.path.exists(ruta):
        return {"smart": "sin acceso"}
    for extra in (["-d", "sat"], []):
        try:
            p = subprocess.run(["smartctl", "--json", "-a", *extra, ruta],
                               capture_output=True, text=True, timeout=20)
            j = json.loads(p.stdout or "{}")
        except (subprocess.TimeoutExpired, ValueError, OSError):
            continue
        if "smart_status" not in j and "temperature" not in j:
            continue
        tabla = (j.get("ata_smart_attributes") or {}).get("table") or []
        return {
            "smart": "ok",
            "smart_ok": (j.get("smart_status") or {}).get("passed"),
            "modelo_real": j.get("model_name"),
            "ssd": j.get("rotation_rate") == 0,
            "temperatura": (j.get("temperature") or {}).get("current"),
            "horas": (j.get("power_on_time") or {}).get("hours"),
            "ciclos": _attr(tabla, 193),
            "reasignados": _attr(tabla, 5),
            "pendientes": _attr(tabla, 197),
            "incorregibles": _attr(tabla, 198),
            "crc": _attr(tabla, 199),
            "reportados": _attr(tabla, 187),
            "timeouts": _attr(tabla, 188),
            "serie": j.get("serial_number"),
            "autotest": _autotest(j),
            "atributos": _atributos(j),
            "autotests": _autotests(j),
            "autotest_curso": _en_curso(j),
            "smart_hora": int(time.time()),
        }
    return {"smart": "no disponible", "smart_hora": int(time.time())}


def bucle_smart():
    time.sleep(60)  # que el sistema termine de arrancar antes de la primera ronda
    while True:
        try:
            for d in leer_discos():
                disco = d.get("dispositivo")
                if not disco or not d.get("conectado"):
                    continue
                if d["papel"] == "sistema" and not SMART_SISTEMA:
                    continue
                datos = leer_smart(disco)
                with LOCK_SMART:
                    SMART[disco] = datos
                for texto in panel.registrar_smart(datos.get("serie") or d["nombre"], datos, d["nombre"]):
                    vig("/api/aviso-disco", json.dumps({"texto": texto}).encode())
                time.sleep(5)
        except Exception:
            pass
        time.sleep(INTERVALO_SMART)


def estado_smart(s, nombre, hist):
    """Reglas de PLAN.md §3. Devuelve (estado, avisos). `hist` guarda los últimos contadores."""
    if not s or s.get("smart") != "ok":
        return "bien", []
    est, avisos = "bien", []

    def peor(e, aviso):
        nonlocal est
        if ORDEN[e] > ORDEN[est]:
            est = e
        avisos.append(aviso)

    if s.get("smart_ok") is False:
        peor("fallo", "SMART dice que falla")
    t = s.get("temperatura")
    if t is not None:
        lim = (55, 70) if s.get("ssd") else (45, 55)
        if t >= lim[1]:
            peor("fallo", f"Muy caliente: {t} °C")
        elif t >= lim[0]:
            peor("vigilar", f"Caliente: {t} °C")
    prev = hist.get(nombre, {})
    r = s.get("reasignados")
    if r:
        if prev.get("reasignados") is not None and r > prev["reasignados"]:
            peor("fallo", f"Sectores reasignados en aumento: {r}")
        else:
            peor("vigilar", f"Sectores reasignados: {r}")
    for clave, texto in (("pendientes", "Sectores pendientes"), ("incorregibles", "Sectores incorregibles")):
        if s.get(clave):
            peor("fallo", f"{texto}: {s[clave]}")
    c = s.get("crc")
    if c is not None and prev.get("crc") is not None and c > prev["crc"]:
        peor("vigilar", "Errores de conexión en aumento (cable o adaptador)")
    ciclos = s.get("ciclos")
    if ciclos and ciclos >= CICLOS_LIMITE:
        peor("vigilar", f"Muchos ciclos de cabezal: {num(ciclos / 1e6, 1)} M")
    return est, avisos


# ---------- reglas ----------

ORDEN = {"bien": 0, "vigilar": 1, "fallo": 2}
CICLOS_LIMITE = 300000  # WD y la mayoría garantizan ~300.000 ciclos de carga del cabezal


def estado_espacio(libre, total):
    if not total:
        return "bien", None
    p = libre / total
    if p < 0.05:
        return "fallo", "Casi sin espacio libre"
    if p < 0.15:
        return "vigilar", "Poco espacio libre"
    return "bien", None


# ---------- lectura completa ----------

def ficha(nombre, papel, ruta, dispositivo):
    disco = disco_de(dispositivo) if dispositivo else None
    d = {"nombre": nombre, "papel": papel, "conectado": True, "ruta": ruta}
    d.update(info_disco(disco))
    try:
        total, usado, libre = capacidad(ruta)
    except OSError:
        d.update(conectado=False, estado="fallo", avisos=["No se puede leer"])
        return d
    lee, escribe = ACT.de(disco) if disco else (0.0, 0.0)
    est, aviso = estado_espacio(libre, total)
    with LOCK_SMART:
        s = dict(SMART.get(disco) or {})
    if s:
        d.update(s)
    elif papel == "sistema" and not SMART_SISTEMA:
        d["smart"] = "desactivado"
    with LOCK_ESTADO:
        e = leer_estado()
        base = e.setdefault("base", {})
        if s.get("smart") == "ok" and nombre not in base:
            # Valores de referencia: «en aumento» se mide contra la primera lectura.
            base[nombre] = {"reasignados": s.get("reasignados"), "crc": s.get("crc")}
            guardar_estado(e)
    est_s, avisos_s = estado_smart(s, nombre, base)
    avisos = ([aviso] if aviso else []) + avisos_s
    if ORDEN[est_s] > ORDEN[est]:
        est = est_s
    d.update({
        "total": total, "usado": usado, "libre": libre,
        # Igual que `df`: usado / (usado + disponible), redondeando hacia arriba.
        "pct": -(-usado * 100 // (usado + libre)) if (usado + libre) else 0,
        "lee_bps": lee, "escribe_bps": escribe,
        "actividad": "escribiendo" if escribe >= 0.05e6 else "leyendo" if lee >= 0.05e6 else "parado",
        "estado": est, "avisos": avisos,
    })
    return d


def suelto(disco):
    d = {"papel": "suelto", "conectado": True}
    d.update(info_disco(disco))
    d["nombre"] = d.get("modelo") or disco
    with LOCK_SMART:
        sm = dict(SMART.get(disco) or {})
    d.update(sm)
    with LOCK_ESTADO:
        base = leer_estado().get("base", {})
    est, avisos = estado_smart(sm, d["nombre"], base)
    d.update(estado=est, avisos=avisos, actividad="parado", lee_bps=0, escribe_bps=0)
    lee, escribe = ACT.de(disco)
    d.update(lee_bps=lee, escribe_bps=escribe,
             actividad="escribiendo" if escribe >= 0.05e6 else "leyendo" if lee >= 0.05e6 else "parado")
    return d


def leer_discos():
    mnt = montajes()
    discos = [ficha("SSD sistema", "sistema", DATA_DIR, mnt.get(DATA_DIR))]

    externos = []
    try:
        for n in sorted(os.listdir(EXTERNAL), key=str.lower):
            ruta = os.path.join(EXTERNAL, n)
            if ruta in mnt and os.path.isdir(ruta):
                externos.append(ficha(n, "externo", ruta, mnt[ruta]))
    except OSError:
        pass
    discos += externos

    # Discos conectados pero sin montar (uno de pruebas, uno nuevo): sin capacidad, con SMART.
    usados = {d.get("dispositivo") for d in discos}
    try:
        for n in sorted(os.listdir(os.path.join(SYS, "block"))):
            if n.startswith("sd") and n not in usados and "/usb" in os.path.realpath(os.path.join(SYS, "block", n)):
                discos.append(suelto(n))
    except OSError:
        pass

    with LOCK_ESTADO:
        e = leer_estado()
        vistos = e.setdefault("vistos", {})
        cambiado = False
        for d in externos:
            previo = vistos.get(d["nombre"], {})
            nuevo = {"modelo": d.get("modelo", ""), "total": d.get("total"), "visto": int(time.time())}
            if previo.get("modelo") != nuevo["modelo"] or previo.get("total") != nuevo["total"] \
                    or nuevo["visto"] - previo.get("visto", 0) > 3600:
                vistos[d["nombre"]] = nuevo
                cambiado = True
        if cambiado:
            guardar_estado(e)
        conectados = {d["nombre"] for d in externos}
        for n, v in sorted(vistos.items(), key=lambda kv: kv[0].lower()):
            if n not in conectados:
                discos.append({"nombre": n, "papel": "externo", "conectado": False,
                               "modelo": v.get("modelo", ""), "total": v.get("total"),
                               "visto": v.get("visto"), "estado": "fallo",
                               "avisos": ["Desconectado"]})
    return discos


def resumen(discos):
    peor = max((d["estado"] for d in discos), key=ORDEN.get, default="bien")
    avisos = sum(len(d.get("avisos", [])) for d in discos)
    conectados = sum(1 for d in discos if d["conectado"])
    return {"estado": peor, "avisos": avisos, "conectados": conectados, "total": len(discos)}


def texto_estado(r):
    if r["estado"] == "fallo":
        return "Fallo"
    if r["avisos"]:
        return "1 aviso" if r["avisos"] == 1 else f"{r['avisos']} avisos"
    return "Todo bien"


def widget(discos):
    """Widget vertical de Umbrel (three-stats): una columna por disco, como CPU/Memoria/Almacenamiento.

    Cada columna: icono, nombre del disco y espacio libre. Si un disco falta o tiene un aviso,
    el icono cambia a un triángulo. Además se envía `detalle` con todos los datos, que la
    interfaz de Umbrel ignora y que usa el panel de discos.
    """
    items = []
    for d in discos[:3]:
        if not d["conectado"]:
            items.append({"icon": "alert-triangle", "subtext": d["nombre"], "text": "Falta"})
            continue
        icono = "system-widget-storage" if d["papel"] == "sistema" else "database"
        if d["estado"] != "bien":
            icono = "alert-triangle"
        items.append({"icon": icono, "subtext": d["nombre"], "text": tam(d["libre"])})
    while len(items) < 3:
        items.append({"icon": "database-off", "subtext": "Sin disco", "text": "—"})
    # Umbrel exige "refresh" en la respuesta (lo pasa por ms()); sin él, el widget sale con guiones.
    return {"type": "three-stats", "refresh": "30s", "link": "", "items": items,
            "detalle": {"discos": discos, "resumen": resumen(discos), "hora": int(time.time())}}


# ---------- mapas de superficie (PLAN.md §10) ----------
#
# Los escaneos los hace un script en el host (mapa.sh) que escribe un CSV por disco en
# ~/mapas, montado aquí en solo lectura. Esta app solo los lee y los pinta.

MAPAS = os.environ.get("DISCOS_MAPAS", "/mapas")
COLUMNAS = ("tramo", "desde_GB", "hasta_GB", "segundos", "MB_s", "errores_lectura",
            "reasignados", "pendientes", "incorregibles", "temp_C")
LENTO = 0.9   # lento: por debajo del 90 % de la mediana de los tramos vecinos
VECINOS = 5
RECIENTES = 5  # tramos para la velocidad y el fin estimado «de ahora»


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _mediana(v):
    v = sorted(v)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def lista_mapas():
    try:
        nombres = sorted(n[:-4] for n in os.listdir(MAPAS) if n.endswith(".csv"))
    except OSError:
        return []
    res = []
    for n in nombres:
        ruta = os.path.join(MAPAS, n + ".csv")
        try:
            item = {"nombre": n, "modificado": int(os.path.getmtime(ruta))}
        except OSError:
            continue
        try:
            with open(os.path.join(MAPAS, n + ".json")) as f:
                meta = json.load(f)
            if isinstance(meta, dict):
                item.update({k: meta[k] for k in ("disco", "serie", "tipo_nombre", "inicio") if k in meta})
        except (OSError, ValueError):
            pass
        res.append(item)
    res.sort(key=lambda m: -m["modificado"])
    return res


def leer_mapa(nombre, ahora=None):
    """Lee <nombre>.csv (y <nombre>.json opcional) y calcula el color de cada tramo."""
    if not nombre or "/" in nombre or nombre.startswith("."):
        return None
    ruta = os.path.join(MAPAS, nombre + ".csv")
    try:
        with open(ruta, encoding="utf-8", errors="replace") as f:
            lineas = f.read().splitlines()
        mtime = os.path.getmtime(ruta)
    except OSError:
        return None
    meta = {}
    try:
        with open(os.path.join(MAPAS, nombre + ".json")) as f:
            meta = json.load(f) or {}
    except (OSError, ValueError):
        pass

    filas = []
    for linea in lineas:
        p = linea.strip().split(",")
        if len(p) != len(COLUMNAS) or not p[0].strip().isdigit():
            continue  # cabecera o línea a medio escribir
        f = {k: _num(v) for k, v in zip(COLUMNAS, p)}
        f["tramo"] = int(f["tramo"])
        filas.append(f)
    filas.sort(key=lambda f: f["tramo"])

    # Reasignados de partida: los del .json si los hay; si no, los del primer tramo.
    base = _num(meta.get("reasignados_inicio"))
    previo = base
    velocidades = [f["MB_s"] for f in filas]
    for i, f in enumerate(filas):
        vecinos = [v for v in velocidades[max(0, i - VECINOS):i + VECINOS + 1] if v]
        ref = _mediana(vecinos)
        motivos = []
        estado = "bien"
        if (f["errores_lectura"] or 0) > 0 or (f["pendientes"] or 0) > 0 or (f["incorregibles"] or 0) > 0:
            estado = "error"
            if f["errores_lectura"]:
                motivos.append(f"{int(f['errores_lectura'])} errores de lectura")
            if f["pendientes"]:
                motivos.append(f"{int(f['pendientes'])} sectores pendientes")
            if f["incorregibles"]:
                motivos.append(f"{int(f['incorregibles'])} incorregibles")
        r = f["reasignados"]
        if r is not None and previo is not None and r > previo:
            motivos.append(f"reasignados +{int(r - previo)}")
            if estado == "bien":
                estado = "aviso"
        if r is not None:
            previo = r if previo is None else max(previo, r)
        if ref and f["MB_s"] is not None and f["MB_s"] < ref * LENTO:
            motivos.append("lectura lenta")
            if estado == "bien":
                estado = "lento"
        f["estado"], f["motivos"] = estado, motivos

    # Tamaño del disco: del .json o, si no, lo que va leído.
    total_gb = _num(meta.get("total_GB"))
    if not total_gb and filas:
        total_gb = filas[-1]["hasta_GB"]
    tramo_gb = (filas[0]["hasta_GB"] - filas[0]["desde_GB"]) if filas else 10
    tramo_gb = tramo_gb or 10
    n_total = int(-(-total_gb // tramo_gb)) if total_gb else len(filas)
    n_total = max(n_total, (filas[-1]["tramo"] + 1) if filas else 0)
    leido_gb = sum(f["hasta_GB"] - f["desde_GB"] for f in filas)
    # Ritmo «ahora»: los últimos tramos completos (el último puede ser más corto), porque la
    # velocidad cambia con el puerto USB y con la posición en el disco.
    completos = [f for f in filas if abs((f["hasta_GB"] - f["desde_GB"]) - tramo_gb) < 0.01]
    segundos = [f["segundos"] for f in completos if f["segundos"]]
    seg_tramo = _mediana(segundos[-RECIENTES:]) if segundos else None
    vel_ahora = _mediana([f["MB_s"] for f in completos if f["MB_s"]][-RECIENTES:])
    terminado = bool(filas) and len(filas) >= n_total
    ahora = ahora or time.time()
    # «En marcha» si el CSV se ha escrito hace poco (margen para pausas por temperatura).
    margen = max(900, 3 * (seg_tramo or 300))
    en_marcha = not terminado and (ahora - mtime) < margen
    restantes = max(0, n_total - len(filas))
    fin = mtime + restantes * seg_tramo if (seg_tramo and restantes and en_marcha) else None

    cuenta = {k: 0 for k in ("bien", "lento", "aviso", "error")}
    for f in filas:
        cuenta[f["estado"]] += 1
    temps = [f["temp_C"] for f in filas if f["temp_C"] is not None]
    reas = [f["reasignados"] for f in filas if f["reasignados"] is not None]
    vel = [v for v in velocidades if v]
    return {
        "nombre": nombre,
        "disco": meta.get("disco") or nombre,
        "tramo_GB": tramo_gb,
        "total_GB": total_gb,
        "tramos_total": n_total,
        "tramos_leidos": len(filas),
        "leido_GB": leido_gb,
        "pct": round(100 * len(filas) / n_total, 1) if n_total else 0,
        "estado": "terminado" if terminado else "en marcha" if en_marcha else "parado",
        "actualizado": int(mtime),
        "fin_estimado": int(fin) if fin else None,
        "seg_tramo": seg_tramo,
        "cuenta": cuenta,
        "velocidad": {"ahora": vel_ahora, "media": sum(vel) / len(vel), "min": min(vel), "max": max(vel)} if vel else None,
        "temperatura": {"ahora": temps[-1], "max": max(temps)} if temps else None,
        "reasignados": {"inicio": int(base if base is not None else reas[0]), "ahora": int(max(reas))} if reas else None,
        "errores": sum(int(f["errores_lectura"] or 0) for f in filas),
        "pendientes": int(filas[-1]["pendientes"] or 0) if filas else 0,
        "tramos": [[f["tramo"], f["desde_GB"], f["hasta_GB"], f["MB_s"], f["temp_C"],
                    f["reasignados"], f["estado"], f["motivos"], f["segundos"]] for f in filas],
    }


# ---------- app Servidor: pieza vigilante y panel (PLAN.md §12) ----------

VIGILANTE = os.environ.get("DISCOS_VIGILANTE", "")       # p. ej. http://vmsebas-servidor_vigilante_1:3001
TOKEN = os.environ.get("DISCOS_TOKEN", "")
_VIG_CACHE = {}


def vig(ruta, cuerpo=None, ttl=15):
    """Pide algo a la pieza vigilante. GET con caché corta; POST con el token. None si no responde."""
    if not VIGILANTE:
        return None
    if cuerpo is None:
        c = _VIG_CACHE.get(ruta)
        if c and time.monotonic() - c[0] < ttl:
            return c[1]
    req = urllib.request.Request(VIGILANTE + ruta, method="GET" if cuerpo is None else "POST",
                                 data=None if cuerpo is None else cuerpo,
                                 headers={"Content-Type": "application/json", "X-Token": TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            datos = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            datos = json.loads(e.read() or b"{}")
        except ValueError:
            datos = {"error": f"error {e.code}"}
        datos["_codigo"] = e.code
    except (OSError, ValueError):
        return None
    if cuerpo is None:
        _VIG_CACHE[ruta] = (time.monotonic(), datos)
    else:
        _VIG_CACHE.clear()
    return datos


def _temps_24h(historial, nombre):
    res = []
    for linea in historial or []:
        for parte in linea.strip().split(";")[1:-1]:
            k, _, v = parte.partition("=")
            if k == nombre:
                try:
                    res.append(float(v))
                except ValueError:
                    pass
    return res[-24 * 60:][::10]


def _eventos_vig(lineas):
    res = []
    for linea in lineas or []:
        try:
            t = time.mktime(time.strptime(linea[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        texto = linea[20:].strip()
        nivel = "error" if any(x in texto for x in ("APAGANDO", "corte", "error")) else \
            "aviso" if any(x in texto for x in ("sin red", "aviso", "pausa", "Wi-Fi: apago", "reinicio")) else "info"
        if texto.startswith("Wi-Fi: sin red (fallo") and not texto.endswith("(fallo 1)"):
            continue    # un apunte por corte, no uno cada 2 minutos
        res.append({"t": int(t), "nivel": nivel, "texto": texto})
    return res


def datos_panel():
    discos = CACHE.get()
    est = vig("/api/estado") or {}
    rev = (vig("/api/revisiones", ttl=300) or {}).get("plan") or []
    vnombre = {x.get("disco"): x.get("nombre") for x in est.get("discos", [])}
    filas, diags = [], []
    for d in discos:
        f = {k: d.get(k) for k in ("nombre", "papel", "modelo", "conectado", "estado", "pct", "libre", "total",
                                   "temperatura", "reasignados", "horas", "ciclos", "actividad", "dispositivo",
                                   "serie", "tamano_disco", "visto")}
        if d.get("papel") == "suelto" and vnombre.get(d.get("dispositivo")):
            f["nombre"] = vnombre[d["dispositivo"]]
        meta = panel.pruebas_de(d.get("serie"), d.get("modelo_real") or d.get("modelo") or "")
        mapa = leer_mapa(meta["id"]) if meta else None
        sub = panel.subidas(d.get("serie") or d.get("nombre"))
        f["subidas"] = sub
        f["diag"] = panel.diagnostico(d, sub, mapa, meta)
        diags.append(f["diag"])
        f["tira"] = panel.tira(mapa)
        if mapa:
            f["prueba"] = {"id": mapa["nombre"], "tipo": (meta or {}).get("tipo_nombre") or "Lectura",
                           "estado": mapa["estado"], "pct": mapa["pct"], "fin": mapa["fin_estimado"],
                           "veredicto": (meta or {}).get("veredicto"), "fecha": (meta or {}).get("inicio") or mapa["actualizado"]}
        f["temps"] = _temps_24h(est.get("historial"), vnombre.get(d.get("dispositivo")) or d.get("nombre"))
        filas.append(f)
    eventos = sorted(panel.diario(30) + _eventos_vig(est.get("eventos")), key=lambda e: -e["t"])[:12]
    nombre_serie = {f.get("serie"): f["nombre"] for f in filas if f.get("serie")}
    for r in rev:
        r["nombre"] = nombre_serie.get(r.get("serie")) or r.get("modelo")
    return {"discos": filas, "frase": panel.frase(diags), "diario": eventos, "revisiones": rev,
            "cpu": est.get("cpu"), "nivel": est.get("nivel"), "wifi": (est.get("wifi") or {}).get("red"),
            "vigilante": bool(est), "hora": int(time.time())}


def ficha_disco(clave):
    """Todo lo de un disco para su ficha. Si el SMART tiene más de 2 minutos, lo relee."""
    for d in CACHE.get():
        if clave not in (d.get("serie"), d.get("nombre")):
            continue
        disco = d.get("dispositivo")
        if d.get("conectado") and disco and not (d["papel"] == "sistema" and not SMART_SISTEMA) \
                and time.time() - (d.get("smart_hora") or 0) > 120:
            datos = leer_smart(disco)
            with LOCK_SMART:
                SMART[disco] = datos
            d = dict(d, **datos)
        k = d.get("serie") or d.get("nombre")
        meta = panel.pruebas_de(d.get("serie"), d.get("modelo_real") or d.get("modelo") or "")
        mapa = leer_mapa(meta["id"]) if meta else None
        campos = ("nombre", "papel", "modelo", "modelo_real", "serie", "conectado", "total", "libre", "pct",
                  "temperatura", "horas", "ciclos", "reasignados", "pendientes", "incorregibles", "smart",
                  "atributos", "autotests", "autotest_curso", "dispositivo", "smart_hora")
        f = {c: d.get(c) for c in campos}
        f["diag"] = panel.diagnostico(d, panel.subidas(k), mapa, meta)
        f["historial"] = panel.historial(k)
        f["mapa"] = mapa["nombre"] if mapa else None
        return f
    return None


# ---------- caché ----------

class Cache:
    def __init__(self, ttl=4):
        self.ttl, self.t, self.v = ttl, 0, None
        self.lock = threading.Lock()

    def get(self):
        with self.lock:
            if self.v is None or time.monotonic() - self.t > self.ttl:
                self.v, self.t = leer_discos(), time.monotonic()
            return self.v


CACHE = Cache()


# ---------- servidor HTTP ----------

class H(BaseHTTPRequestHandler):
    server_version = "UmbrelDiscos"

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        cuerpo = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        ruta = urlparse(self.path).path
        if ruta == "/widgets/discos":
            return self._json(widget(CACHE.get()))
        if ruta == "/api/discos":
            discos = CACHE.get()
            return self._json({"discos": discos, "resumen": resumen(discos), "hora": int(time.time())})
        if ruta == "/api/panel":
            return self._json(datos_panel())
        if ruta == "/api/disco":
            f = ficha_disco((parse_qs(urlparse(self.path).query).get("clave") or [""])[0])
            return self._json(f) if f else self._json({"error": "No encuentro ese disco."}, 404)
        if ruta.startswith("/api/vig/") and ruta[8:] in ("/estado", "/pruebas", "/revisiones"):
            r = vig("/api" + ruta[8:], ttl=3)
            return self._json(r) if r is not None else self._json({"error": "La parte que vigila no responde."}, 503)
        if ruta.startswith("/fuentes/") and ruta.endswith(".woff2") and "/" not in ruta[9:]:
            return self._estatico(ruta[1:], "font/woff2")
        if ruta == "/api/mapas":
            return self._json({"mapas": lista_mapas()})
        if ruta == "/api/mapa":
            m = leer_mapa((parse_qs(urlparse(self.path).query).get("nombre") or [""])[0])
            return self._json(m) if m else self._json({"error": "no existe"}, 404)
        if ruta == "/salud":
            return self._json({"ok": True})
        paginas = {"/": "app.html", "/clasica": "index.html", "/mapa": "mapa.html", "/mapa.html": "mapa.html"}
        if ruta in paginas:
            try:
                with open(os.path.join(STATIC, paginas[ruta]), "rb") as f:
                    cuerpo = f.read()
            except OSError:
                return self._json({"error": "sin interfaz"}, 500)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)
            return
        self._json({"error": "no existe"}, 404)

    def _estatico(self, rel, tipo):
        try:
            with open(os.path.join(STATIC, rel), "rb") as f:
                cuerpo = f.read()
        except OSError:
            return self._json({"error": "no existe"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", tipo)
        self.send_header("Cache-Control", "max-age=86400")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path.startswith("/api/vig/"):
            # Solo desde la propia página (fetch con esta cabecera); un formulario de otra web no puede ponerla.
            if self.headers.get("X-Requested-With") != "servidor":
                return self._json({"error": "sin permiso"}, 403)
            n = int(self.headers.get("Content-Length", "0") or 0)
            r = vig("/api" + u.path[8:], self.rfile.read(min(n, 10000)) or b"{}")
            if r is None:
                return self._json({"error": "La parte que vigila no responde."}, 503)
            return self._json(r, r.pop("_codigo", 200))
        if u.path == "/api/olvidar":
            nombre = (parse_qs(u.query).get("nombre") or [""])[0]
            with LOCK_ESTADO:
                e = leer_estado()
                if nombre in e.get("vistos", {}) and not os.path.ismount(os.path.join(EXTERNAL, nombre)):
                    del e["vistos"][nombre]
                    guardar_estado(e)
            CACHE.v = None
            return self._json({"ok": True})
        self._json({"error": "no existe"}, 404)


def main():
    ACT.muestrear()
    threading.Thread(target=ACT.bucle, daemon=True).start()
    threading.Thread(target=bucle_smart, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()


if __name__ == "__main__":
    main()
