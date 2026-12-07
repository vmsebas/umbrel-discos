"""Pruebas del motor de pruebas de discos: python3 -m unittest test_pruebas.py"""
import os
import tempfile
import time
import unittest

import pruebas  # noqa: E402

pruebas.MAPAS = tempfile.mkdtemp()


class EquipoFalso:
    def __init__(self):
        self.d = {"sda": ("WD Blue SSD", "SIS1", 250), "sdb": ("WD Red", "ALM1", 3000),
                  "sdc": ("TOSHIBA MD04ACA400", "Y54HKFDLFSAA", 40)}
        self.montados = {"sda2", "sdb1"}
        self.usado = {"sda2": 60 * 1024 ** 3, "sdb1": 500 * 1024 ** 3, "sdc1": 80 * 1024 ** 2}
        self.no_desmonta = False
        self.fuera = set()
        self.reas = 2656

    def discos(self):
        return list(self.d)

    def info(self, d):
        m, s, gb = self.d[d]
        return {"modelo": m, "serie": s, "bytes": gb * 1024 ** 3}

    def smart(self, d):
        return {"reasignados": self.reas, "pendientes": 0, "incorregibles": 0, "temp": 44}

    def particiones(self, d):
        return [d + "1", d + "2"] if d != "sdc" else ["sdc1"]

    def montajes(self):
        return set(self.montados)

    def ocupado_fuera(self, d, serie):
        return d in self.fuera

    def carpetas(self, d):
        destino = {"sda2": "/", "sdb1": "/home/umbrel/umbrel/external/Almacen",
                   "sdc1": "/home/umbrel/umbrel/external/Pruebas"}
        return [{"part": p, "destino": destino[p], "usado": self.usado[p]}
                for p in sorted(self.montados) if p.startswith(d)]

    def desmontar(self, part):
        if not self.no_desmonta:
            self.montados.discard(part)


def esperar(p, pid, estado, s=5):
    fin = time.time() + s
    while time.time() < fin:
        if (p.leer(pid) or {}).get("estado") == estado:
            return p.leer(pid)
        time.sleep(0.02)
    raise AssertionError(f"no llegó a {estado}: {p.leer(pid)}")


class Motor(unittest.TestCase):
    def setUp(self):
        for n in os.listdir(pruebas.MAPAS):
            os.remove(os.path.join(pruebas.MAPAS, n))
        self.eq = EquipoFalso()
        self.p = pruebas.Pruebas(self.eq, disco_sistema=lambda: "sda", evento=lambda t: None, dormir=lambda s: None)
        self.ordenes = []
        self.p._tramo = self.tramo_falso

    def tramo_falso(self, pid, d, mb, cuenta, patrones):
        self.ordenes.append((d, mb, tuple(patrones)))
        return 3 if mb == 20480 else 0

    def test_lista_y_bloqueos(self):
        l = {x["disco"]: x for x in self.p.lista()}
        self.assertEqual((l["sda"]["lectura"], l["sda"]["escritura"]), (False, False))
        self.assertEqual((l["sdb"]["lectura"], l["sdb"]["escritura"]), (True, False))
        self.assertEqual((l["sdc"]["lectura"], l["sdc"]["escritura"]), (True, True))
        self.eq.fuera.add("sdc")
        self.assertFalse({x["disco"]: x for x in self.p.lista()}["sdc"]["lectura"])

    def test_salvaguardas_de_escritura(self):
        self.assertIn("sistema", self.p.empezar("SIS1", "lectura")["error"])
        self.assertIn("tiene datos", self.p.empezar("ALM1", "escritura", "ALM1")["error"])
        self.assertIn("sdb1", self.eq.montados)
        self.assertIn("serie", self.p.empezar("Y54HKFDLFSAA", "escritura", "Y54HKFDLFSA")["error"])
        self.eq.fuera.add("sdc")
        self.assertIn("marcha", self.p.empezar("Y54HKFDLFSAA", "lectura")["error"])
        self.assertEqual(self.ordenes, [])

    def test_lectura_completa_y_veredicto(self):
        r = self.p.empezar("Y54HKFDLFSAA", "lectura")
        p = esperar(self.p, r["id"], "terminada")
        self.assertEqual([o[1] for o in self.ordenes], [0, 10240, 20480, 30720])
        self.assertEqual(p["veredicto"], "retirar")
        self.assertIn("3 errores", p["motivo"])

    def test_escritura_desmonta_un_disco_vacio(self):
        self.eq.montados.add("sdc1")
        l = {x["disco"]: x for x in self.p.lista()}["sdc"]
        self.assertEqual((l["escritura"], l["carpetas"]), (True, ["Pruebas"]))
        # sin la serie exacta no se desmonta nada
        self.assertIn("serie", self.p.empezar("Y54HKFDLFSAA", "escritura", "x")["error"])
        self.assertIn("sdc1", self.eq.montados)
        self.eq.no_desmonta = True
        self.assertIn("desmontar", self.p.empezar("Y54HKFDLFSAA", "escritura", "Y54HKFDLFSAA")["error"])
        self.eq.no_desmonta = False
        r = self.p.empezar("Y54HKFDLFSAA", "escritura", "Y54HKFDLFSAA")
        self.assertTrue(r.get("ok"), r)
        self.assertNotIn("sdc1", self.eq.montados)
        esperar(self.p, r["id"], "terminada")

    def test_disco_montado_con_datos_no_se_escribe(self):
        self.eq.montados.add("sdc1")
        self.eq.usado["sdc1"] = 5 * 1024 ** 3
        l = {x["disco"]: x for x in self.p.lista()}["sdc"]
        self.assertFalse(l["escritura"])
        self.assertIn("5 GB", l["motivo"])
        self.assertIn("tiene datos", self.p.empezar("Y54HKFDLFSAA", "escritura", "Y54HKFDLFSAA")["error"])

    def test_escritura_usa_patrones_y_apto(self):
        self.p._tramo = lambda pid, d, mb, c, pat: (self.ordenes.append(pat), 0)[1]
        r = self.p.empezar("Y54HKFDLFSAA", "escritura_completa", "Y54HKFDLFSAA")
        p = esperar(self.p, r["id"], "terminada")
        self.assertEqual(self.ordenes[0], ["0xaa", "0x55", "0xff", "0x00"])
        self.assertEqual(p["veredicto"], "apto")

    def test_montar_a_mitad_para_la_escritura(self):
        def tramo(pid, d, mb, c, pat):
            self.eq.montados.add("sdc")
            return 0
        self.p._tramo = tramo
        r = self.p.empezar("Y54HKFDLFSAA", "escritura", "Y54HKFDLFSAA")
        p = esperar(self.p, r["id"], "error")
        self.assertIn("montado", p["nota"])

    def test_reinicio_deja_parada_y_reanuda(self):
        r = self.p.empezar("Y54HKFDLFSAA", "lectura")
        esperar(self.p, r["id"], "terminada")
        datos = self.p.leer(r["id"])
        datos.update(estado="en marcha", fase="superficie", siguiente_mb=20480)
        self.p._guardar(datos)
        otro = pruebas.Pruebas(self.eq, disco_sistema=lambda: "sda", evento=lambda t: None)
        self.assertEqual(otro.leer(r["id"])["estado"], "parada")
        otro._tramo = self.tramo_falso
        self.ordenes.clear()
        self.assertTrue(otro.reanudar(r["id"]).get("ok"))
        esperar(otro, r["id"], "terminada")
        self.assertEqual([o[1] for o in self.ordenes], [20480, 30720])


if __name__ == "__main__":
    unittest.main()
