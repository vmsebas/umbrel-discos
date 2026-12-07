"""Panel de la app Servidor: diagnóstico en palabras, diario y resumen. PLAN.md §12.

Solo lee y escribe en su propio DATA_DIR. Lo usa server.py (pieza web, sin permisos).
"""

import json
import os
import threading
import time

DATA_DIR = os.environ.get("DISCOS_DATA", "/data")
MAPAS = os.environ.get("DISCOS_MAPAS", "/mapas")
HISTORIAL = os.path.join(DATA_DIR, "historial.json")
DIARIO = os.path.join(DATA_DIR, "diario.jsonl")
LOCK = threading.Lock()

# Contadores que solo deberían subir si algo va mal: se avisa por SUBIDA, no por valor.
VIGILADOS = {
    "reasignados": "sectores reasignados",
    "pendientes": "sectores pendientes",
    "incorregibles": "sectores incorregibles",
    "reportados": "errores incorregibles reportados",
    "timeouts": "comandos con tiempo agotado",
    "crc": "errores de conexión (cable o adaptador)",
}
# id -> (nombre, qué significa, crítico: cualquier valor bruto > 0 merece atención)
ATRIBUTOS = {
    1: ("Errores de lectura", "Errores al leer la superficie. En Seagate el número bruto es enorme y normal: mira el valor normalizado.", False),
    3: ("Tiempo de arranque", "Lo que tarda en girar a velocidad normal.", False),
    4: ("Arranques del motor", "Veces que ha empezado a girar.", False),
    5: ("Sectores reasignados", "Sectores dañados que el disco ha sustituido por otros de reserva. Si sube, el disco se está estropeando.", True),
    7: ("Errores de posicionamiento", "Fallos al colocar el cabezal. En Seagate el bruto es grande y normal.", False),
    9: ("Horas encendido", "Tiempo total funcionando.", False),
    10: ("Reintentos de giro", "Veces que le costó empezar a girar. Debe ser 0.", True),
    12: ("Encendidos", "Veces que se ha encendido.", False),
    173: ("Desgaste (SSD)", "Ciclos de borrado medios de las celdas.", False),
    177: ("Desgaste (SSD)", "Vida usada de las celdas: el valor normalizado baja hasta el umbral.", False),
    183: ("Bajadas de velocidad SATA", "Veces que la conexión bajó de velocidad: cable o adaptador.", False),
    184: ("Errores de extremo a extremo", "Datos que se corrompieron dentro del disco. Debe ser 0.", True),
    187: ("Errores no corregibles", "Lecturas que el disco no pudo corregir. Debe ser 0.", True),
    188: ("Comandos caducados", "Órdenes que tardaron demasiado: disco o conexión con problemas.", True),
    190: ("Temperatura del aire", "Temperatura interna según el fabricante.", False),
    191: ("Golpes", "Golpes o vibraciones detectados.", False),
    192: ("Apagados bruscos", "Veces que se cortó la corriente sin aparcar el cabezal.", False),
    193: ("Ciclos del cabezal", "Veces que el cabezal se ha aparcado. Los fabricantes garantizan unos 300.000.", False),
    194: ("Temperatura", "Temperatura actual (°C).", False),
    195: ("Errores corregidos (ECC)", "Errores que el disco corrigió por sí mismo.", False),
    196: ("Reasignaciones", "Veces que el disco ha tenido que reasignar sectores.", True),
    197: ("Sectores pendientes", "Sectores dudosos esperando ser reescritos o reasignados. Debe ser 0.", True),
    198: ("Sectores incorregibles", "Sectores que no se pudieron leer ni en la comprobación interna. Debe ser 0.", True),
    199: ("Errores de conexión (CRC)", "Datos dañados en el cable o adaptador, no en el disco.", False),
    200: ("Errores de escritura", "Errores al escribir en la superficie.", True),
    231: ("Vida restante (SSD)", "Porcentaje de vida que le queda.", False),
    232: ("Reserva disponible (SSD)", "Bloques de reserva que quedan.", False),
    233: ("Desgaste del medio (SSD)", "Baja de 100 hacia 0 con el uso.", False),
    240: ("Horas de vuelo del cabezal", "Tiempo con el cabezal leyendo o escribiendo.", False),
    241: ("Total escrito", "Cantidad total de datos escritos.", False),
    242: ("Total leído", "Cantidad total de datos leídos.", False),
}
CICLOS_LIMITE = 300000
HORAS_MAYOR = 5 * 8766          # 5 años encendido
TEMP_CALIENTE = 45


