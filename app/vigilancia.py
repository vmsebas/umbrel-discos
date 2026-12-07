"""Umbrel Vigilancia: temperaturas de la Raspberry y de los discos, con avisos y corte seguro.

Solo biblioteca estándar. A diferencia de Discos, esta app SÍ actúa sobre el equipo:
para pruebas (badblocks), duerme el disco de pruebas y, como último recurso, apaga la Pi.
Por eso corre con privileged y pid: host (ver docker-compose.yml y PLAN.md §9).

Prudencia con el USB: nunca lee SMART del SSD del sistema; el disco de pruebas se lee
cada minuto y los demás cada MINUTOS_OTROS; usa «-n standby» para no despertar discos.
"""

import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA = os.environ.get("VIG_DATA", "/data")
PROC = os.environ.get("VIG_PROC", "/proc")
SYS = os.environ.get("VIG_SYS", "/sys")
DEV = os.environ.get("VIG_DEV", "/dev")
TERMICO = os.environ.get("VIG_TERMICO", "/sys/class/thermal/thermal_zone0/temp")
RAIZ_UMBREL = os.environ.get("VIG_RAIZ_UMBREL", "/home/umbrel/umbrel")
PORT = int(os.environ.get("VIG_PORT", "3000"))
CICLO = int(os.environ.get("VIG_CICLO", "60"))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static-vigilancia")
CONFIG = os.path.join(DATA, "config.json")
REGISTRO = os.path.join(DATA, "temperaturas.csv")
EVENTOS = os.path.join(DATA, "eventos.log")

# Fuentes: WD Red 0-65 °C; WD Blue 3,5" y Toshiba MD04 0-60 °C; la Pi 5 frena a 80 y 85 °C.
POR_DEFECTO = {
    "cpu": [70, 80, 85],
    "hdd": [50, 55, 60],
    "ssd": [60, 65, 70],
    "lecturas_corte": 2,
    "lecturas_apagar": 5,
    "disco_pruebas": "Pruebas",
    "minutos_otros": 5,
    "saltar_modelos": ["WDS250G2B0A"],
    "simulacro": True,
    "kuma_url": "",
    "wifi_vigia": True,
}
NIVELES = ["bien", "aviso", "corte", "apagar"]


# ---------- configuración ----------

LOCK = threading.Lock()


def leer_config():
    c = dict(POR_DEFECTO)
    try:
        with open(CONFIG) as f:
            c.update(json.load(f))
    except (OSError, ValueError):
        pass
    return c


def guardar_config(c):
    tmp = CONFIG + ".tmp"
    with open(tmp, "w") as f:
        json.dump(c, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CONFIG)


def evento(texto):
    linea = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {texto}\n"
    print(linea, end="", flush=True)
    try:
        with open(EVENTOS, "a") as f:
            f.write(linea)
        if os.path.getsize(EVENTOS) > 1_000_000:
            with open(EVENTOS) as f:
                resto = f.readlines()[-2000:]
            with open(EVENTOS, "w") as f:
                f.writelines(resto)
    except OSError:
        pass


# ---------- lectura del equipo ----------

def _leer(ruta):
    try:
        with open(ruta) as f:
            return f.read().strip()
    except OSError:
        return ""


def temp_cpu():
    v = _leer(TERMICO)
    return round(int(v) / 1000) if v.lstrip("-").isdigit() else None


def _unescape(s):
    return re.sub(r"\\(\d{3})", lambda m: chr(int(m.group(1), 8)), s)


def montajes_host():
    """[(punto, dispositivo)] del equipo (no del contenedor): /proc/1/mountinfo con pid: host."""
    res = []
    try:
        with open(os.path.join(PROC, "1", "mountinfo")) as f:
            for linea in f:
                izq, _, der = linea.partition(" - ")
                c, d = izq.split(), der.split()
                if len(c) >= 5 and len(d) >= 2:
                    res.append((_unescape(c[4]), d[1]))
    except OSError:
        pass
    return res


def disco_de(nombre_dev):
    """'sda1' -> 'sda' por /sys/class/block."""
    base = os.path.join(SYS, "class", "block", nombre_dev)
    if not os.path.exists(base):
        return None
    if os.path.exists(os.path.join(base, "partition")):
        return os.path.basename(os.path.dirname(os.path.realpath(base)))
    return nombre_dev


