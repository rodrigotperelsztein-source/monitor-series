"""Lógica del proceso que ya falló alguna vez o que no se ve hasta que falla."""

import argparse
import contextlib
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import pandas as pd

from pipeline import actualizar as a
from pipeline import indec_api
from pipeline.fuentes import (_api_indec, _fechas, acero, cammesa_balance, camiones_puertos, comercio_exterior,
    comex_gas, deuda, gas_internacional, produccion_gas, rem, ventas_combustibles)
from pipeline.fuentes import _trimestral


def _callado(f, *args, **kw):
    with contextlib.redirect_stdout(io.StringIO()):
        return f(*args, **kw)


class Camiones(unittest.TestCase):
    FILA = "{}-{} 3.816 115 448 796 5.175 937 2.242 0 82 1.882 32 5.175 112\n"

    def test_titulo_del_mes_anterior(self):
        # Noviembre de 2026: la página seguía titulada "Octubre 2026" con filas "1-nov", "2-nov"...
        tabla = "".join(self.FILA.format(d, "nov") for d in range(1, 7))
        self.assertEqual(_callado(camiones_puertos._mes_de_la_tabla, tabla, 2026, 10), (2026, 11))

    def test_titulo_dos_meses_atrasado(self):
        # Diciembre de 2026: la página seguía titulada "Octubre 2026" con filas "1-dic", "2-dic"...
        tabla = "".join(self.FILA.format(d, "dic") for d in range(1, 7))
        self.assertEqual(_callado(camiones_puertos._mes_de_la_tabla, tabla, 2026, 10), (2026, 12))
        tabla = "".join(self.FILA.format(d, "ene") for d in range(1, 4))
        self.assertEqual(_callado(camiones_puertos._mes_de_la_tabla, tabla, 2026, 10), (2027, 1))

    def test_cambio_de_anio(self):
        tabla = "".join(self.FILA.format(d, "ene") for d in range(1, 4))
        self.assertEqual(_callado(camiones_puertos._mes_de_la_tabla, tabla, 2026, 12), (2027, 1))

    def test_titulo_correcto_o_una_fila_mal_tipeada(self):
        tabla = "".join(self.FILA.format(d, "oct") for d in range(1, 9)) + self.FILA.format(9, "nov")
        self.assertEqual(camiones_puertos._mes_de_la_tabla(tabla, 2026, 10), (2026, 10))
        self.assertEqual(camiones_puertos._mes_de_la_tabla("1-10 " + "5 " * 13, 2026, 10), (2026, 10))

    def test_mes_que_no_es_el_siguiente(self):
        tabla = "".join(self.FILA.format(d, "mar") for d in range(1, 7))
        with self.assertRaises(ValueError):
            camiones_puertos._mes_de_la_tabla(tabla, 2026, 10)

    def test_filas(self):
        filas = camiones_puertos._filas(self.FILA.format(3, "nov"), 2026, 11)
        self.assertEqual((filas[0]["fecha"], filas[0]["total"], filas[0]["soja"]), (pd.Timestamp(2026, 11, 3), 5175, 1882))


class Acero(unittest.TestCase):
    PDF = "https://www.acero.org.ar/wp-content/uploads/2026/11/Produccion-Siderurgica-Argentina-1960-2026-.pdf"

    def _bajar(self, html: bytes, meta: dict | None):
        def descargar(url, minimo=0):
            return html if url == acero.PAGINA else b"%PDF " + url.encode()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(acero, "META", Path(d) / "acero.json"), \
                mock.patch.object(acero.time, "sleep"):
            if meta is not None:
                (Path(d) / "acero.json").write_text(json.dumps(meta))
            return _callado(acero.bajar, descargar, date(2026, 12, 13))

    def test_enlace_en_la_pagina(self):
        html = f'<a href="{self.PDF}">Producción</a>'.encode() + b" " * 3000
        self.assertEqual(self._bajar(html, None)[0], self.PDF)

    def test_pagina_sin_enlace_usa_el_de_la_ultima_vez(self):
        self.assertEqual(self._bajar(b"x" * 3000, {"url": self.PDF})[0], self.PDF)

    def test_sin_enlace_ni_uno_guardado_valido(self):
        for meta in (None, {"url": "https://otro.sitio/wp-content/uploads/2026/11/Produccion-Siderurgica-Argentina-x.pdf"}):
            with self.assertRaises(ValueError):
                self._bajar(b"x" * 3000, meta)


