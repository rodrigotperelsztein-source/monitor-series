"""Precios internacionales del gas natural y del GNL: promedio mensual, en dólares por millón de BTU.

Fuente: Banco Mundial, "Commodity Price Data" (The Pink Sheet), planilla CMO-Historical-Data-Monthly.xlsx, hoja
"Monthly Prices". Se publica el segundo o tercer día hábil de cada mes con el mes anterior. Tres series:
  - gas_eeuu: gas natural en EE.UU., spot Henry Hub (Luisiana), desde 1960;
  - gas_europa: gas natural en Europa, TTF (Países Bajos), desde 1960 (antes de 2015, precio de importación
    promedio de Alemania);
  - gnl_japon: gas natural licuado (GNL) puesto en Japón, precio de importación promedio (CIF), desde 1977.
    Sirve como referencia del precio del GNL en Asia, que no tiene una serie diaria abierta (el JKM es pago).

La dirección de la planilla cambia cada año (la carpeta lleva el año), así que se busca el enlace en la página de
mercados de commodities del Banco Mundial; si la página no responde, se usa la última dirección conocida.
Las columnas se buscan por su nombre, no por posición. El Banco Mundial revisa los últimos meses; las
diferencias quedan en data/revisiones/.
"""

import io
import re
from datetime import date
from urllib.parse import urlparse

import pandas as pd

from pipeline.fuentes._indec import Columna

ID = "gas_internacional"
NOMBRE = "Gas natural y GNL: precios internacionales, promedio mensual (Banco Mundial, Pink Sheet)"
PAGINA = "https://www.worldbank.org/en/research/commodity-markets"
URL = ("https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/"
       "CMO-Historical-Data-Monthly.xlsx")  # última dirección conocida (dic-2026)
EXTENSION = "xlsx"
FRECUENCIA = "M"
ORGANISMO = "Banco Mundial (Pink Sheet)"
UNIDAD = "Dólares por millón de BTU"
PRIMER_PERIODO = "1960-01-01"
CALENDARIO = ""
GUARDAR_ORIGINAL = False  # planilla de todas las commodities (600 KB) que se baja todos los días

# id: (encabezado exacto en la planilla, nombre)
SERIES = {
    "gas_eeuu": ("Natural gas, US", "Gas natural, EE.UU. (Henry Hub), promedio del mes"),
    "gas_europa": ("Natural gas, Europe", "Gas natural, Europa (TTF), promedio del mes"),
    "gnl_japon": ("Liquefied natural gas, Japan", "GNL puesto en Japón (precio de importación), promedio del mes"),
}
COLUMNAS = {cid: Columna("", n) for cid, (_, n) in SERIES.items()}
HOJA = "Monthly Prices"


def _enlace(html: str) -> str | None:
    for href in re.findall(r'href="([^"]+/CMO-Historical-Data-Monthly\.xlsx)"', html):
        u = urlparse(href)
        if u.scheme == "https" and u.hostname == "thedocs.worldbank.org":
            return href
    return None


def bajar(descargar, hoy: date) -> tuple[str, bytes]:
    url = URL
    try:
        url = _enlace(descargar(PAGINA, minimo=5_000).decode("utf-8", "replace")) or URL
    except Exception as e:  # noqa: BLE001 — sin la página se prueba la última dirección conocida
        print(f"  aviso: no pude leer la página del Banco Mundial ({e}); uso la última dirección conocida")
    return url, descargar(url, minimo=200_000)


