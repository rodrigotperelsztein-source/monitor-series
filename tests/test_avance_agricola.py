"""Lectura de los cuadros de avance de siembra y cosecha del informe semanal de Estimaciones Agrícolas.

Los textos son copias (recortadas) de lo que pdfplumber saca del informe semanal al 17/12/2026.
"""

import unittest
from datetime import date

import pandas as pd

from pipeline.fuentes import avance_agricola as a

SIEMBRA = """26
AVANCE DE LA SIEMBRA DE SORGO
CAMPAÑA: 2026/2027 (*)
ÁREA
12/11 19/11 26/11 03/12 10/12 17/12
DELEGACIÓN A SEMBRAR
Hectáreas % % % % % %
Pigüé 8.550 10 10 25 25 53
26/27 146.300 10 15 15 32 52 79
CÓRDOBA
25/26 137.206 22 26 26 39 52 76
TUCUMÁN 6.350 6 24
26/27 726.938 23 31 31 40 47 53
TOTAL PAÍS
25/26 753.537 26 33 33 40 46 52
(*) Cifras Provisorias"""

COSECHA = """28
AVANCE DE LA COSECHA DE TRIGO
12/11 19/11 26/11 03/12 10/12 17/12
26/27 615.800 0 7 36 68 94 100 12.000 603.800
ENTRE RÍOS
25/26 768.125 7 27 45 66 93 100
26/27 6.835.328 14,1 23 29 41 56 68 122.297 4 .532.170
TOTAL PAÍS
25/26 6.965.236 15,0 22 32 46 61 76
(*) Cifras Provisorias"""

PORTADA = "ISSN 3125-3288\nEstimaciones\nAgrícolas\nInforme Semanal\n17 de diciembre de 2026"
INDICE = "2\nESTIMACIONES AGRÍCOLAS Informe Semanal al 17 de diciembre de 2026"


class AvanceAgricola(unittest.TestCase):
    def test_fecha_del_informe(self):
        self.assertEqual(a.fecha_del_informe([PORTADA, INDICE]), date(2026, 12, 17))

    def test_semanas_cruzan_el_anio(self):
        texto = "03/12 10/12 17/12 24/12 31/12 07/01"
        self.assertEqual(a._semanas(texto, date(2027, 1, 7))[0], date(2026, 12, 3))
        self.assertEqual(a._semanas(texto, date(2027, 1, 7))[-1], date(2027, 1, 7))

    def test_total_pais_siembra(self):
        t = a.total_pais(SIEMBRA, "siembra")
        self.assertEqual(t["campania"], 2026)
        self.assertEqual(t["area"], 726_938)
        self.assertEqual(t["pct"], [23, 31, 31, 40, 47, 53])
        self.assertEqual(t["pct_anterior"], [26, 33, 33, 40, 46, 52])

    def test_total_pais_cosecha_con_numero_partido(self):
        t = a.total_pais(COSECHA, "cosecha")
        self.assertEqual(t["area"], 6_835_328)
        self.assertEqual(t["pct"], [14.1, 23, 29, 41, 56, 68])
        self.assertEqual(t["cosechada"], 4_532_170)
        self.assertEqual(t["pct_anterior"][-1], 76)

    def test_alinear_semanas_vacias(self):
        self.assertEqual(a._alinear([6, 24]), [None, None, None, None, 6, 24])

    def test_leer_y_combinar(self):
        orig = a._magyp._texto_paginas
        a._magyp._texto_paginas = lambda _: [PORTADA, INDICE, SIEMBRA, COSECHA]
        try:
            df = a.leer(b"")
        finally:
            a._magyp._texto_paginas = orig
        self.assertEqual(len(df), 6)
        self.assertEqual(df["fecha"].iloc[-1], pd.Timestamp("2026-12-17"))
        self.assertEqual(df["sorgo_siembra_pct"].iloc[-1], 53)
        self.assertEqual(df["trigo_cosecha_cosechada_ha"].iloc[-1], 4_532_170)
        self.assertTrue(pd.isna(df["trigo_cosecha_cosechada_ha"].iloc[0]))
        self.assertEqual(a.validar(df, None), [])
        # La semana siguiente: el nuevo informe pisa lo repetido y conserva lo que no trae.
        nuevo = df.iloc[[-1]].copy()
        nuevo["trigo_cosecha_cosechada_ha"] = float("nan")
        nuevo["sorgo_siembra_pct"] = 55
        c = a.combinar(nuevo, df)
        self.assertEqual(len(c), 6)
        self.assertEqual(c["sorgo_siembra_pct"].iloc[-1], 55)
        self.assertEqual(c["trigo_cosecha_cosechada_ha"].iloc[-1], 4_532_170)
        self.assertEqual(a.validar(c, df), [])

    def test_validar_porcentaje_fuera_de_rango(self):
        df = pd.DataFrame([{"fecha": pd.Timestamp("2026-12-17"), "soja_siembra_pct": 120}]).reindex(
            columns=["fecha", *a.COLUMNAS])
        self.assertTrue(any("soja_siembra_pct" in e for e in a.validar(df, None)))


if __name__ == "__main__":
    unittest.main()
