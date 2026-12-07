"""Pruebas de superficie de discos (lectura y escritura) para la app Servidor. PLAN.md §12.

Corre dentro de la pieza «vigilante» (privileged, pid: host). La pieza web solo pide cosas;
todas las salvaguardas se comprueban aquí, justo antes de empezar y antes de cada tramo:

- nunca el disco del sistema;
- escritura: nunca con algo montado, y con el número de serie escrito por la persona;
- nunca un disco que ya está en una prueba (nuestra o un proceso del equipo).

Cada prueba deja /mapas/<id>.csv (mismo formato que mapa.sh) y /mapas/<id>.json (estado).
"""

import json
import os
import re
import subprocess
import threading
import time

MAPAS = os.environ.get("VIG_MAPAS", "/mapas")
PROC = os.environ.get("VIG_PROC", "/proc")
SYS = os.environ.get("VIG_SYS", "/sys")
DEV = os.environ.get("VIG_DEV", "/dev")
TRAMO_MB = 10240
TEMP_PARA, TEMP_SIGUE = 55, 45
CABECERA = "tramo,desde_GB,hasta_GB,segundos,MB_s,errores_lectura,reasignados,pendientes,incorregibles,temp_C"
TIPOS = {
    "lectura": {"nombre": "Lectura", "borra": False, "patrones": []},
    "escritura": {"nombre": "Escritura rápida", "borra": True, "patrones": ["0xaa"]},
    "escritura_completa": {"nombre": "Escritura completa", "borra": True,
                           "patrones": ["0xaa", "0x55", "0xff", "0x00"]},
}


def _leer(ruta):
    try:
        with open(ruta) as f:
            return f.read().strip()
    except OSError:
        return ""


def _correr(cmd, timeout=30):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


# ---------- equipo ----------

class Equipo:
    """Lo que la prueba necesita saber del equipo. Separado para poder probarlo sin discos."""

    def discos(self):
        """[sdX] de los discos USB."""
        res = []
        base = os.path.join(SYS, "block")
        for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            if d.startswith("sd") and "/usb" in os.path.realpath(os.path.join(base, d)):
                res.append(d)
        return res

    def info(self, disco):
        """{modelo, serie, bytes} por smartctl -i (no despierta discos dormidos: -n standby)."""
        info = {"modelo": "", "serie": "", "bytes": 0}
        for extra in ([], ["-d", "sat"]):
            _, out = _correr(["smartctl", "-i", *extra, f"{DEV}/{disco}"], timeout=20)
            for linea in out.splitlines():
                k, _, v = linea.partition(":")
                v = v.strip()
                if k in ("Device Model", "Model Number", "Product") and not info["modelo"]:
                    info["modelo"] = v
                elif k == "Serial Number":
                    info["serie"] = v
            if info["serie"]:
                break
        tam = _leer(os.path.join(SYS, "block", disco, "size"))
        info["bytes"] = int(tam) * 512 if tam.isdigit() else 0
        return info

    def smart(self, disco):
        """{reasignados, pendientes, incorregibles, temp, horas} o {}."""
        for extra in ([], ["-d", "sat"]):
            _, out = _correr(["smartctl", "-A", *extra, f"{DEV}/{disco}"], timeout=20)
            v = {}
            for linea in out.splitlines():
                p = linea.split()
                if len(p) >= 10 and p[0].isdigit():
                    crudo = re.match(r"\d+", p[9])
                    if crudo:
                        v[int(p[0])] = int(crudo.group())
            if v:
                return {"reasignados": v.get(5), "pendientes": v.get(197), "incorregibles": v.get(198),
                        "temp": v.get(194) or v.get(190), "horas": v.get(9)}
        return {}

    def particiones(self, disco):
        base = os.path.join(SYS, "block", disco)
        return [p for p in sorted(os.listdir(base)) if p.startswith(disco)] if os.path.isdir(base) else []

    def montajes(self):
        """Dispositivos montados en el equipo (no en el contenedor): /proc/1/mountinfo."""
        res = set()
        try:
            with open(os.path.join(PROC, "1", "mountinfo")) as f:
                for linea in f:
                    der = linea.partition(" - ")[2].split()
                    if len(der) >= 2 and der[1].startswith("/dev/"):
                        res.add(os.path.basename(der[1]))
        except OSError:
            pass
        return res

    def carpetas(self, disco):
        """Particiones del disco montadas en el equipo: [{part, destino, usado (bytes)}]."""
        res = []
        try:
            with open(os.path.join(PROC, "1", "mountinfo")) as f:
                lineas = f.readlines()
        except OSError:
            return res
        vistas = set()
        for linea in lineas:
            izq, _, der = linea.partition(" - ")
            izq, der = izq.split(), der.split()
            if len(izq) < 5 or len(der) < 2 or not der[1].startswith("/dev/"):
                continue
            part = os.path.basename(der[1])
            if not part.startswith(disco) or part in vistas:
                continue
            vistas.add(part)
            destino = izq[4].replace("\\040", " ")
            try:
                st = os.statvfs(os.path.join(PROC, "1", "root") + destino)
                usado = (st.f_blocks - st.f_bfree) * st.f_frsize
            except OSError:
                usado = None
            res.append({"part": part, "destino": destino, "usado": usado})
        return res

    def desmontar(self, part):
        """Desmonta la partición en el equipo (todas sus carpetas), sin apagar el disco."""
        _correr(["nsenter", "-t", "1", "-m", "--", "umount", "-A", f"/dev/{part}"], timeout=60)

    def ocupado_fuera(self, disco, serie):
        """True si un proceso del equipo (no nuestro) usa el disco: mapa.sh, badblocks, dd…"""
        nuestro = os.getpid()
        for pid in os.listdir(PROC):
            if not pid.isdigit() or int(pid) == nuestro:
                continue
            try:
                with open(f"{PROC}/{pid}/cmdline", "rb") as f:
                    cmd = f.read().replace(b"\0", b" ").decode(errors="replace")
            except OSError:
                continue
            if not cmd or "pruebas.py" in cmd or "vigilancia.py" in cmd:
                continue
            if re.search(rf"/dev/{disco}\b", cmd) or (serie and serie in cmd and ("mapa" in cmd or "badblocks" in cmd or "dd " in cmd)):
                return True
        return False