def leer(contenido: bytes, columnas=COLUMNAS) -> pd.DataFrame:
    hoja = pd.read_excel(io.BytesIO(contenido), sheet_name=HOJA, header=None)
    fila_enc = next((i for i in range(15) if str(hoja.iloc[i, 1]).strip() == "Crude oil, average"), None)
    if fila_enc is None:
        raise ValueError(f"No encontré la fila de encabezados en la hoja {HOJA!r}.")
    encabezados = [str(v).strip() for v in hoja.iloc[fila_enc]]
    unidades = [str(v).strip() for v in hoja.iloc[fila_enc + 1]]
    datos = hoja.iloc[fila_enc + 2:]
    periodo = datos[0].astype(str).str.strip()
    ok = periodo.str.fullmatch(r"\d{4}M\d{2}")
    out = pd.DataFrame({"fecha": pd.to_datetime(periodo[ok].str.replace("M", "-") + "-01", format="%Y-%m-%d")})
    for cid in columnas:
        enc = SERIES[cid][0]
        if encabezados.count(enc) != 1:
            raise ValueError(f"La columna {enc!r} no está (o está repetida) en la planilla.")
        j = encabezados.index(enc)
        if unidades[j] != "($/mmbtu)":
            raise ValueError(f"{enc}: la unidad cambió a {unidades[j]!r} (se esperaba $/mmbtu).")
        out[cid] = pd.to_numeric(datos.loc[ok, j], errors="coerce").values  # "…" = sin dato
    actualizado = str(hoja.iloc[3, 0]) if len(hoja) > 3 else ""
    out = out.reset_index(drop=True)
    out.attrs["actualizado"] = actualizado.replace("Updated on", "").strip()
    return out[["fecha", *columnas]]


def meta_extra(nuevo: pd.DataFrame) -> dict:
    return {"planilla_actualizada": nuevo.attrs.get("actualizado")}


def validar(nuevo: pd.DataFrame, anterior: pd.DataFrame | None, columnas=COLUMNAS) -> list[str]:
    errores = []
    if list(nuevo.columns) != ["fecha", *columnas]:
        return [f"Columnas inesperadas: {list(nuevo.columns)}"]
    if nuevo["fecha"].min() != pd.Timestamp(PRIMER_PERIODO):
        errores.append(f"La serie no empieza en {PRIMER_PERIODO[:7]}.")
    esperadas = pd.date_range(nuevo["fecha"].min(), nuevo["fecha"].max(), freq="MS")
    if not nuevo["fecha"].reset_index(drop=True).equals(pd.Series(esperadas, name="fecha")):
        errores.append("Los meses no son consecutivos o están repetidos.")
    ultimo = nuevo.iloc[-1]
    for cid in columnas:
        v = nuevo[cid].dropna()
        # Máximo histórico: el gas en Europa promedió unos 70 dólares en agosto de 2022.
        if not v.between(0.05, 150).all():
            errores.append(f"{cid}: precio fuera de rango (0,05 a 150 dólares por millón de BTU).")
        if pd.isna(ultimo[cid]):
            errores.append(f"{cid}: falta el último mes ({ultimo['fecha']:%m/%Y}).")
        if len(v) < 500:
            errores.append(f"{cid}: solo {len(v)} meses con dato.")
    if nuevo["fecha"].max() < pd.Timestamp(date.today()).to_period("M").to_timestamp() - pd.DateOffset(months=3):
        errores.append(f"El último mes ({nuevo['fecha'].max():%m/%Y}) tiene más de tres meses de atraso.")
    if anterior is not None and len(anterior):
        if nuevo["fecha"].max() < anterior["fecha"].max():
            errores.append("La planilla nueva termina antes que la guardada.")
        comunes = nuevo.merge(anterior, on="fecha", suffixes=("", "_ant"))
        viejos = comunes["fecha"] < nuevo["fecha"].max() - pd.DateOffset(months=24)
        for cid in columnas:
            if f"{cid}_ant" in comunes:
                dif = (comunes.loc[viejos, cid] - comunes.loc[viejos, f"{cid}_ant"]).abs()
                if (dif > 0.5).any():
                    errores.append(f"{cid}: {int((dif > 0.5).sum())} meses de hace más de dos años cambiaron más de "
                                   "50 centavos contra la versión guardada.")
    return errores