def num(x, dec=0):
    s = f"{x:,.{dec}f}"
    return s.replace(",", " ").replace(".", ",").replace(" ", ".")


def anos(h):
    return f"{num(h / 8766, 1)} años" if h >= 8766 else f"{num(h / 730, 0)} meses"


def tb(gib):
    gb = gib * 1.073741824
    return f"{num(gb / 1000, 2)} TB" if gb >= 1000 else f"{num(gb)} GB"


# ---------- historial de contadores y diario ----------

def _leer_json(ruta, defecto):
    try:
        with open(ruta) as f:
            return json.load(f)
    except (OSError, ValueError):
        return defecto


def _guardar_json(ruta, obj):
    tmp = ruta + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, ruta)
    except OSError:
        pass


def apuntar(texto, nivel="info", ahora=None):
    linea = json.dumps({"t": int(ahora or time.time()), "nivel": nivel, "texto": texto}, ensure_ascii=False)
    try:
        with open(DIARIO, "a") as f:
            f.write(linea + "\n")
        if os.path.getsize(DIARIO) > 500_000:
            with open(DIARIO) as f:
                resto = f.readlines()[-2000:]
            with open(DIARIO, "w") as f:
                f.writelines(resto)
    except OSError:
        pass


def diario(n=40):
    try:
        with open(DIARIO) as f:
            lineas = f.readlines()[-n:]
    except OSError:
        return []
    res = []
    for linea in lineas:
        try:
            res.append(json.loads(linea))
        except ValueError:
            pass
    return res


def registrar_smart(clave, s, nombre=None, ahora=None):
    """Guarda la lectura y apunta en el diario lo que haya empeorado desde la anterior.

    `clave` es la clave del disco en el historial (mejor el número de serie). Devuelve los
    textos nuevos del diario, para avisar también fuera (Uptime Kuma).
    """
    ahora = ahora or time.time()
    if not s or s.get("smart") != "ok":
        return []
    novedades = []
    with LOCK:
        h = _leer_json(HISTORIAL, {})
        nombre = nombre or clave
        lecturas = h.setdefault(clave, [])
        actual = {k: s.get(k) for k in (*VIGILADOS, "ciclos", "horas")}
        at = s.get("autotest") or {}
        actual["at"] = [at.get("horas"), at.get("ok")] if at else None
        if lecturas:
            previo = lecturas[-1]["v"]
            for k, texto in VIGILADOS.items():
                a, b = previo.get(k), actual.get(k)
                if a is not None and b is not None and b > a:
                    nivel = "aviso" if k in ("reasignados", "crc", "timeouts") else "error"
                    novedades.append((f"{nombre}: {texto} {num(a)} → {num(b)}.", nivel))
            if at and actual["at"] != previo.get("at") and at.get("ok") is not None:
                cual = "largo" if at.get("largo") else "corto"
                novedades.append((f"{nombre}: autotest SMART {cual} terminado bien.", "info") if at["ok"] else
                                 (f"{nombre}: el autotest SMART {cual} ha fallado ({at.get('texto', '')}).", "error"))
        if not lecturas or ahora - lecturas[-1]["t"] >= 1800 or lecturas[-1]["v"] != actual:
            lecturas.append({"t": int(ahora), "v": actual})
        del lecturas[:-400]
        _guardar_json(HISTORIAL, h)
    for texto, nivel in novedades:
        apuntar(texto, nivel, ahora)
    return [t for t, n in novedades if n != "info"]


def historial(clave):
    """[[t, reasignados, pendientes, horas]] para la gráfica de la ficha."""
    with LOCK:
        lecturas = _leer_json(HISTORIAL, {}).get(clave) or []
    return [[x["t"], x["v"].get("reasignados"), x["v"].get("pendientes"), x["v"].get("horas")] for x in lecturas]


