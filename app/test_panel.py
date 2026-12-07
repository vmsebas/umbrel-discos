"""Diagnóstico en palabras: python3 -m unittest app/test_panel.py"""
import os
import tempfile
import unittest

os.environ.setdefault("DISCOS_DATA", tempfile.mkdtemp())
os.environ.setdefault("DISCOS_MAPAS", tempfile.mkdtemp())
import panel  # noqa: E402
import server  # noqa: E402

BASE = {"conectado": True, "papel": "suelto", "smart": "ok", "smart_ok": True, "horas": 9661,
        "reasignados": 2656, "ciclos": 1200, "temperatura": 40}


class Autotest(unittest.TestCase):
    def j(self, valor, cadena, horas=9649, tipo="Extended offline"):
        return {"ata_smart_self_test_log": {"standard": {"table": [
            {"type": {"string": tipo}, "status": {"value": valor, "string": cadena}, "lifetime_hours": horas},
            {"type": {"string": "Short offline"}, "status": {"value": 0, "string": "Completed without error", "passed": True},
             "lifetime_hours": 9000}]}}}

    def test_lee_el_ultimo_largo(self):
        a = server._autotest(self.j(0x49, "Completed: unknown failure"))
        self.assertEqual(a, {"ok": False, "texto": "Completed: unknown failure", "horas": 9649, "largo": True})
        self.assertTrue(server._autotest(self.j(0, "Completed without error"))["ok"])
        self.assertIsNone(server._autotest(self.j(0x10, "Aborted by host"))["ok"])   # cancelado: ni bien ni mal
        self.assertIsNone(server._autotest({}))

    def test_largo_fallido_es_danado(self):
        d = dict(BASE, autotest={"ok": False, "texto": "Completed: unknown failure", "horas": 9649, "largo": True})
        g = panel.diagnostico(d, {})
        self.assertEqual(g["nivel"], "danado")
        self.assertIn("autotest", g["texto"])

    def test_sin_autotest_no_cambia(self):
        self.assertEqual(panel.diagnostico(dict(BASE), {})["nivel"], "desgaste")


if __name__ == "__main__":
    unittest.main()


class Ficha(unittest.TestCase):
    def setUp(self):
        panel.HISTORIAL = os.path.join(tempfile.mkdtemp(), "h.json")
        panel.DIARIO = os.path.join(tempfile.mkdtemp(), "d.jsonl")

    def test_atributos_explicados(self):
        tabla = [{"id": 5, "name": "Reallocated_Sector_Ct", "value": 100, "worst": 100, "thresh": 50, "raw": {"value": 2656}},
                 {"id": 9, "name": "Power_On_Hours", "value": 77, "worst": 77, "thresh": 0, "raw": {"value": 9661}},
                 {"id": 1, "name": "Raw_Read_Error_Rate", "value": 40, "worst": 30, "thresh": 50, "raw": {"value": 0}},
                 {"id": 250, "name": "Raro", "value": 100, "worst": 100, "thresh": 0, "raw": {"value": 3}}]
        a = {x["id"]: x for x in server._atributos({"ata_smart_attributes": {"table": tabla}})}
        self.assertEqual(a[5]["nombre"], "Sectores reasignados")
        self.assertEqual(a[5]["estado"], "ojo")          # crítico con valor bruto > 0
        self.assertEqual(a[9]["estado"], "bien")
        self.assertEqual(a[1]["estado"], "mal")          # por debajo del umbral del fabricante
        self.assertEqual(a[250]["nombre"], "Raro")       # sin explicación: el nombre del disco

    def test_autotests_y_en_curso(self):
        j = {"ata_smart_self_test_log": {"standard": {"table": [
            {"type": {"string": "Extended offline"}, "status": {"value": 0x49, "string": "Completed: unknown failure"}, "lifetime_hours": 9649},
            {"type": {"string": "Short offline"}, "status": {"value": 0, "string": "Completed without error"}, "lifetime_hours": 9600}]}},
            "ata_smart_data": {"self_test": {"status": {"value": 0xF7, "remaining_percent": 70}}}}
        t = server._autotests(j)
        self.assertEqual([x["ok"] for x in t], [False, True])
        self.assertEqual(server._en_curso(j), 30)

    def test_registrar_devuelve_novedades_y_autotest_fallido(self):
        s = dict(BASE, reasignados=2656, autotest={"ok": True, "texto": "ok", "horas": 9000, "largo": True})
        self.assertEqual(panel.registrar_smart("S", s, ahora=1000), [])
        s2 = dict(s, reasignados=2700, autotest={"ok": False, "texto": "Completed: unknown failure", "horas": 9649, "largo": True})
        nov = panel.registrar_smart("S", s2, "Toshiba", ahora=5000)
        self.assertEqual(len(nov), 2)
        self.assertTrue(any("2.656 → 2.700" in n for n in nov))
        self.assertTrue(any("autotest" in n for n in nov))
        self.assertEqual(panel.registrar_smart("S", s2, "Toshiba", ahora=9000), [])   # no se repite
        h = panel.historial("S")
        self.assertEqual([x[1] for x in h], [2656, 2700, 2700])   # una muestra cada 30 min


class Arranque(unittest.TestCase):
    def test_lista_de_discos_y_panel_no_fallan(self):
        # Cogió un fallo real: una función nueva tapaba a otra con el mismo nombre.
        server.EXTERNAL = tempfile.mkdtemp()
        self.assertEqual(server.leer_discos()[0]["papel"], "sistema")
        self.assertIn("discos", server.datos_panel())