def disco_sistema(mnt):
    """Disco que guarda los datos de Umbrel (el punto de montaje más largo que contiene RAIZ_UMBREL)."""
    mejor = None
    for punto, dev in mnt:
        if dev.startswith("/dev/") and (RAIZ_UMBREL == punto or RAIZ_UMBREL.startswith(punto.rstrip("/") + "/") or punto == "/"):
            if mejor is None or len(punto) > len(mejor[0]):
                mejor = (punto, dev)
    return disco_de(os.path.basename(mejor[1])) if mejor else None


def discos_usb():
    """[(disco, modelo)] de los discos conectados por USB."""
    res = []
    for d in sorted(os.listdir(os.path.join(SYS, "block"))):
        if not d.startswith("sd"):
            continue
        if "/usb" not in os.path.realpath(os.path.join(SYS, "block", d)):
            continue
        modelo = " ".join(x for x in (_leer(f"{SYS}/block/{d}/device/vendor"), _leer(f"{SYS}/block/{d}/device/model")) if x)
        res.append((d, modelo))
    return res


def particiones(disco):
    base = os.path.join(SYS, "block", disco)
    return [p for p in sorted(os.listdir(base)) if p.startswith(disco)] if os.path.isdir(base) else []


def etiqueta(disco):
    for p in particiones(disco) or [disco]:
        try:
            r = subprocess.run(["blkid", "-o", "value", "-s", "LABEL", f"{DEV}/{p}"],
                               capture_output=True, text=True, timeout=10)
            if r.stdout.strip():
                return r.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def montado(disco, mnt):
    nombres = {disco, *particiones(disco)}
    return any(os.path.basename(dev) in nombres for _, dev in mnt if dev.startswith("/dev/"))