def subidas(clave, ahora=None):
    """{contador: subida en las últimas 24 h} según el historial."""
    ahora = ahora or time.time()
    with LOCK:
        lecturas = _leer_json(HISTORIAL, {}).get(clave) or []
    if not lecturas:
        return {}
    actual = lecturas[-1]["v"]
    hace = [x for x in lecturas if x["t"] <= ahora - 86400]
    ref = hace[-1]["v"] if hace else lecturas[0]["v"]
    return {k: (actual.get(k) or 0) - (ref.get(k) or 0) for k in (*VIGILADOS, "ciclos")
            if actual.get(k) is not None and ref.get(k) is not None}


# ---------- pruebas de superficie ----------

def pruebas_de(serie, modelo):
    """La prueba más reciente de este disco (por número de serie, o por modelo en mapas antiguos)."""
    mejor = None
    try:
        nombres = [n[:-5] for n in os.listdir(MAPAS) if n.endswith(".json")]
    except OSError:
        return None
    for n in nombres:
        p = _leer_json(os.path.join(MAPAS, n + ".json"), None)
        if not isinstance(p, dict):
            continue
        suya = (serie and p.get("serie") == serie) or (
            not p.get("serie") and modelo and modelo.split()[-1] in (p.get("disco") or ""))
        if not suya:
            continue
        p.setdefault("id", n)
        csv = os.path.join(MAPAS, n + ".csv")
        p["_t"] = p.get("inicio") or (os.path.getmtime(csv) if os.path.exists(csv) else 0)
        if mejor is None or p["_t"] > mejor["_t"]:
            mejor = p
    return mejor


def tira(mapa, n=93):
    """Reduce los tramos de un mapa a n casillas con el peor estado de cada grupo."""
    if not mapa:
        return []
    orden = {"bien": 1, "lento": 2, "aviso": 3, "error": 4}
    total = max(1, mapa["tramos_total"])
    casillas = ["nada"] * min(n, total)
    for t in mapa["tramos"]:
        i = t[0] * len(casillas) // total
        if casillas[i] == "nada" or orden[t[6]] > orden.get(casillas[i], 0):
            casillas[i] = t[6]
    if mapa["estado"] == "en marcha" and mapa["tramos_leidos"] < total:
        i = mapa["tramos_leidos"] * len(casillas) // total
        if casillas[i] == "nada":
            casillas[i] = "ahora"
    return casillas


def hora_de_tramo(mapa, meta, tramo):
    """Hora aproximada en que se leyó un tramo (inicio + segundos acumulados)."""
    inicio = (meta or {}).get("inicio")
    if not inicio:
        return None
    seg = 0
    for t in mapa["tramos"]:
        seg += t[8] or 0
        if t[0] == tramo:
            return int(inicio + seg)
    return None


# ---------- diagnóstico ----------