# ---------- pruebas ----------

def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "disco"


VACIO = 1024 ** 3   # por debajo de 1 GB usado, un disco montado cuenta como vacío


def _gb(b):
    return f"{b / 1024 ** 3:.0f} GB" if b >= 1024 ** 3 else f"{b / 1024 ** 2:.0f} MB"


def _carpeta(destino):
    return destino.rstrip("/").rsplit("/", 1)[-1] or destino


class Pruebas:
    def __init__(self, equipo=None, disco_sistema=lambda: None, evento=print, dormir=time.sleep):
        self.eq = equipo or Equipo()
        self.disco_sistema = disco_sistema
        self.evento = evento
        self.dormir = dormir
        self.lock = threading.Lock()
        self.hilos = {}       # id -> hilo
        self.ordenes = {}     # id -> "pausar" | "parar"
        self.procesos = {}    # id -> Popen en curso
        os.makedirs(MAPAS, exist_ok=True)
        self._marcar_paradas()

    # --- estado en disco ---

    def _ruta(self, pid, ext):
        return os.path.join(MAPAS, f"{pid}.{ext}")

    def leer(self, pid):
        try:
            with open(self._ruta(pid, "json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _guardar(self, p):
        tmp = self._ruta(p["id"], "json.tmp")
        with open(tmp, "w") as f:
            json.dump(p, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self._ruta(p["id"], "json"))

    def todas(self):
        res = []
        for n in os.listdir(MAPAS) if os.path.isdir(MAPAS) else []:
            if n.endswith(".json"):
                p = self.leer(n[:-5])
                if p and p.get("tipo"):
                    res.append(p)
        return sorted(res, key=lambda p: -p.get("inicio", 0))

    def _marcar_paradas(self):
        """Tras un reinicio, lo que estaba en marcha queda «parada»: no se reanuda sola."""
        for p in self.todas():
            if p.get("estado") in ("en marcha", "pausada"):
                p["estado"] = "parada"
                p["nota"] = "Se paró al reiniciar. Puedes reanudarla desde el último tramo."
                self._guardar(p)

    # --- discos y salvaguardas ---

    def en_prueba(self, serie):
        with self.lock:
            for pid, h in self.hilos.items():
                if h.is_alive() and (self.leer(pid) or {}).get("serie") == serie:
                    return pid
        return None

    def lista(self):
        """Discos USB con lo que se puede hacer en cada uno y por qué no."""
        sistema = self.disco_sistema()
        montados = self.eq.montajes()
        res = []
        for d in self.eq.discos():
            info = self.eq.info(d)
            item = {"disco": d, **info}
            nombres = {d, *self.eq.particiones(d)}
            item["montado"] = bool(nombres & montados)
            item["sistema"] = d == sistema
            if d == sistema:
                item.update(lectura=False, escritura=False, motivo="Disco del sistema: un fallo en él apaga Umbrel.")
            elif self.en_prueba(info["serie"]) or self.eq.ocupado_fuera(d, info["serie"]):
                item.update(lectura=False, escritura=False, motivo="Ya hay una prueba en marcha en este disco.")
            elif item["montado"]:
                motivo = self._por_que_no_desmontar(d)
                item["carpetas"] = [_carpeta(c["destino"]) for c in self.eq.carpetas(d)]
                item.update(lectura=True, escritura=not motivo, motivo=motivo)
            else:
                item.update(lectura=True, escritura=True, motivo="")
            res.append(item)
        return res

    def _buscar(self, serie):
        for d in self.eq.discos():
            if self.eq.info(d)["serie"] == serie:
                return d
        return None

    def _comprobar(self, serie, tipo, confirmacion):
        """Devuelve (disco, None) o (None, motivo). Se llama al empezar y al reanudar."""
        if tipo not in TIPOS:
            return None, "Tipo de prueba desconocido."
        if not serie:
            return None, "Falta el disco."
        d = self._buscar(serie)
        if not d:
            return None, "No encuentro ese disco conectado."
        if d == self.disco_sistema():
            return None, "Es el disco del sistema: no se prueba."
        if self.en_prueba(serie) or self.eq.ocupado_fuera(d, serie):
            return None, "Ya hay una prueba en marcha en este disco."
        if TIPOS[tipo]["borra"]:
            montado = {d, *self.eq.particiones(d)} & self.eq.montajes()
            if montado:
                motivo = self._por_que_no_desmontar(d)
                if motivo:
                    return None, motivo
            if (confirmacion or "").strip() != serie:
                return None, "El número de serie no coincide."
            if montado:
                # Solo un disco vacío y con la serie ya confirmada: se desmonta aquí, sin apagarlo.
                for c in self.eq.carpetas(d):
                    self.eq.desmontar(c["part"])
                quedan = [_carpeta(c["destino"]) for c in self.eq.carpetas(d)]
                if quedan or {d, *self.eq.particiones(d)} & self.eq.montajes():
                    return None, (f"No se pudo desmontar «{', '.join(quedan) or d}»: algo lo está usando. "
                                  "Cierra lo que tenga abierto en esa carpeta y vuelve a probar.")
                self.evento(f"Desmontado {d} para la prueba de escritura")
        return d, None

    def _por_que_no_desmontar(self, d):
        """'' si el disco montado se puede desmontar para escribir; si no, el motivo.

        Solo discos externos casi vacíos: Almacen, Copias o cualquiera con datos siguen prohibidos."""
        carpetas = self.eq.carpetas(d)
        if not carpetas:
            return "Escritura bloqueada: está montado y no sé dónde."
        for c in carpetas:
            if "/external/" not in c["destino"]:
                return "Escritura bloqueada: está montado fuera de los discos externos."
            if c["usado"] is None:
                return "Escritura bloqueada: está montado y no puedo ver si tiene datos."
            if c["usado"] >= VACIO:
                return f"Escritura bloqueada: está montado y tiene datos ({_gb(c['usado'])} en «{_carpeta(c['destino'])}»)."
        return ""

    # --- órdenes ---

    def empezar(self, serie, tipo, confirmacion=""):
        d, error = self._comprobar(serie, tipo, confirmacion)
        if error:
            return {"error": error}
        info = self.eq.info(d)
        ahora = int(time.time())
        pid = f"{_slug(info['modelo'])}-{_slug(serie)}-{tipo}-{time.strftime('%Y%m%d-%H%M', time.localtime(ahora))}"
        total_mb = info["bytes"] // 1048576
        p = {"id": pid, "tipo": tipo, "tipo_nombre": TIPOS[tipo]["nombre"], "disco": info["modelo"] or d,
             "serie": serie, "total_GB": round(total_mb / 1024, 2), "inicio": ahora, "estado": "en marcha",
             "fase": "smart_antes", "siguiente_mb": 0, "tramos": [], "nota": ""}
        with open(self._ruta(pid, "csv"), "w") as f:
            f.write(CABECERA + "\n")
        self._guardar(p)
        self.evento(f"Prueba «{p['tipo_nombre']}» empezada en {p['disco']} ({serie})")
        self._lanzar(pid)
        return {"ok": True, "id": pid}

    def reanudar(self, pid, confirmacion=""):
        p = self.leer(pid)
        if not p or p.get("estado") not in ("parada", "pausada"):
            return {"error": "Esa prueba no se puede reanudar."}
        _, error = self._comprobar(p["serie"], p["tipo"], confirmacion)
        if error:
            return {"error": error}
        p.update(estado="en marcha", nota="")
        self._guardar(p)
        self.evento(f"Prueba reanudada en {p['disco']}")
        self._lanzar(pid)
        return {"ok": True}

    def pausar(self, pid):
        return self._orden(pid, "pausar")

    def parar(self, pid):
        return self._orden(pid, "parar")

    def _orden(self, pid, orden):
        with self.lock:
            h = self.hilos.get(pid)
            if not h or not h.is_alive():
                return {"error": "Esa prueba no está en marcha."}
            self.ordenes[pid] = orden
            proc = self.procesos.get(pid)
        if proc and proc.poll() is None:
            proc.terminate()
        return {"ok": True}

    def _lanzar(self, pid):
        h = threading.Thread(target=self._correr, args=(pid,), daemon=True)
        with self.lock:
            self.ordenes.pop(pid, None)
            self.hilos[pid] = h
        h.start()

    # --- motor ---

    def _correr(self, pid):
        p = self.leer(pid)
        try:
            self._fases(p)
        except Exception as e:  # noqa: BLE001
            p = self.leer(pid) or p
            p.update(estado="error", nota=f"Error: {e}")
            self._guardar(p)
            self.evento(f"Prueba en {p.get('disco')} con error: {e}")
        finally:
            with self.lock:
                self.procesos.pop(pid, None)

    def _detenida(self, p):
        orden = self.ordenes.pop(p["id"], None)
        if orden:
            p["estado"] = "pausada" if orden == "pausar" else "parada"
            p["nota"] = "Pausada. Puedes reanudarla." if orden == "pausar" else "Parada por ti."
            self._guardar(p)
            self.evento(f"Prueba en {p['disco']} {p['estado']}")
            return True
        return False

    def _fases(self, p):
        d = self._buscar(p["serie"])
        if not d:
            raise RuntimeError("el disco ya no está conectado")
        if p["fase"] == "smart_antes":
            p["smart_antes"] = self.eq.smart(d)
            p["fase"] = "superficie"
            self._guardar(p)
        if p["fase"] == "superficie":
            if not self._superficie(p):
                return
            p["fase"] = "smart_despues"
            self._guardar(p)
        if p["fase"] == "smart_despues":
            p["smart_despues"] = self.eq.smart(d)
            p["veredicto"], p["motivo"] = veredicto(p)
            p.update(fase="hecha", estado="terminada", fin=int(time.time()))
            self._guardar(p)
            self.evento(f"Prueba «{p['tipo_nombre']}» en {p['disco']} terminada: {p['veredicto']}. {p['motivo']}")

    def _superficie(self, p):
        total_mb = int(p["total_GB"] * 1024)
        patrones = TIPOS[p["tipo"]]["patrones"]
        n = p["siguiente_mb"] // TRAMO_MB
        mb = p["siguiente_mb"]
        while mb < total_mb:
            if self._detenida(p):
                return False
            d = self._buscar(p["serie"])
            if not d:
                raise RuntimeError("el disco ya no está conectado")
            if patrones and {d, *self.eq.particiones(d)} & self.eq.montajes():
                raise RuntimeError("alguien ha montado el disco: escritura parada")
            self._esperar_temperatura(p, d)
            cuenta = min(TRAMO_MB, total_mb - mb)
            t0 = time.monotonic()
            errores = self._tramo(p["id"], d, mb, cuenta, patrones)
            if errores is None:      # parada o pausa a mitad de tramo: se repite entero
                if self._detenida(p):
                    return False
                continue
            seg = max(1, round(time.monotonic() - t0))
            pasadas = 2 * len(patrones) if patrones else 1
            s = self.eq.smart(d)
            fila = [n, mb // 1024, (mb + cuenta) // 1024, seg, f"{cuenta * pasadas / seg:.1f}", errores,
                    s.get("reasignados", ""), s.get("pendientes", ""), s.get("incorregibles", ""), s.get("temp", "")]
            with open(self._ruta(p["id"], "csv"), "a") as f:
                f.write(",".join("" if x is None else str(x) for x in fila) + "\n")
            n += 1
            mb += cuenta
            p["siguiente_mb"] = mb
            p["actualizado"] = int(time.time())
            self._guardar(p)
        return True

    def _tramo(self, pid, d, mb, cuenta, patrones):
        """Errores del tramo, o None si se paró a mitad."""
        if patrones:
            bloque = 4096
            primero = mb * 1048576 // bloque
            ultimo = (mb + cuenta) * 1048576 // bloque - 1
            cmd = ["badblocks", "-w", "-b", str(bloque), "-c", "256"]
            for t in patrones:
                cmd += ["-t", t]
            cmd += [f"{DEV}/{d}", str(ultimo), str(primero)]
        else:
            cmd = ["dd", f"if={DEV}/{d}", "of=/dev/null", "bs=1M", f"skip={mb}", f"count={cuenta}",
                   "iflag=direct", "conv=noerror"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        with self.lock:
            self.procesos[pid] = proc
        out, err = proc.communicate()
        with self.lock:
            self.procesos.pop(pid, None)
        if pid in self.ordenes:
            return None
        if patrones:
            return sum(1 for linea in out.splitlines() if linea.strip().isdigit())
        return sum(1 for linea in err.splitlines() if "error" in linea.lower())

    def _esperar_temperatura(self, p, d):
        t = self.eq.smart(d).get("temp")
        if not t or t < TEMP_PARA:
            return
        self.evento(f"{p['disco']}: pausa por temperatura ({t} °C)")
        p["nota"] = f"En pausa por temperatura ({t} °C): sigue al bajar de {TEMP_SIGUE} °C."
        self._guardar(p)
        while (self.eq.smart(d).get("temp") or 0) >= TEMP_SIGUE:
            if p["id"] in self.ordenes:
                return
            self.dormir(120)
        p["nota"] = ""
        self._guardar(p)


def veredicto(p):
    """(«apto» | «vigilar» | «retirar», motivo en palabras) a partir del CSV y del SMART antes/después."""
    errores, filas = 0, []
    try:
        with open(os.path.join(MAPAS, p["id"] + ".csv")) as f:
            for linea in f.read().splitlines()[1:]:
                c = linea.split(",")
                if len(c) == 10 and c[0].isdigit():
                    filas.append(c)
                    errores += int(c[5] or 0)
    except OSError:
        pass
    a, d = p.get("smart_antes") or {}, p.get("smart_despues") or {}
    if errores or (d.get("pendientes") or 0) > 0 or (d.get("incorregibles") or 0) > 0:
        malos = [int(c[1]) for c in filas if int(c[5] or 0) > 0]
        donde = f" hacia los {malos[0] * 1.073741824 / 1000:.2f} TB".replace(".", ",") if malos else ""
        return "retirar", f"{errores} errores{donde}; pendientes {d.get('pendientes') or 0}."
    sube = (d.get("reasignados") or 0) - (a.get("reasignados") or 0)
    if sube > 0:
        return "vigilar", f"Sin errores, pero los sectores reasignados subieron {sube} durante la prueba."
    return "apto", "Sin errores y sin cambios en SMART."
