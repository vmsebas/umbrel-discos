"""Pruebas del vigilante del Wi-Fi: python3 -m unittest app/test_wifi.py"""
import os
import tempfile
import unittest
from unittest import mock

os.environ["VIG_WIFI_DIR"] = tempfile.mkdtemp()
os.environ["VIG_DATA"] = tempfile.mkdtemp()
import vigilancia  # noqa: E402


class Falso:
    def __init__(self, red=False, timer=False):
        self.red, self.timer, self.ordenes = red, timer, []

    def __call__(self, cmd, timeout=30):
        c = " ".join(cmd)
        if "ip route" in c:
            return 0, "default via 192.168.1.1 dev wlan0\n"
        if "ping" in c:
            return (0 if self.red else 1), ""
        if "is-active" in c:
            return (0 if self.timer else 3), ""
        self.ordenes.append(c.split("-- ", 1)[1])
        return 0, ""


def vigia(falso, uptime=10 * 3600, en_marcha=False):
    return vigilancia.WifiVigia(correr=falso, uptime=lambda: uptime, en_marcha=lambda: en_marcha)


@mock.patch("vigilancia.time.sleep", lambda s: None)
@mock.patch("vigilancia.subprocess.run", lambda *a, **k: None)
class Wifi(unittest.TestCase):
    def rondas(self, v, n):
        for _ in range(n):
            v.ronda()

    def test_escalera(self):
        f = Falso()
        v = vigia(f)
        self.rondas(v, 10)
        self.assertEqual(f.ordenes, [
            "nmcli device reconnect wlan0",
            "nmcli radio wifi off", "nmcli radio wifi on",          # fallo 4
            "nmcli radio wifi off", "nmcli radio wifi on",          # fallo 7
            "nmcli radio wifi off", "nmcli radio wifi on",          # fallo 10
            "systemctl reboot",
        ])

    def test_no_reinicia_con_analisis_o_recien_encendida(self):
        for kw in ({"en_marcha": True}, {"uptime": 3600}):
            f = Falso()
            self.rondas(vigia(f, **kw), 12)
            self.assertNotIn("systemctl reboot", f.ordenes)

    def test_con_red_no_hace_nada_y_reinicia_cuenta(self):
        f = Falso()
        v = vigia(f)
        self.rondas(v, 3)
        f.red = True
        v.ronda()
        self.assertEqual(v.fallos, 0)
        self.assertEqual(f.ordenes, ["nmcli device reconnect wlan0"])

    def test_pasivo_con_vigilante_antiguo_o_desactivado(self):
        f = Falso(timer=True)
        self.rondas(vigia(f), 12)
        self.assertEqual(f.ordenes, [])
        f = Falso()
        v = vigia(f)
        for _ in range(12):
            v.ronda(activo=False)
        self.assertEqual(f.ordenes, [])


if __name__ == "__main__":
    unittest.main()
