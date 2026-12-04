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


# ---------- reglas ----------

ORDEN = {"bien": 0, "vigilar": 1, "fallo": 2}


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
    d.update({
        "total": total, "usado": usado, "libre": libre,
        # Igual que `df`: usado / (usado + disponible), redondeando hacia arriba.
        "pct": -(-usado * 100 // (usado + libre)) if (usado + libre) else 0,
        "lee_bps": lee, "escribe_bps": escribe,
        "actividad": "escribiendo" if escribe >= 0.05e6 else "leyendo" if lee >= 0.05e6 else "parado",
        "estado": est, "avisos": [aviso] if aviso else [],
    })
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
        if ruta == "/salud":
            return self._json({"ok": True})
        if ruta in ("/", "/index.html"):
            try:
                with open(os.path.join(STATIC, "index.html"), "rb") as f:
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

    def do_POST(self):
        u = urlparse(self.path)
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
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()


if __name__ == "__main__":
    main()
