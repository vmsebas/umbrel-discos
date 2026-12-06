"""Pruebas del mapa de superficie: python3 -m unittest app/test_mapa.py"""
import json
import os
import tempfile
import time
import unittest

CAB = "tramo,desde_GB,hasta_GB,segundos,MB_s,errores_lectura,reasignados,pendientes,incorregibles,temp_C\n"


class Mapa(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.environ["DISCOS_MAPAS"] = self.dir
        import importlib, server
        self.s = importlib.reload(server)

    def escribir(self, filas, meta=None):
        with open(os.path.join(self.dir, "d.csv"), "w") as f:
            f.write(CAB + "".join(filas))
        if meta:
            with open(os.path.join(self.dir, "d.json"), "w") as f:
                json.dump(meta, f)

    def test_colores(self):
        filas = [f"{n},{n*10},{n*10+10},284,36.0,0,{100 if n < 5 else 104},0,0,44\n" for n in range(10)]
        filas[3] = "3,30,40,500,20.5,0,100,0,0,44\n"       # lento
        filas[5] = "5,50,60,284,36.0,0,104,0,0,44\n"       # reasignados suben
        filas[7] = "7,70,80,284,36.0,2,104,0,0,44\n"       # errores de lectura
        filas[8] = "8,80,90,284,36.0,0,104,1,0,44\n"       # pendientes
        filas[9] = "9,90,100,284,36.0,0,103,0,0,44\n"     # lectura SMART rara: no cuenta como subida
        self.escribir(filas + ["10,100,11"], {"total_GB": 200, "reasignados_inicio": 100})
        m = self.s.leer_mapa("d")
        est = [t[6] for t in m["tramos"]]
        self.assertEqual(est, ["bien", "bien", "bien", "lento", "bien", "aviso", "bien", "error", "error", "bien"])
        self.assertEqual(m["pendientes"], 0)
        self.assertEqual(m["tramos_total"], 20)
        self.assertEqual(m["pct"], 50.0)
        self.assertEqual(m["estado"], "en marcha")
        self.assertEqual(m["reasignados"], {"inicio": 100, "ahora": 104})

    def test_terminado_y_parado(self):
        self.escribir([f"{n},{n*10},{n*10+10},284,36.0,0,0,0,0,44\n" for n in range(3)], {"total_GB": 25})
        self.assertEqual(self.s.leer_mapa("d")["estado"], "terminado")
        self.escribir([f"{n},{n*10},{n*10+10},284,36.0,0,0,0,0,44\n" for n in range(2)], {"total_GB": 100})
        self.assertEqual(self.s.leer_mapa("d", ahora=time.time() + 7200)["estado"], "parado")

    def test_ritmo_de_ahora_tras_cambiar_de_puerto(self):
        # 22 tramos a 36 MB/s (puerto lento) y 6 a 160 MB/s (hub USB 3): manda lo reciente.
        filas = [f"{n},{n*10},{n*10+10},{284 if n < 22 else 64},{36.0 if n < 22 else 160.0},0,0,0,0,44\n" for n in range(28)]
        self.escribir(filas, {"total_GB": 3726.02})
        m = self.s.leer_mapa("d")
        self.assertEqual(m["seg_tramo"], 64)
        self.assertEqual(m["velocidad"]["ahora"], 160.0)
        self.assertLess(m["fin_estimado"] - m["actualizado"], 345 * 64 + 1)
        self.assertEqual(m["cuenta"]["lento"], 0)

    def test_nombre_peligroso(self):
        self.assertIsNone(self.s.leer_mapa("../etc/passwd"))


if __name__ == "__main__":
    unittest.main()