class Rem(unittest.TestCase):
    @staticmethod
    def _serie(ultimo_mes: str, vacias: tuple[str, ...]) -> pd.DataFrame:
        fechas = pd.date_range("2016-06-01", ultimo_mes, freq="MS")
        df = pd.DataFrame({"fecha": fechas, **{c: 1.0 for c in rem.COLUMNAS}})
        df.loc[df.index[-1], list(vacias)] = None
        return df

    def test_rotulos_de_noviembre_2026(self):
        # Encuesta de noviembre de 2026: el IPC pasó a "IPC nivel general-Nacional", el horizonte a "próx. 12 meses"
        # y los meses vienen como último día del mes. Se lee igual que una encuesta con el formato anterior.
        ipc_viejo, ipc_nuevo = "Precios minoristas (IPC nivel general; INDEC)", "Precios minoristas (IPC nivel general-Nacional; INDEC)"
        oct_, nov = pd.Timestamp(2026, 10, 31), pd.Timestamp(2026, 11, 30)
        filas = [
            (oct_, ipc_viejo, "var. % mensual", pd.Timestamp(2026, 10, 1), 1.8),
            (oct_, ipc_viejo, "var. % i.a.", "Próx. 12 meses", 21.8),
            (oct_, "PIB a precios constantes", "var. % prom. anual", 2026, 0.7),
            (nov, ipc_nuevo, "var. % mensual", pd.Timestamp(2026, 11, 30), 1.8),
            (nov, ipc_nuevo, "var. % mensual", pd.Timestamp(2026, 12, 31), 1.9),
            (nov, ipc_nuevo, "var. % i.a.; nov-27", "próx. 12 meses", 23.5),
            (nov, ipc_nuevo, "var. % i.a.; dic-26", "2026", 31.08),
            (nov, "Tipo de cambio nominal", "$/USD", pd.Timestamp(2026, 12, 31), 1616),
            (nov, "PIB a precios constantes", "var. % prom. anual", "2026", 0.6),
        ]
        d = pd.DataFrame(filas, columns=["Fecha de pronóstico", "Variable", "Referencia", "Período", "Mediana"])
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as xw:
            d.to_excel(xw, sheet_name="Base de Datos Completa", index=False, startrow=1)
        out = rem.leer(buf.getvalue()).set_index("fecha")
        self.assertEqual(out.loc["2026-10-01", "ipc_12m"], 21.8)
        nov_ = out.loc["2026-11-01"]
        self.assertEqual((nov_["ipc_mes"], nov_["ipc_mes_siguiente"], nov_["ipc_12m"], nov_["ipc_anio"]), (1.8, 1.9, 23.5, 31.08))
        self.assertEqual((nov_["tc_mes_siguiente"], nov_["pib_anio"]), (1616, 0.6))

    def test_encuesta_de_diciembre_sin_anio_en_curso(self):
        # Diciembre: el BCRA ya no pregunta por el año en curso (como en 2024-12 y 2025-12).
        df = self._serie("2026-12-01", ("pib_anio", "ipc_anio", "tc_fin_anio", "desocupacion_anio"))
        self.assertEqual(rem.validar(df, None), [])

    def test_falta_el_pib_en_una_encuesta_comun(self):
        errores = rem.validar(self._serie("2026-11-01", ("pib_anio",)), None)
        self.assertEqual(len(errores), 1)
        self.assertIn("2026-11", errores[0])
        self.assertIn("pib_anio", errores[0])


