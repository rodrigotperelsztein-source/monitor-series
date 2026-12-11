"""Gas natural Henry Hub: precio spot de cierre de cada día, en dólares por millón de BTU.

Fuente: U.S. Energy Information Administration (EIA), planilla diaria RNGWHHDd.xls ("Henry Hub Natural Gas Spot
Price"), desde el 07/01/1997, con datos de Refinitiv (LSEG). Es la referencia de precio del gas en EE.UU. y la base
con la que se fija el precio del GNL que exporta ese país (contratos indexados a Henry Hub más un margen de
licuefacción).

La EIA publica la planilla una vez por semana (los miércoles) con los datos hasta el día anterior, así que entre
miércoles y miércoles el último dato tiene unos días de atraso. No hace falta clave: es la misma serie que da la API
de la EIA. La página diaria de precios de la EIA no se usa: su precio de "Louisiana" es otro índice (SNL, del día
siguiente) y mezclarlo generaría diferencias falsas al llegar la planilla.

El promedio mensual de esta misma serie es el "Natural gas, US" del Banco Mundial (fuente `gas_internacional`).
"""

from datetime import date

import pandas as pd

from pipeline.fuentes import petroleo
from pipeline.fuentes._indec import Columna

ID = "henry_hub"
NOMBRE = "Gas natural Henry Hub: precio spot diario (EIA)"
PAGINA = "https://www.eia.gov/dnav/ng/hist/rngwhhdd.htm"
URL = "https://www.eia.gov/dnav/ng/hist_xls/RNGWHHDd.xls"
EXTENSION = "xls"
FRECUENCIA = "D"
ORGANISMO = "EIA (EE.UU.), con datos de Refinitiv"
UNIDAD = "Dólares por millón de BTU"
PRIMER_PERIODO = "1997-01-07"
CALENDARIO = ""
GUARDAR_ORIGINAL = False  # se baja todos los días; el original no aporta
MAX_DIAS_SIN_NOVEDAD = 14  # la planilla sale una vez por semana

COLUMNAS = {"henry_hub": Columna("", "Gas natural Henry Hub (Luisiana, EE.UU.), precio spot, cierre del día")}


def leer(contenido: bytes, columnas=COLUMNAS) -> pd.DataFrame:
    serie = petroleo._planilla(contenido, "RNGWHHD")  # noqa: SLF001 — mismo formato que las planillas del petróleo
    out = pd.DataFrame({"fecha": serie.index, "henry_hub": serie.values})
    return out[["fecha", *columnas]]


def validar(nuevo: pd.DataFrame, anterior: pd.DataFrame | None, columnas=COLUMNAS) -> list[str]:
    errores = []
    if list(nuevo.columns) != ["fecha", *columnas]:
        return [f"Columnas inesperadas: {list(nuevo.columns)}"]
    if nuevo["fecha"].min() != pd.Timestamp(PRIMER_PERIODO):
        errores.append(f"La serie no empieza el {PRIMER_PERIODO}.")
    if not nuevo["fecha"].is_monotonic_increasing or nuevo["fecha"].duplicated().any():
        errores.append("Las fechas no están ordenadas o hay repetidas.")
    if len(nuevo) < 5500:
        errores.append(f"La planilla trae solo {len(nuevo)} días (se esperan más de 5.500).")
    # Máximo histórico: 30,72 dólares (23/01/2026, ola de frío). Mínimo: 1,21.
    if not nuevo["henry_hub"].between(0.05, 80).all():
        errores.append("Precio fuera de rango (0,05 a 80 dólares por millón de BTU).")
    if nuevo["fecha"].max() < pd.Timestamp(date.today()) - pd.Timedelta(days=21):
        errores.append(f"El último dato ({nuevo['fecha'].max():%d/%m/%Y}) tiene más de tres semanas.")
    if anterior is not None and len(anterior):
        if anterior["fecha"].min() < nuevo["fecha"].min() or len(nuevo) < len(anterior) - 5:
            errores.append("La planilla nueva trae menos historia que la guardada.")
        comunes = nuevo.merge(anterior, on="fecha", suffixes=("", "_ant"))
        dif = (comunes["henry_hub"] - comunes["henry_hub_ant"]).abs()
        if (dif > 0.5).any():
            errores.append(f"{int((dif > 0.5).sum())} días cambiaron más de 50 centavos contra la versión guardada.")
    return errores
