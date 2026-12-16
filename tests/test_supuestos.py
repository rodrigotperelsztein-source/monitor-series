"""Controles sobre data/supuestos/: archivos que se cargan a mano y que el pipeline no toca.

Son datos que no se pueden bajar (la Bolsa de Comercio de Rosario publica sus proyecciones como imagen o
PDF armado a mano), así que nadie los valida al bajarlos: el control está acá.
"""

import csv
import re
import unittest
from datetime import date
from pathlib import Path

from pipeline import actualizar as a
from pipeline.fuentes import estimaciones_provinciales as ep

SUPUESTOS = Path(__file__).resolve().parents[1] / "data" / "supuestos"
PROYECCIONES = SUPUESTOS / "gasoil_agro_proyecciones.csv"
COLUMNAS = ["campania", "cultivo", "superficie_sembrada_ha", "produccion_t", "fuente", "fecha_publicacion"]
# "otros" es el agregado con que la BCR cierra el total del país: no es un cultivo del archivo de MAGyP.
CULTIVOS_VALIDOS = {*ep.CULTIVOS, "otros"}


class Proyecciones(unittest.TestCase):
    def setUp(self):
        with PROYECCIONES.open(encoding="utf-8") as f:
            self.filas = list(csv.DictReader(f))

    def test_columnas(self):
        with PROYECCIONES.open(encoding="utf-8") as f:
            self.assertEqual(next(csv.reader(f)), COLUMNAS)

    def test_hay_datos(self):
        self.assertGreater(len(self.filas), 0, "el archivo no tiene filas")

    def test_cultivos_conocidos(self):
        for fila in self.filas:
            with self.subTest(fila=fila["campania"] + " " + fila["cultivo"]):
                self.assertIn(fila["cultivo"], CULTIVOS_VALIDOS,
                              f"{fila['cultivo']!r} no es un cultivo de estimaciones_provinciales ni 'otros'")

    def test_campanias_bien_escritas(self):
        for fila in self.filas:
            with self.subTest(campania=fila["campania"]):
                m = re.fullmatch(r"(\d{4})/(\d{4})", fila["campania"])
                self.assertTrue(m, "la campaña se escribe AAAA/AAAA")
                self.assertEqual(int(m[2]), int(m[1]) + 1, "los dos años tienen que ser consecutivos")
                self.assertLessEqual(int(m[1]), date.today().year + 1, "campaña demasiado adelante en el futuro")

    def test_numeros_positivos(self):
        for fila in self.filas:
            for col in ("superficie_sembrada_ha", "produccion_t"):
                with self.subTest(fila=f"{fila['campania']} {fila['cultivo']}", col=col):
                    self.assertRegex(fila[col], r"^\d+$", "tiene que ser un entero, en hectáreas o toneladas")
                    self.assertGreater(int(fila[col]), 0)

    def test_unidades_no_confundidas(self):
        """El error fácil es cargar millones de hectáreas en vez de hectáreas: ahí los números son ridículos."""
        for fila in self.filas:
            with self.subTest(fila=f"{fila['campania']} {fila['cultivo']}"):
                ha, t = int(fila["superficie_sembrada_ha"]), int(fila["produccion_t"])
                self.assertGreater(ha, 10_000, "la superficie va en hectáreas, no en millones de hectáreas")
                self.assertLess(ha, 40_000_000, "no hay 40 millones de hectáreas de un solo cultivo")
                self.assertLess(t, 150_000_000, "la producción va en toneladas y ningún cultivo llega a 150 M t")
                self.assertLess(t / ha, 30, "rinde mayor a 30 t/ha: revisar las unidades")

    def test_sin_filas_repetidas(self):
        claves = [(f["campania"], f["cultivo"]) for f in self.filas]
        self.assertEqual(len(claves), len(set(claves)), "hay una campaña y cultivo cargados dos veces")

    def test_fuente_citada(self):
        for fila in self.filas:
            with self.subTest(fila=f"{fila['campania']} {fila['cultivo']}"):
                self.assertTrue(fila["fuente"].strip(), "cada fila tiene que decir de dónde salió")

    def test_fecha_de_publicacion_vacia_o_iso(self):
        """Puede quedar vacía mientras no se sepa, pero si está tiene que ser una fecha de verdad."""
        for fila in self.filas:
            if not fila["fecha_publicacion"].strip():
                continue
            with self.subTest(fecha=fila["fecha_publicacion"]):
                f = date.fromisoformat(fila["fecha_publicacion"])
                self.assertLessEqual(f, date.today(), "la publicación no puede ser futura")

    def test_el_pipeline_no_lo_toca(self):
        """Ninguna fuente escribe en data/supuestos/: se carga a mano y se conserva tal cual."""
        self.assertNotIn("gasoil_agro_proyecciones", a.FUENTES)
        for fid in a.FUENTES:
            self.assertFalse((SUPUESTOS / f"{fid}.csv").exists(),
                             f"{fid} escribiría dentro de data/supuestos/")