class ApiIndec(unittest.TestCase):
    def test_motivo_de_la_falta(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(indec_api, "CARPETA", Path(d)):
            (Path(d) / "ipc_nacional.json").write_text("{}")
            _api_indec.exigir("ipc_nacional")  # está: no avisa
            (Path(d) / indec_api.ESTADO).write_text(json.dumps({"pobreza_eph": "caida"}))
            with self.assertRaises(_api_indec.ApiNoDisponible) as e:
                _api_indec.exigir("ipc_nacional", "pobreza_eph")
            self.assertFalse(e.exception.token)  # API caída: aviso, no error
            (Path(d) / indec_api.ESTADO).write_text(json.dumps({"pobreza_eph": "token"}))
            with self.assertRaises(_api_indec.ApiNoDisponible) as e:
                _api_indec.exigir("pobreza_eph")
            self.assertTrue(e.exception.token)  # token rechazado: hay que enterarse

    def test_el_token_no_sale_en_los_mensajes(self):
        self.assertEqual(indec_api._limpio("falló con abc123 en la URL", "abc123"), "falló con *** en la URL")


class Horarios(unittest.TestCase):
    def test_calendario_espera_la_hora_de_publicacion(self):
        args = argparse.Namespace(fuentes=[], modo="calendario")
        hoy = date(2026, 11, 12)
        cal = pd.DataFrame({"fecha": [pd.Timestamp(hoy)], "titulo": ["Índice de precios al consumidor (IPC)"]})
        with mock.patch.object(a.calendario, "fechas", lambda nombre, c: [hoy] if nombre else []), \
                mock.patch.object(a, "fecha_cambio", lambda fid: None):
            self.assertEqual(a.elegir(args, hoy, cal, avisar=False, hora="15:59"), [])
            despues = a.elegir(args, hoy, cal, avisar=False, hora="16:00")
        self.assertIn("ipc", despues)
        self.assertNotIn("bcra", despues)  # sin calendario: no entra en modo calendario

    def test_ventana_del_mes_insiste_si_el_dato_se_atrasa(self):
        """ventas_combustibles se revisa del 20 a fin de mes, salvo que haga más de 35 días que no trae nada."""
        args = argparse.Namespace(fuentes=[], modo="completo")
        cal = pd.DataFrame({"fecha": [], "titulo": []})
        with mock.patch.object(a, "fecha_cambio", lambda fid: date(2026, 11, 24)):
            self.assertIn("ventas_combustibles", a.elegir(args, date(2026, 11, 25), cal, avisar=False))  # en ventana
            self.assertNotIn("ventas_combustibles", a.elegir(args, date(2026, 12, 3), cal, avisar=False))  # al día
        with mock.patch.object(a, "fecha_cambio", lambda fid: date(2026, 10, 24)):
            # 40 días sin novedades: el dato de octubre quedó sin bajar y no hay que esperar al 20 de diciembre.
            self.assertIn("ventas_combustibles", a.elegir(args, date(2026, 12, 3), cal, avisar=False))

    def test_ventas_combustibles_cae_al_espejo(self):
        """Si el sitio de Energía no responde, el archivo del mes sale del espejo más nuevo que exista."""
        pedidas = []

        def descargar(url, intentos=3, minimo=1000):
            pedidas.append(url)
            if "energia.gob.ar" in url or url.endswith(("_4.zip", "_3.zip")):
                raise RuntimeError("no responde")
            return b"zip"

        url, contenido = ventas_combustibles._actual(descargar)
        self.assertEqual(contenido, b"zip")
        self.assertTrue(url.endswith("td_ventas_mercado_2.zip"), url)  # el más alto que baja bien
        self.assertEqual(pedidas[0], ventas_combustibles.URL)  # Energía primero, el espejo después
        # El nombre sin sufijo es el histórico 2010-2019: no puede entrar como archivo del mes.
        self.assertNotIn("https://www.argentina.gob.ar/sites/default/files/td_ventas_mercado.zip", pedidas)

    def test_atrasos(self):
        cambios = {"bcra": date(2026, 11, 1), "ipc": date(2026, 10, 14), "electrodomesticos": date(2026, 8, 1)}
        with mock.patch.object(a, "fecha_cambio", lambda fid: cambios.get(fid)):
            r = {fid: (dias, tol) for fid, dias, tol in a.atrasos(date(2026, 11, 20))}
        self.assertEqual(r, {"bcra": (19, 10)})  # diaria con 19 días; IPC (37 de 50) y electrodomésticos (111 de 130), no


class Utilidades(unittest.TestCase):
    def test_nombres_con_fecha(self):
        self.assertEqual(_fechas.urls_mm_aa("a_{mm}_{aa}.xls", date(2027, 1, 5), 3), ["a_01_27.xls", "a_12_26.xls", "a_11_26.xls"])
        self.assertEqual(_fechas.urls_trimestre("c_{t}_{anio}.xls", date(2027, 2, 1), 3),
                         ["c_I_2027.xls", "c_IV_2026.xls", "c_III_2026.xls"])

    def test_meses_en_texto(self):
        self.assertEqual(deuda._mes("jul-26*"), pd.Timestamp(2026, 7, 1))
        self.assertEqual(deuda._mes("Sep-2019"), pd.Timestamp(2019, 9, 1))
        self.assertIsNone(deuda._mes("Total"))

    def test_cuadro_trimestral(self):
        trimestres = [f"{q}º trimestre" for _ in (2025, 2026) for q in (1, 2, 3, 4)]
        df = pd.DataFrame([[None, None, 2025, None, None, None, "2026 (2)", None, None, None],
                           [None, None, *trimestres],
                           ["B1B", "Producto interno bruto", *range(1, 9)]])
        (rotulo, serie), = _trimestral.filas(df)
        self.assertTrue(rotulo.startswith("B1B"))
        self.assertEqual((serie.index[0], serie.index[-1], serie.iloc[-1]), (pd.Period("2025Q1"), pd.Period("2026Q4"), 8))


def _zip(archivos: dict[str, str]) -> bytes:
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for nombre, texto in archivos.items():
            z.writestr(nombre, texto.encode("latin1"))
    return buf.getvalue()


class CammesaBalance(unittest.TestCase):
    """Hoja BALANCE con los rótulos de antes y con los de diciembre de 2026 ("Renovable - Hidráulica")."""

    def _planilla(self, renovable: str, hidraulica: str) -> bytes:
        filas = [["BALANCE TOTAL PASO MENSUAL", None, None, None], [None] * 4,
                 ["BALANCE", "TIPO", pd.Timestamp("2026-10-01"), pd.Timestamp("2026-11-01")]]
        demanda = [("Distribuidor", 80), ("Gran Usuario", 20), ("Exportacion", 1), ("Bombeo", 1), ("Consumos Internos", 1),
                   ("Perdidas", 7), ("TOTAL DEMANDA", 110)]
        oferta = [("Térmica", 40), ("Nuclear", 10), (renovable, 20), (hidraulica, 30), ("Importacion", 10),
                  ("TOTAL GENERACION", 110)]
        filas += [[None, r, v, v] for r, v in demanda + oferta]
        buf = io.BytesIO()
        pd.DataFrame(filas).to_excel(buf, sheet_name="BALANCE", header=False, index=False)
        return buf.getvalue()

    def test_rotulos(self):
        for renovable, hidraulica in (("Renovable (Ley 27 191)", "Hidráulica"),
                                      ("Renovable - Ley 27 191", "Renovable - Hidráulica")):
            with self.subTest(hidraulica=hidraulica):
                d = cammesa_balance.leer(self._planilla(renovable, hidraulica))
                self.assertEqual(list(d["generacion_renovable"]), [20, 20])
                self.assertEqual(list(d["generacion_hidraulica"]), [30, 30])


class ComercioExterior(unittest.TestCase):
    """Control de atraso: no falla en los días previos a la publicación del ICA, sí con un atraso real."""

    def _datos(self, ultimo: str) -> pd.DataFrame:
        fechas = pd.date_range("2024-01-01", ultimo, freq="MS")
        cols = list(comercio_exterior.COLUMNAS)
        d = pd.DataFrame({c: 100.0 for c in cols}, index=range(len(fechas)))
        rubros = [c for c in cols if c.startswith("expo_") and c[5:] in comercio_exterior.RUBROS]
        usos = [c for c in cols if c.startswith("impo_") and c[5:] in comercio_exterior.USOS]
        d["exportaciones"] = 100.0 * len(rubros)
        d["importaciones"] = 100.0 * len(usos)
        d["saldo"] = d["exportaciones"] - d["importaciones"]
        d.insert(0, "fecha", fechas)
        return d

    def _validar(self, ultimo: str, hoy: str) -> list[str]:
        with mock.patch.object(comercio_exterior, "_hoy", return_value=pd.Timestamp(hoy)):
            return comercio_exterior.validar(self._datos(ultimo), None)

    def test_dias_previos_a_la_publicacion(self):
        self.assertEqual(self._validar("2026-10-01", "2026-12-16"), [])

    def test_atraso_real(self):
        errores = self._validar("2026-08-01", "2026-12-16")
        self.assertEqual(len(errores), 1)
        self.assertIn("días de atraso", errores[0])


class ComexGas(unittest.TestCase):
    """Bases de comercio exterior del INDEC: el formato viejo (2002) y el nuevo (2025 en adelante)."""

    VIEJO_EXPO = ("Año;Mes;NCM;Pdes;Pnet(kg);FOB(u$s)\n"
                  "2002;01;27112100  ;208;   256717812,700;     20123126,00   \n"
                  "2002;01;27112100  ;412;            ,700;            5,00   \n"
                  "2002;02;10059010  ;208;         1000,000;          500,00   \n")
    VIEJO_IMPO = ("Año;Mes;NCM;Porg;Pnet(kg);CIF(u$s)\n"
                  "2002;01;27111100  ;212;          43,000;         1782,00   \n"
                  "2002;02;27111100  ;212;               s;               s   \n")
    NUEVO_EXPO = "Año;Mes;NCM;Pdes;Pnet(kg);FOB(USD)\n2026;03;27112100;203;5543339,500;1878778,98\n"
    NUEVO_IMPO = ("Año;mes;NCM;Porg;Pnet(kg);FOB(USD);Flete(USD);Seguro(USD);CIF(USD)\n"
                  "2026;03;27111100;224;1719920,000;985149,10;10000,00;9951,49;1005100,59\n")

    def test_elige_el_csv_que_prioriza_la_ncm(self):
        z = _zip({"expopm26.csv": "Año;Mes;NCM;Pdes;Pnet(kg);FOB(USD)\n2026;03;99999999;1;s;s\n",
                  "exponm26.csv": self.NUEVO_EXPO, "etotnm26.csv": "Tabla;Año\n"})
        filas, ultimo = comex_gas._filtrar(z, "exports")
        self.assertEqual((filas, ultimo), (["exp;2026-03;27112100;203;5543339,500;1878778,98"], "2026-03"))

    def test_formato_viejo_y_secreto(self):
        lineas = ["flujo;mes;ncm;pais;kg;usd"]
        for flujo, texto in (("exports", self.VIEJO_EXPO), ("imports", self.VIEJO_IMPO)):
            filas, ultimo = comex_gas._filtrar(_zip({f"{flujo[:4]}m02.csv": texto}), flujo)
            lineas += filas + [f"#ultimo;{flujo[:3]};2002;{ultimo}"]
        df = comex_gas.leer("\n".join(lineas).encode())
        self.assertEqual(list(df["fecha"]), [pd.Timestamp(2002, 1, 1), pd.Timestamp(2002, 2, 1)])
        enero, febrero = df.iloc[0], df.iloc[1]
        self.assertAlmostEqual(enero["gas_exp_t"], 256717.8134)  # incluye los 0,7 kg al país 412
        self.assertAlmostEqual(enero["gas_exp_chile_usd"], 20.123126)
        self.assertEqual(enero["gas_exp_brasil_usd"], 0)
        self.assertAlmostEqual(enero["gnl_imp_t"], 0.043)
        self.assertEqual(febrero["gas_exp_usd"], 0)  # sin operaciones: cero
        self.assertTrue(pd.isna(febrero["gnl_imp_usd"]))  # secreto estadístico: vacío
        self.assertEqual(df.attrs["meses_con_secreto"], ["2002-02"])

    def test_el_fin_es_el_ultimo_mes_de_ambos_archivos(self):
        lineas = ["flujo;mes;ncm;pais;kg;usd", "#ultimo;exp;2026;2026-10", "#ultimo;imp;2026;2026-09"]
        df = comex_gas.leer("\n".join(lineas).encode())
        self.assertEqual((df["fecha"].min(), df["fecha"].max()), (pd.Timestamp(2026, 1, 1), pd.Timestamp(2026, 9, 1)))


class GasInternacional(unittest.TestCase):
    def test_enlace_de_la_pagina(self):
        html = ('<a href="https://thedocs.worldbank.org/en/doc/abc-0050012027/related/CMO-Historical-Data-Monthly.xlsx">'
                '<a href="https://otro.example.com/CMO-Historical-Data-Monthly.xlsx">')
        self.assertEqual(gas_internacional._enlace(html),
                         "https://thedocs.worldbank.org/en/doc/abc-0050012027/related/CMO-Historical-Data-Monthly.xlsx")
        self.assertIsNone(gas_internacional._enlace('<a href="https://otro.example.com/CMO-Historical-Data-Monthly.xlsx">'))

    def test_leer(self):
        enc = ["", "Crude oil, average", "Natural gas, US", "Natural gas, Europe", "Liquefied natural gas, Japan"]
        uni = ["", "($/bbl)", "($/mmbtu)", "($/mmbtu)", "($/mmbtu)"]
        filas = [["World Bank Commodity Price Data"], [""], [""], ["Updated on December 02, 2026"], enc, uni,
                 ["1960M01", 1.63, 0.14, 0.40, "…"], ["1960M02", 1.63, 0.14, 0.40, "…"]]
        buf = io.BytesIO()
        pd.DataFrame(filas).to_excel(buf, sheet_name=gas_internacional.HOJA, header=False, index=False)
        df = gas_internacional.leer(buf.getvalue())
        self.assertEqual(list(df.columns), ["fecha", *gas_internacional.COLUMNAS])
        self.assertEqual(df["fecha"].iloc[-1], pd.Timestamp(1960, 2, 1))
        self.assertEqual(df["gas_europa"].iloc[0], 0.40)
        self.assertTrue(df["gnl_japon"].isna().all())
        self.assertEqual(df.attrs["actualizado"], "December 02, 2026")
        uni[3] = "($/kg)"
        buf = io.BytesIO()
        pd.DataFrame(filas).to_excel(buf, sheet_name=gas_internacional.HOJA, header=False, index=False)
        with self.assertRaises(ValueError):
            gas_internacional.leer(buf.getvalue())



class ProduccionGas(unittest.TestCase):
    def test_enlace_de_la_pagina(self):
        self.assertEqual(produccion_gas._enlace('<a href="/sites/default/files/sescoweb_produccion_02.zip">'),
                         "https://www.argentina.gob.ar/sites/default/files/sescoweb_produccion_02.zip")
        self.assertIsNone(produccion_gas._enlace('<a href="https://otro.example.com/sescoweb_produccion_01.zip">'))
        self.assertIsNone(produccion_gas._enlace('<a href="/sites/default/files/sescoweb_produccion_2009-2018.zip">'))


if __name__ == "__main__":
    unittest.main()