def temp_smart(disco):
    """(temperatura, es_ssd) | ('dormido', None) | (None, None). No despierta discos."""
    for extra in ([], ["-d", "sat"]):
        try:
            r = subprocess.run(["smartctl", "-n", "standby", "-i", "-A", *extra, f"{DEV}/{disco}"],
                               capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return None, None
        out = r.stdout
        if r.returncode & 2 and re.search(r"standby|sleep", out, re.I):
            return "dormido", None
        t = None
        for linea in out.splitlines():
            p = linea.split()
            if len(p) >= 10 and p[0] in ("194", "190") and p[9].isdigit():
                t = int(p[9]); break
            m = re.match(r"(Current Drive Temperature|Temperature):\s+(\d+)", linea)
            if m:
                t = int(m.group(2)); break
        if t:
            return t, "Solid State" in out
    return None, None


# ---------- acciones ----------

def parar_pruebas(c):
    if c["simulacro"]:
        evento("SIMULACRO: pararía badblocks"); return
    for pid in os.listdir(PROC):
        if pid.isdigit() and _leer(f"{PROC}/{pid}/comm") == "badblocks":
            try:
                os.kill(int(pid), 15); evento(f"badblocks (pid {pid}) parado por temperatura")
            except OSError as e:
                evento(f"no se pudo parar badblocks {pid}: {e}")


def dormir(disco, nombre, c, mnt):
    if not (nombre == c["disco_pruebas"] or not montado(disco, mnt)):
        return
    if c["simulacro"]:
        evento(f"SIMULACRO: dormiría {nombre} ({disco})"); return
    subprocess.run(["sync"], timeout=60)
    r = subprocess.run(["hdparm", "-y", f"{DEV}/{disco}"], capture_output=True, timeout=30)
    evento(f"{nombre} ({disco}) dormido por temperatura" if r.returncode == 0 else f"no se pudo dormir {nombre}")


def apagar(c, texto):
    parar_pruebas(c)
    if c["simulacro"]:
        evento(f"SIMULACRO: apagaría la Raspberry ({texto})"); return
    evento(f"APAGANDO la Raspberry por temperatura: {texto}")
    subprocess.run(["sync"], timeout=60)
    time.sleep(5)
    # Apagado ordenado del equipo (systemd del host), como el botón «Apagar» de Umbrel.
    subprocess.run(["nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--", "systemctl", "poweroff"], timeout=60)


def avisar_kuma(url, nivel, texto, maxt):
    if not url:
        return
    base = url.split("?")[0]
    q = urllib.parse.urlencode({"status": "up" if nivel == 0 else "down", "msg": texto, "ping": maxt or 0})
    try:
        urllib.request.urlopen(f"{base}?{q}", timeout=10).read()
    except Exception as e:  # noqa: BLE001
        evento(f"no se pudo avisar a Uptime Kuma: {e}")


# ---------- vigilancia ----------

class Vigilante:
    def __init__(self):
        self.seguidas = {}     # clave -> lecturas seguidas por encima de corte / apagar
        self.ultimo = {}       # disco -> lectura más reciente
        self.estado = {"hora": 0, "nivel": "bien", "cpu": None, "discos": [], "mensajes": []}
        self.vuelta = 0

    def _contar(self, clave, encima):
        self.seguidas[clave] = self.seguidas.get(clave, 0) + 1 if encima else 0
        return self.seguidas[clave]

    def _evaluar(self, clave, nombre, t, lim, c, mensajes):
        a, co, ap = lim
        nc = self._contar(clave + ":corte", t >= co)
        na = self._contar(clave + ":apagar", t >= ap)
        if na >= c["lecturas_apagar"]:
            mensajes.append(f"{nombre} {t} °C ≥ {ap} (apagar)"); return 3
        if nc >= c["lecturas_corte"]:
            mensajes.append(f"{nombre} {t} °C ≥ {co} (corte)"); return 2
        if t >= a:
            mensajes.append(f"{nombre} {t} °C ≥ {a} (aviso)"); return 1
        return 0

    def ronda(self):
        c = leer_config()
        mnt = montajes_host()
        sistema = disco_sistema(mnt)
        nivel, mensajes, maxt, cortar = 0, [], 0, []
        cpu = temp_cpu()
        if cpu is not None:
            maxt = cpu
            nivel = max(nivel, self._evaluar("cpu", "Raspberry", cpu, c["cpu"], c, mensajes))
        discos = []
        for disco, modelo in discos_usb():
            if disco == sistema or any(m in modelo for m in c["saltar_modelos"]):
                discos.append({"nombre": "SSD sistema", "disco": disco, "modelo": modelo, "temp": None, "nota": "sin SMART (protección)"})
                continue
            nombre = etiqueta(disco) or modelo or disco
            leer = nombre == c["disco_pruebas"] or self.vuelta % max(1, int(c["minutos_otros"])) == 0
            if leer:
                t, ssd = temp_smart(disco)
                self.ultimo[disco] = {"t": t, "ssd": ssd, "hora": int(time.time())}
            else:
                u = self.ultimo.get(disco, {})
                t, ssd = None, None
            d = {"nombre": nombre, "disco": disco, "modelo": modelo, "temp": t,
                 "leido": self.ultimo.get(disco, {}).get("hora")}
            if t == "dormido":
                d["temp"], d["nota"] = None, "dormido"
                self._contar(disco + ":corte", False); self._contar(disco + ":apagar", False)
            elif isinstance(t, int):
                maxt = max(maxt, t)
                n = self._evaluar(disco, nombre, t, c["ssd"] if ssd else c["hdd"], c, mensajes)
                if n == 2:
                    cortar.append((disco, nombre))
                nivel = max(nivel, n)
            elif leer:
                d["nota"] = "sin lectura"
            else:
                d["temp"] = (self.estado_disco(disco) or {}).get("temp")
                d["nota"] = "lectura anterior"
            discos.append(d)
        if nivel >= 2:
            parar_pruebas(c)
            for disco, nombre in cortar:
                dormir(disco, nombre, c, mnt)
        resumen = " · ".join([f"Pi {cpu} °C"] + [f"{d['nombre']} {d['temp']} °C" for d in discos if d.get("temp")])
        texto = ("; ".join(mensajes) + " | " if mensajes else "") + resumen
        if nivel >= 1:
            evento(texto)
        self._registrar(cpu, discos, nivel)
        avisar_kuma(c["kuma_url"], nivel, texto, maxt)
        with LOCK:
            self.estado = {"hora": int(time.time()), "nivel": NIVELES[nivel], "cpu": cpu, "discos": discos,
                           "mensajes": mensajes, "simulacro": c["simulacro"], "texto": texto}
        self.vuelta += 1
        if nivel >= 3:
            apagar(c, texto)

    def estado_disco(self, disco):
        for d in self.estado.get("discos", []):
            if d.get("disco") == disco:
                return d
        return None

    def _registrar(self, cpu, discos, nivel):
        fila = [time.strftime("%Y-%m-%d %H:%M:%S"), f"Pi={cpu}"] + \
               [f"{d['nombre']}={d['temp'] if d.get('temp') is not None else d.get('nota', '')}" for d in discos] + [NIVELES[nivel]]
        try:
            with open(REGISTRO, "a") as f:
                f.write(";".join(map(str, fila)) + "\n")
            if os.path.getsize(REGISTRO) > 5_000_000:
                with open(REGISTRO) as f:
                    resto = f.readlines()[-20000:]
                with open(REGISTRO, "w") as f:
                    f.writelines(resto)
        except OSError:
            pass

    def bucle(self):
        time.sleep(int(os.environ.get("VIG_ESPERA_INICIAL", "30")))
        while True:
            inicio = time.monotonic()
            try:
                self.ronda()
            except Exception as e:  # noqa: BLE001
                evento(f"error en la ronda: {e}")
            time.sleep(max(5, CICLO - (time.monotonic() - inicio)))


VIG = Vigilante()


# ---------- vigilante del Wi-Fi (PLAN.md §11) ----------
#
# La Pi va por Wi-Fi y a veces se queda asociada sin pasar datos (6-12-2026: 12 h sin red).
# Cada WIFI_CICLO comprueba si hay red desde el espacio de red del equipo y, si no la hay,
# reconecta, apaga y enciende el Wi-Fi y, como último recurso, reinicia la Pi. No depende
# del simulacro (que es solo para las temperaturas); se desactiva con «wifi_vigia»: false.

WIFI_CICLO = int(os.environ.get("VIG_WIFI_CICLO", "120"))
WIFI_DIR = os.environ.get("VIG_WIFI_DIR", "/wifi-vigia")
WIFI_REGISTRO = os.path.join(WIFI_DIR, "registro.log")
HOST = ["nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--"]
RED_HOST = ["nsenter", "-t", "1", "-n", "--"]
REINICIO_TRAS = 10           # fallos seguidos (unos 20 min)
UPTIME_MIN = 6 * 3600        # como mucho un reinicio cada 6 h


def _correr(cmd, timeout=30):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def analisis_en_marcha(proc=None):
    """True si hay un escaneo de disco en marcha (badblocks o un mapa.sh): no se reinicia."""
    proc = proc or PROC
    if PRUEBAS is not None and any(h.is_alive() for h in PRUEBAS.hilos.values()):
        return True
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        if _leer(f"{proc}/{pid}/comm") == "badblocks":
            return True
        try:
            with open(f"{proc}/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        if "mapa.sh" in cmd:
            return True
    return False


class WifiVigia:
    def __init__(self, correr=_correr, uptime=None, en_marcha=analisis_en_marcha):
        self.correr = correr
        self.uptime = uptime or (lambda: float((_leer(f"{PROC}/uptime") or "0").split()[0]))
        self.en_marcha = en_marcha
        self.fallos = 0
        self.estado = {"red": None, "fallos": 0, "hora": 0, "pasivo": False}

    def apuntar(self, texto):
        evento("Wi-Fi: " + texto)
        try:
            os.makedirs(WIFI_DIR, exist_ok=True)
            with open(WIFI_REGISTRO, "a") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {texto}\n")
        except OSError:
            pass

    def hay_red(self):
        _, rutas = self.correr(RED_HOST + ["ip", "route"])
        gw = next((l.split()[2] for l in rutas.splitlines() if l.startswith("default") and len(l.split()) > 2), None)
        for h in [x for x in (gw, "1.1.1.1", "8.8.8.8") if x]:
            if self.correr(RED_HOST + ["ping", "-c", "1", "-W", "3", h], timeout=10)[0] == 0:
                return True
        return False

    def ahorro_energia_off(self):
        """Quita el ahorro de energía del Wi-Fi (causa típica de cortes en la Pi)."""
        _, out = self.correr(HOST + ["nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active"])
        for linea in out.splitlines():
            nombre, _, dev = linea.rpartition(":")
            if dev == "wlan0" and nombre:
                nombre = nombre.replace("\\:", ":")
                ok = self.correr(HOST + ["nmcli", "connection", "modify", nombre, "802-11-wireless.powersave", "2"])[0] == 0
                self.apuntar("ahorro de energía del Wi-Fi quitado" if ok else "no se pudo quitar el ahorro de energía")
                return

    def ronda(self, activo=True):
        # Mientras siga el vigilante antiguo del host (temporizador en /etc), este solo mira.
        pasivo = self.correr(HOST + ["systemctl", "is-active", "-q", "wifi-vigia.timer"])[0] == 0
        red = self.hay_red()
        if red:
            if self.fallos:
                self.apuntar(f"red recuperada tras {self.fallos} fallos")
            self.fallos = 0
        else:
            self.fallos += 1
            self.apuntar(f"sin red (fallo {self.fallos})" + (" — solo miro: sigue el vigilante antiguo" if pasivo else ""))
            if activo and not pasivo:
                self.actuar()
        self.estado = {"red": red, "fallos": self.fallos, "hora": int(time.time()), "pasivo": pasivo, "activo": activo}

    def actuar(self):
        f = self.fallos
        if f == 2:
            self.apuntar("reconecto wlan0")
            self.correr(HOST + ["nmcli", "device", "reconnect", "wlan0"], timeout=60)
        elif f >= 4 and (f - 4) % 3 == 0:
            self.apuntar("apago y enciendo el Wi-Fi")
            self.correr(HOST + ["nmcli", "radio", "wifi", "off"])
            time.sleep(5)
            self.correr(HOST + ["nmcli", "radio", "wifi", "on"])
        if f >= REINICIO_TRAS:
            if self.uptime() < UPTIME_MIN:
                if f == REINICIO_TRAS:
                    self.apuntar("no reinicio: la Pi lleva menos de 6 h encendida")
            elif self.en_marcha():
                if f == REINICIO_TRAS:
                    self.apuntar("no reinicio: hay un análisis de disco en marcha")
            else:
                self.apuntar("reinicio la Pi")
                subprocess.run(["sync"], timeout=60)
                self.correr(HOST + ["systemctl", "reboot"], timeout=60)

    def bucle(self):
        time.sleep(int(os.environ.get("VIG_ESPERA_INICIAL", "30")))
        try:
            self.ahorro_energia_off()
        except Exception as e:  # noqa: BLE001
            evento(f"Wi-Fi: error al quitar el ahorro de energía: {e}")
        while True:
            try:
                self.ronda(leer_config().get("wifi_vigia", True))
            except Exception as e:  # noqa: BLE001
                evento(f"Wi-Fi: error en la ronda: {e}")
            time.sleep(WIFI_CICLO)


WIFI = WifiVigia()


# ---------- pruebas de discos y revisiones SMART (PLAN.md §12) ----------

import pruebas as _pruebas  # noqa: E402

TOKEN = os.environ.get("VIG_TOKEN", "")
REVISIONES = os.path.join(DATA, "revisiones.json")
DIAS_REVISION = 30
HORAS_NOCHE = range(2, 6)    # el SMART largo empieza de madrugada


def _sistema():
    return disco_sistema(montajes_host())


PRUEBAS = None


def pruebas():
    global PRUEBAS
    if PRUEBAS is None:
        PRUEBAS = _pruebas.Pruebas(disco_sistema=_sistema, evento=evento)
    return PRUEBAS


class Revisiones:
    """Autotest SMART largo de cada disco una vez al mes, de madrugada y de uno en uno.

    Nunca el disco del sistema ni un disco en prueba. El autotest lo hace el propio disco por
    dentro (no se transfieren datos), pero se lanza con `smartctl -t long`, que por eso vive aquí
    y no en la pieza web, que solo lee.
    """

    def __init__(self, equipo=None, ahora=time.time, hora=lambda: time.localtime().tm_hour):
        self.eq = equipo or _pruebas.Equipo()
        self.ahora, self.hora = ahora, hora

    def leer(self):
        try:
            with open(REVISIONES) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def guardar(self, r):
        tmp = REVISIONES + ".tmp"
        with open(tmp, "w") as f:
            json.dump(r, f, ensure_ascii=False, indent=1)
        os.replace(tmp, REVISIONES)

    def candidatos(self):
        sistema = _sistema()
        res = []
        for d in self.eq.discos():
            if d == sistema:
                continue
            info = self.eq.info(d)
            if not info["serie"] or any(m in info["modelo"] for m in leer_config()["saltar_modelos"]):
                continue
            res.append((d, info))
        return res

    def plan(self):
        """[{disco, serie, ultima, proxima}] para enseñar «Próximas revisiones»."""
        r = self.leer()
        res = []
        for d, info in self.candidatos():
            ultima = (r.get(info["serie"]) or {}).get("hecha")
            res.append({"disco": d, "modelo": info["modelo"], "serie": info["serie"], "ultima": ultima,
                        "proxima": (ultima + DIAS_REVISION * 86400) if ultima else None})
        return sorted(res, key=lambda x: x["proxima"] or 0)

    def ronda(self):
        if self.hora() not in HORAS_NOCHE:
            return None
        r = self.leer()
        hoy = time.strftime("%Y-%m-%d", time.localtime(self.ahora()))
        if r.get("_ultimo_dia") == hoy:
            return None     # una al día como mucho
        for x in self.plan():
            if x["proxima"] and x["proxima"] > self.ahora():
                continue
            if pruebas().en_prueba(x["serie"]) or self.eq.ocupado_fuera(x["disco"], x["serie"]):
                continue
            ok = subprocess.run(["smartctl", "-t", "long", f"{DEV}/{x['disco']}"], capture_output=True,
                                timeout=30).returncode & 0x7 == 0
            r[x["serie"]] = {"hecha": int(self.ahora()), "ok": ok, "modelo": x["modelo"]}
            r["_ultimo_dia"] = hoy
            self.guardar(r)
            evento(f"SMART largo {'empezado' if ok else 'no se pudo empezar'} en {x['modelo']} ({x['serie']})")
            return x["serie"]
        return None

    def bucle(self):
        while True:
            try:
                self.ronda()
            except Exception as e:  # noqa: BLE001
                evento(f"error en revisiones: {e}")
            time.sleep(1800)


REV = Revisiones()


# ---------- web ----------

def autotest_ahora(serie, tipo):
    """Autotest SMART corto o largo pedido desde la ficha. Nunca el del sistema ni un disco ocupado."""
    p = pruebas()
    d = p._buscar(serie)
    if not d:
        return {"error": "No encuentro ese disco conectado."}
    if d == _sistema():
        return {"error": "Es el disco del sistema: no se le piden autotests."}
    if p.en_prueba(serie) or p.eq.ocupado_fuera(d, serie):
        return {"error": "Tiene una prueba en marcha: espera a que acabe."}
    orden = "short" if tipo == "corto" else "long"
    ok = False
    for extra in ([], ["-d", "sat"]):
        r = subprocess.run(["smartctl", "-t", orden, *extra, f"{DEV}/{d}"], capture_output=True, text=True, timeout=30)
        if "has begun" in r.stdout.lower():
            ok = True
            break
    if not ok:
        return {"error": "El disco no aceptó el autotest (puede que ya tenga uno en marcha)."}
    if tipo == "largo":
        rv = REV.leer()
        rv[serie] = {"hecha": int(time.time()), "ok": True, "modelo": p.eq.info(d)["modelo"]}
        REV.guardar(rv)
    evento(f"Autotest SMART {tipo} pedido en {d} ({serie})")
    return {"ok": True, "minutos": 2 if tipo == "corto" else None}


def widget():
    with LOCK:
        e = dict(VIG.estado)
    calientes = [d for d in e.get("discos", []) if isinstance(d.get("temp"), int)]
    mas = max(calientes, key=lambda d: d["temp"]) if calientes else None
    textos = {"bien": "Todo bien", "aviso": "Aviso", "corte": "Corte", "apagar": "Apagando"}
    sub = textos.get(e.get("nivel"), "—") + (" (simulacro)" if e.get("simulacro") and e.get("nivel") != "bien" else "")
    items = [
        {"icon": "cpu", "subtext": "Raspberry", "text": f"{e['cpu']} °C" if e.get("cpu") is not None else "—"},
        {"icon": "temperature", "subtext": mas["nombre"] if mas else "Discos", "text": f"{mas['temp']} °C" if mas else "—"},
        {"icon": "shield-check" if e.get("nivel") == "bien" else "alert-triangle", "subtext": "Vigilancia", "text": sub},
    ]
    return {"type": "three-stats", "refresh": "30s", "link": "", "items": items}


def ultimas(ruta, n):
    try:
        with open(ruta) as f:
            return f.readlines()[-n:]
    except OSError:
        return []


class Web(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        ruta = urllib.parse.urlparse(self.path).path
        if ruta == "/widgets/vigilancia":
            return self._json(widget())
        if ruta == "/api/estado":
            with LOCK:
                e = dict(VIG.estado)
            c = leer_config()
            c["kuma_url"] = "configurada" if c.get("kuma_url") else ""
            e["config"] = c
            e["eventos"] = ultimas(EVENTOS, 30)
            e["historial"] = ultimas(REGISTRO, 24 * 60)
            e["wifi"] = dict(WIFI.estado)
            e["wifi"]["registro"] = ultimas(WIFI_REGISTRO, 15)
            return self._json(e)
        if ruta == "/api/pruebas":
            return self._json({"discos": pruebas().lista(), "pruebas": pruebas().todas()})
        if ruta == "/api/revisiones":
            return self._json({"plan": REV.plan()})
        if ruta in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as f:
                b = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        self.send_error(404)

    def do_POST(self):
        ruta = urllib.parse.urlparse(self.path).path
        if TOKEN and self.headers.get("X-Token") != TOKEN:
            return self._json({"error": "sin permiso"}, 403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            nuevo = json.loads(self.rfile.read(min(n, 10000)) or b"{}")
        except ValueError:
            return self._json({"error": "datos no válidos"}, 400)
        if ruta == "/api/pruebas/empezar":
            r = pruebas().empezar(str(nuevo.get("serie", "")), str(nuevo.get("tipo", "")), str(nuevo.get("confirmacion", "")))
            return self._json(r, 400 if "error" in r else 200)
        m = re.match(r"^/api/pruebas/([A-Za-z0-9._-]+)/(pausar|parar|reanudar)$", ruta)
        if m:
            pid, orden = m.groups()
            r = pruebas().reanudar(pid, str(nuevo.get("confirmacion", ""))) if orden == "reanudar" else getattr(pruebas(), orden)(pid)
            return self._json(r, 400 if "error" in r else 200)
        m = re.match(r"^/api/smart/([A-Za-z0-9._-]+)/(corto|largo)$", ruta)
        if m:
            r = autotest_ahora(*m.groups())
            return self._json(r, 400 if "error" in r else 200)
        if ruta == "/api/aviso-disco":
            texto = str(nuevo.get("texto", ""))[:300]
            if texto:
                evento("Disco: " + texto)
                avisar_kuma(leer_config()["kuma_url"], 1, texto, 0)
            return self._json({"ok": True})
        if ruta != "/api/config":
            return self.send_error(404)
        c = leer_config()
        if "simulacro" in nuevo:
            c["simulacro"] = bool(nuevo["simulacro"])
            evento("Simulacro " + ("activado" if c["simulacro"] else "desactivado: la vigilancia ya puede cortar y apagar"))
        if "wifi_vigia" in nuevo:
            c["wifi_vigia"] = bool(nuevo["wifi_vigia"])
            evento("Vigilante del Wi-Fi " + ("activado" if c["wifi_vigia"] else "desactivado (solo mira)"))
        if "kuma_url" in nuevo:
            u = str(nuevo["kuma_url"]).strip()
            if u and not re.match(r"^https?://[^\s]+/api/push/[^\s]+$", u):
                return self._json({"error": "La URL debe ser la de un monitor Push de Uptime Kuma (…/api/push/…)"}, 400)
            c["kuma_url"] = u
            evento("URL de Uptime Kuma " + ("guardada" if u else "borrada"))
        for k in ("cpu", "hdd", "ssd"):
            if k in nuevo:
                v = nuevo[k]
                if not (isinstance(v, list) and len(v) == 3 and all(isinstance(x, int) and 30 <= x <= 95 for x in v) and v[0] <= v[1] <= v[2]):
                    return self._json({"error": f"Umbrales de {k} no válidos"}, 400)
                c[k] = v
                evento(f"Umbrales {k}: {v}")
        guardar_config(c)
        return self._json({"ok": True})


def main():
    os.makedirs(DATA, exist_ok=True)
    if not os.path.exists(CONFIG):
        guardar_config(dict(POR_DEFECTO))
        evento("Vigilancia instalada (en simulacro)")
    threading.Thread(target=VIG.bucle, daemon=True).start()
    threading.Thread(target=WIFI.bucle, daemon=True).start()
    pruebas()
    threading.Thread(target=REV.bucle, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Web).serve_forever()


if __name__ == "__main__":
    main()