def diagnostico(d, subidas, mapa=None, meta=None, ahora=None):
    """{nivel: sano|desgaste|danado|sin_datos|desconectado, titulo, texto} en palabras."""
    ahora = ahora or time.time()
    if not d.get("conectado"):
        return {"nivel": "desconectado", "titulo": "Desconectado.",
                "texto": "No lo veo conectado. Si lo has quitado a propósito, puedes olvidarlo."}
    if d.get("papel") == "sistema" and d.get("smart") != "ok":
        txt = "Su salud no se lee: preguntarle al disco del sistema por USB puede tumbar Umbrel."
        return {"nivel": "sin_datos", "titulo": "Sin datos de salud.", "texto": txt}
    if d.get("smart") != "ok":
        return {"nivel": "sin_datos", "titulo": "Sin datos de salud todavía.",
                "texto": "Se leen cada 30 minutos; si no llegan, el adaptador USB no deja leer el SMART."}

    danos, cuidado, bien = [], [], []
    if d.get("smart_ok") is False:
        danos.append("El propio disco dice que va a fallar (SMART: FAILED).")
    at = d.get("autotest") or {}
    if at.get("ok") is False:
        cual = "largo" if at.get("largo") else "corto"
        danos.append(f"Su autotest SMART {cual} no termina bien (a las {num(at.get('horas') or 0)} h): "
                     "el propio disco encuentra un fallo.")
    for k, texto in (("pendientes", "sectores pendientes"), ("incorregibles", "sectores incorregibles")):
        if d.get(k):
            danos.append(f"Tiene {num(d[k])} {texto}: hay zonas que no se pueden leer.")
    if mapa and mapa.get("cuenta", {}).get("error"):
        errores = [t for t in mapa["tramos"] if t[6] == "error"]
        t0 = errores[0]
        cuando = hora_de_tramo(mapa, meta, t0[0])
        fecha = f" el {time.strftime('%d/%m a las %H:%M', time.localtime(cuando))}" if cuando else ""
        zona = tb(t0[1]) if len(errores) == 1 else f"{tb(t0[1])} – {tb(errores[-1][2])}"
        danos.append(f"Zona dañada hacia {zona}: errores de lectura{fecha}. "
                     f"El resto, {'bien' if mapa['cuenta']['error'] < 5 else 'con más fallos'}.")
    reas = d.get("reasignados") or 0
    if subidas.get("reasignados", 0) > 0:
        cuidado.append(f"Los sectores reasignados suben: +{num(subidas['reasignados'])} en 24 h (ahora {num(reas)}).")
    elif reas:
        cuidado.append(f"Tiene {num(reas)} sectores reasignados, estables.")
    if subidas.get("crc", 0) > 0:
        cuidado.append("Errores de conexión en aumento: revisa el cable o el adaptador.")
    ciclos = d.get("ciclos") or 0
    if ciclos >= CICLOS_LIMITE:
        extra = f", unas {num(subidas['ciclos'])} más al día" if subidas.get("ciclos") else ""
        cuidado.append(f"El cabezal ha aparcado {num(ciclos / 1e6, 1)} millones de veces "
                       f"(se suele garantizar {num(CICLOS_LIMITE)}){extra}.")
    horas = d.get("horas") or 0
    if horas >= HORAS_MAYOR:
        cuidado.append(f"Lleva {anos(horas)} encendido: es un disco mayor.")
    elif horas:
        bien.append(f"{anos(horas)} encendido.")
    t = d.get("temperatura")
    if t and t >= TEMP_CALIENTE:
        cuidado.append(f"Está caliente: {t} °C.")
    if meta and meta.get("veredicto") == "apto" and not danos:
        bien.append(f"Última prueba: apta ({time.strftime('%d/%m', time.localtime(meta.get('fin') or meta.get('inicio')))}).")
    elif mapa and mapa.get("estado") == "terminado" and not mapa.get("cuenta", {}).get("error"):
        bien.append("Sin errores en la última lectura.")

    if danos:
        return {"nivel": "danado", "titulo": "Zona dañada." if mapa and mapa["cuenta"].get("error") else "Dañado.",
                "texto": " ".join(danos + cuidado[:1]) + " No guardes nada importante en él."}
    if cuidado:
        consejo = " Copia lo importante también en otro sitio." if ciclos >= CICLOS_LIMITE or horas >= HORAS_MAYOR else ""
        return {"nivel": "desgaste", "titulo": "Cuidado.", "texto": " ".join(cuidado) + consejo}
    return {"nivel": "sano", "titulo": "Sano.", "texto": " ".join(bien) or "Sin nada raro en SMART."}


def frase(diags):
    """«4 discos: 2 sanos, 1 con desgaste, 1 con una zona dañada»."""
    n = len(diags)
    if not n:
        return "Ningún disco"
    c = {}
    for x in diags:
        c[x["nivel"]] = c.get(x["nivel"], 0) + 1
    partes = []
    for nivel, uno, varios in (("sano", "sano", "sanos"), ("desgaste", "con desgaste", "con desgaste"),
                               ("danado", "con daños", "con daños"), ("sin_datos", "sin datos", "sin datos"),
                               ("desconectado", "desconectado", "desconectados")):
        if c.get(nivel):
            partes.append(f"{c[nivel]} {uno if c[nivel] == 1 else varios}")
    if len(partes) == 1 and c.get("sano") == n:
        return f"{n} discos, todos sanos" if n > 1 else "1 disco, sano"
    return f"{n} disco{'s' if n > 1 else ''}: " + ", ".join(partes)
