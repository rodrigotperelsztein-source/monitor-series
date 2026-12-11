"""Producción de gas natural, total, convencional y no convencional, en millones de m³ por mes.

Fuente: Secretaría de Energía, "Producción de Petróleo y Gas (Sesco Web)", tablas dinámicas desde
2019 (Capítulo IV, declaraciones juradas de las empresas por yacimiento). El sitio de Energía
(energia.gob.ar y datos.energia.gob.ar) no responde desde los servidores de GitHub; el archivo se
baja de argentina.gob.ar, que publica la misma tabla en la página de producción de petróleo y gas.

El Excel tiene dos tablas dinámicas con su copia de registros: la primera es petróleo y la segunda
gas (ver _pivot.py). De la de gas se usan los conceptos en miles de m³:
  - producción total: gas de alta, media y baja presión (es la suma que publica la Secretaría);
  - no convencional: "Gas No Convencional", que ya está incluido en el total (shale y tight; la
    base no separa por formación, así que Vaca Muerta no se puede aislar: lo más cercano es el
    no convencional de la cuenca Neuquina, que incluye también el tight gas de esa cuenca);
  - convencional: total menos no convencional.
La Secretaría rectifica meses anteriores: se toma siempre la versión nueva del archivo entero.
"""

import io
import re
import zipfile
from datetime import date

import pandas as pd

from pipeline.fuentes import _pivot
from pipeline.fuentes._indec import Columna

ID = "produccion_gas"
NOMBRE = "Producción de gas natural: total, convencional y no convencional"
PAGINA = "https://www.argentina.gob.ar/economia/energia/hidrocarburos/produccion-de-petroleo-y-gas"
URL = "https://www.argentina.gob.ar/sites/default/files/sescoweb_produccion_01.zip"
EXTENSION = "zip"
FRECUENCIA = "M"
ORGANISMO = "Secretaría de Energía (Sesco Web, Capítulo IV)"
UNIDAD = "Millones de m³"
PRIMER_PERIODO = "2019-01-01"
CALENDARIO = ""
# Se publica una vez por mes, hacia fin de mes (octubre de 2026 salió el 25 de noviembre).
DIAS_DEL_MES = range(15, 32)
GUARDAR_ORIGINAL = False  # 18 MB por mes; se puede volver a bajar

CACHE_GAS = 2
PRESIONES = ("Gas de Alta Presión (Mm3)", "Gas de Media Presión (Mm3)", "Gas de Baja Presión (Mm3)")
NO_CONV = "Gas No Convencional (Mm3)"

COLUMNAS = {
    "gas_total": Columna("", "Producción de gas natural, total del país"),
    "gas_convencional": Columna("", "Producción de gas natural convencional, total del país"),
    "gas_no_convencional": Columna("", "Producción de gas natural no convencional (shale y tight), total del país"),
    "gas_neuquina": Columna("", "Producción de gas natural, cuenca Neuquina"),
    "gas_nc_neuquina": Columna("", "Producción de gas natural no convencional, cuenca Neuquina"),
    "gas_total_diario": Columna("", "Producción de gas natural, total del país, promedio diario",
                                unidad="Millones de m³ por día"),
}


def _enlace(html: str) -> str | None:
    """El zip de producción desde 2019 que enlaza la página (Drupal le cambia el sufijo en cada subida)."""
    for href in re.findall(r'href="([^"]*/sescoweb_produccion(?:_\d+)?\.zip)"', html, flags=re.I):
        if href.startswith("/"):
            href = "https://www.argentina.gob.ar" + href
        if href.startswith("https://www.argentina.gob.ar/sites/default/files/"):
            return href
    return None


def bajar(descargar, hoy: date) -> tuple[str, bytes]:
    url = URL
    try:
        url = _enlace(descargar(PAGINA, minimo=5_000).decode("utf-8", "replace")) or URL
    except Exception as e:  # noqa: BLE001 — sin la página se prueba la última dirección conocida
        print(f"  aviso: no pude leer la página de producción ({e}); uso la última dirección conocida")
    return url, descargar(url, minimo=5_000_000)


