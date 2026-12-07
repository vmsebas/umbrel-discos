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
