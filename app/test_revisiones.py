"""SMART largo mensual: python3 -m unittest test_revisiones.py"""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("VIG_DATA", tempfile.mkdtemp())
import vigilancia  # noqa: E402
from test_pruebas import EquipoFalso  # noqa: E402


@mock.patch("vigilancia._sistema", lambda: "sda")
class Revisiones(unittest.TestCase):
    def setUp(self):
        vigilancia.REVISIONES = os.path.join(tempfile.mkdtemp(), "rev.json")
        self.eq = EquipoFalso()
        self.t = 1_800_000_000
        self.hora = 3
        self.rev = vigilancia.Revisiones(self.eq, ahora=lambda: self.t, hora=lambda: self.hora)
        self.lanzados = []
        run = mock.patch("vigilancia.subprocess.run", side_effect=lambda cmd, **k: (self.lanzados.append(cmd[-1]), mock.Mock(returncode=0))[1])
        run.start()
        self.addCleanup(run.stop)

    def test_uno_por_noche_nunca_el_sistema_y_cada_30_dias(self):
        self.assertTrue(self.rev.ronda())
        self.assertIsNone(self.rev.ronda())             # ya hubo uno esta noche
        self.t += 86400
        self.rev.ronda()
        self.assertEqual(sorted(self.lanzados), ["/dev/sdb", "/dev/sdc"])
        self.t += 86400
        self.assertIsNone(self.rev.ronda())             # todos hechos hace < 30 días
        self.t += 30 * 86400
        self.assertTrue(self.rev.ronda())

    def test_de_dia_no_y_no_si_esta_ocupado(self):
        self.hora = 14
        self.assertIsNone(self.rev.ronda())
        self.hora = 3
        self.eq.fuera = {"sdb", "sdc"}
        self.assertIsNone(self.rev.ronda())
        self.assertEqual(self.lanzados, [])


if __name__ == "__main__":
    unittest.main()


@mock.patch("vigilancia._sistema", lambda: "sda")
class AutotestDesdeLaFicha(unittest.TestCase):
    def setUp(self):
        vigilancia.REVISIONES = os.path.join(tempfile.mkdtemp(), "rev.json")
        self.eq = EquipoFalso()
        import pruebas
        pruebas.MAPAS = tempfile.mkdtemp()
        vigilancia.PRUEBAS = pruebas.Pruebas(self.eq, evento=lambda t: None)
        vigilancia.REV = vigilancia.Revisiones(self.eq)
        self.cmds = []
        run = mock.patch("vigilancia.subprocess.run", side_effect=lambda cmd, **k: (
            self.cmds.append(cmd), mock.Mock(returncode=0, stdout="Testing has begun.\n"))[1])
        run.start()
        self.addCleanup(run.stop)

    def test_largo_lanza_y_cuenta_como_revision(self):
        self.assertTrue(vigilancia.autotest_ahora("ALM1", "largo").get("ok"))
        self.assertEqual(self.cmds[0][:3], ["smartctl", "-t", "long"])
        self.assertIn("ALM1", vigilancia.REV.leer())

    def test_nunca_el_sistema_ni_ocupado(self):
        self.assertIn("sistema", vigilancia.autotest_ahora("SIS1", "corto")["error"])
        self.eq.fuera = {"sdc"}
        self.assertIn("prueba", vigilancia.autotest_ahora("Y54HKFDLFSAA", "corto")["error"])
        self.assertEqual(self.cmds, [])