def _xlsx(contenido: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        libros = [n for n in z.namelist() if n.lower().endswith(".xlsx")]
        if len(libros) != 1:
            raise ValueError(f"Se esperaba un Excel en el zip y hay {libros}.")
        return z.read(libros[0])


def leer(contenido: bytes, columnas=COLUMNAS) -> pd.DataFrame:
    xlsx = _xlsx(contenido)
    with zipfile.ZipFile(io.BytesIO(xlsx)) as z:
        conceptos = dict(_pivot.campos(z, CACHE_GAS)).get("concepto") or []
    faltan = [c for c in (*PRESIONES, NO_CONV) if c not in conceptos]
    if faltan:
        raise ValueError(f"La tabla de gas no tiene los conceptos {faltan} (tiene {conceptos}).")
    sumas, _ = _pivot.sumar(xlsx, ["anio", "mes", "concepto", "cuenca"], "cantidad",
                            prefiltro=("concepto", {*PRESIONES, NO_CONV}), cache=CACHE_GAS)
    df = pd.DataFrame([(*k, v) for k, v in sumas.items()], columns=["anio", "mes", "concepto", "cuenca", "v"])
    df["fecha"] = pd.to_datetime(df["anio"] + "-" + df["mes"].str.zfill(2) + "-01")
    df = df[df["fecha"] >= PRIMER_PERIODO]
    df["total"] = df["concepto"].isin(PRESIONES)
    neu = df["cuenca"].str.upper() == "NEUQUINA"
    g = lambda m: df[m].groupby("fecha")["v"].sum() / 1000  # noqa: E731  miles de m³ -> millones de m³
    out = pd.DataFrame({
        "gas_total": g(df["total"]),
        "gas_no_convencional": g(df["concepto"] == NO_CONV),
        "gas_neuquina": g(df["total"] & neu),
        "gas_nc_neuquina": g((df["concepto"] == NO_CONV) & neu),
    })
    out = out.reindex(pd.date_range(out.index.min(), out.index.max(), freq="MS", name="fecha")).fillna(0)
    out["gas_convencional"] = out["gas_total"] - out["gas_no_convencional"]
    out["gas_total_diario"] = out["gas_total"] / out.index.days_in_month
    return out.reset_index()[["fecha", *columnas]]


def validar(nuevo: pd.DataFrame, anterior: pd.DataFrame | None, columnas=COLUMNAS) -> list[str]:
    errores = []
    if list(nuevo.columns) != ["fecha", *columnas]:
        return [f"Columnas inesperadas: {list(nuevo.columns)}"]
    if nuevo["fecha"].min() != pd.Timestamp(PRIMER_PERIODO):
        errores.append(f"La serie no empieza en {PRIMER_PERIODO[:7]}.")
    esperado = pd.date_range(nuevo["fecha"].min(), nuevo["fecha"].max(), freq="MS")
    if len(esperado) != len(nuevo) or (nuevo["fecha"].to_numpy() != esperado.to_numpy()).any():
        errores.append("Los meses no son consecutivos o están repetidos.")
    # 2019-2026: entre 3.700 y 5.000 millones de m³ por mes (120 a 160 millones de m³ por día).
    fuera = nuevo.loc[~nuevo["gas_total"].between(2500, 8000), "fecha"]
    if len(fuera):
        errores.append(f"Producción total fuera de rango (2.500 a 8.000 millones de m³) en {[f'{x:%Y-%m}' for x in fuera[:5]]}.")
    if (nuevo["gas_no_convencional"] > nuevo["gas_total"] + 1e-6).any():
        errores.append("El no convencional supera al total.")
    if (nuevo["gas_nc_neuquina"] > nuevo["gas_neuquina"] + 1e-6).any() or (nuevo["gas_neuquina"] > nuevo["gas_total"] + 1e-6).any():
        errores.append("La cuenca Neuquina no cierra con el total.")
    if (nuevo["gas_no_convencional"] <= 0).any():
        errores.append("Hay meses sin producción no convencional (¿cambió el concepto?).")
    ultimo = nuevo["fecha"].max()
    if ultimo < pd.Timestamp.today().normalize() - pd.DateOffset(months=4):
        errores.append(f"El último mes ({ultimo:%Y-%m}) tiene más de cuatro meses.")
    if anterior is not None and len(anterior):
        if ultimo < anterior["fecha"].max():
            errores.append("El último mes es anterior al de la versión guardada.")
        comunes = nuevo.merge(anterior, on="fecha", suffixes=("", "_ant"))
        cambio = (comunes["gas_total"] / comunes["gas_total_ant"] - 1).abs()
        if (cambio > 0.10).any():
            errores.append(f"{int((cambio > 0.10).sum())} meses cambiaron más de 10% contra la versión guardada.")
    return errores
