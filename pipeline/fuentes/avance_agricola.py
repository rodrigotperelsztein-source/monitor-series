"""Avance semanal de la siembra y la cosecha de los principales cultivos (total país).

Fuente: Secretaría de Agricultura, Ganadería y Pesca, Dirección de Estimaciones Agrícolas, informe semanal
(sale los jueves; ver _magyp.py). Es el equivalente oficial del Panorama Agrícola Semanal de la Bolsa de Cereales
de Buenos Aires, cuyo sitio rechaza las descargas desde GitHub.

Cada informe trae, para los cultivos que se están sembrando o cosechando, un cuadro por delegación con el avance
de las últimas seis semanas y el total país de la campaña en curso y de la anterior. De cada cuadro se toma el
total país:
  - <cultivo>_siembra_pct: porcentaje sembrado del área a sembrar;
  - <cultivo>_siembra_pct_anterior: lo mismo en la campaña anterior a igual fecha;
  - <cultivo>_siembra_area_ha: área a sembrar estimada en ese informe;
  - <cultivo>_cosecha_pct: porcentaje cosechado del área sembrada que se va a cosechar (sin la perdida);
  - <cultivo>_cosecha_pct_anterior: lo mismo en la campaña anterior a igual fecha;
  - <cultivo>_cosecha_area_ha: área sembrada;
  - <cultivo>_cosecha_cosechada_ha: hectáreas cosechadas (el informe la da solo para su última semana).

Una fila por semana (la fecha de cada columna del cuadro, normalmente un jueves). Cada informe repite las cinco
semanas anteriores, así que el último reemplaza lo que ya estaba guardado de esas semanas; un cultivo que no está
en el informe (fuera de temporada) queda vacío. El porcentaje vuelve a cero cuando empieza otra campaña.
"""

import re
from datetime import date

import pandas as pd

from pipeline.fuentes import _magyp
from pipeline.fuentes._indec import Columna

ID = "avance_agricola"
NOMBRE = "Avance semanal de siembra y cosecha por cultivo, total país (Secretaría de Agricultura)"
PAGINA = _magyp.INFORMES
URL = _magyp.INFORMES
EXTENSION = "pdf"
FRECUENCIA = "D"  # semanal: las fechas son las del cuadro (jueves)
MAX_DIAS_SIN_NOVEDAD = 21  # un informe por semana; tolera un feriado y una semana de demora
ORGANISMO = "Secretaría de Agricultura, Ganadería y Pesca (Estimaciones Agrícolas)"
UNIDAD = "%"
PRIMER_PERIODO = "2026-11-12"
CALENDARIO = ""
GUARDAR_ORIGINAL = False  # el PDF pesa unos 2 MB por semana

CULTIVOS = {"trigo": "trigo", "cebada": "cebada", "maiz": "maíz", "soja": "soja", "girasol": "girasol",
            "sorgo": "sorgo", "mani": "maní", "algodon": "algodón"}
LABORES = {"siembra": "siembra", "cosecha": "cosecha"}

COLUMNAS = {}
for _c, _n in CULTIVOS.items():
    _N = _n.capitalize()
    COLUMNAS[f"{_c}_siembra_pct"] = Columna("", f"{_N}: avance de la siembra")
    COLUMNAS[f"{_c}_siembra_pct_anterior"] = Columna("", f"{_N}: avance de la siembra, campaña anterior a igual fecha")
    COLUMNAS[f"{_c}_siembra_area_ha"] = Columna("", f"{_N}: área a sembrar", unidad="Hectáreas")
    COLUMNAS[f"{_c}_cosecha_pct"] = Columna("", f"{_N}: avance de la cosecha")
    COLUMNAS[f"{_c}_cosecha_pct_anterior"] = Columna("", f"{_N}: avance de la cosecha, campaña anterior a igual fecha")
    COLUMNAS[f"{_c}_cosecha_area_ha"] = Columna("", f"{_N}: área sembrada (para cosecha)", unidad="Hectáreas")
    COLUMNAS[f"{_c}_cosecha_cosechada_ha"] = Columna("", f"{_N}: área cosechada", unidad="Hectáreas")

_TITULO = re.compile(r"AVANCE DE LA (SIEMBRA|COSECHA) DE ([A-Z]+)")
_FECHA = re.compile(r"Informe Semanal al (\d{1,2}) de ([a-z]+) de (\d{4})", re.I)
_SEMANAS = re.compile(r"^(\d{2}/\d{2})(?: \d{2}/\d{2}){5}$")
_CAMPANIA = re.compile(r"^(\d{2})/(\d{2}) (.+)$")
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre"]


def bajar(descargar, hoy: date) -> tuple[str, bytes]:
    url = _magyp.ultimos_informes(descargar, hoy)["semanal"]
    return url, descargar(url, minimo=100_000)


def _numero(s: str) -> float:
    """1.341.042 -> 1341042; 28,9 -> 28.9."""
    if not re.fullmatch(r"\d{1,3}(?:\.\d{3})*(?:,\d+)?|\d+(?:,\d+)?", s):
        raise ValueError(f"No es un número: {s!r}")
    return float(s.replace(".", "").replace(",", "."))


def fecha_del_informe(paginas: list[str]) -> date:
    for t in paginas[:3]:
        m = _FECHA.search(_magyp.sin_tildes(t))
        if m and m[2].lower() in _MESES:
            return date(int(m[3]), _MESES.index(m[2].lower()) + 1, int(m[1]))
    raise ValueError("No encontré la fecha del informe semanal.")


def _semanas(texto: str, informe: date) -> list[date]:
    for linea in texto.splitlines():
        if _SEMANAS.match(linea.strip()):
            out = []
            for dm in linea.split():
                d, m = (int(x) for x in dm.split("/"))
                out.append(date(informe.year - (m > informe.month), m, d))
            return out
    raise ValueError("No encontré las fechas de las semanas en el cuadro.")


def _alinear(valores: list[float], n: int = 6) -> list[float | None]:
    """Las semanas sin dato quedan en blanco al principio del renglón: se alinea a la derecha."""
    if len(valores) > n:
        raise ValueError(f"Más de {n} porcentajes en un renglón: {valores}")
    return [None] * (n - len(valores)) + valores


def cuadros(paginas: list[str]) -> dict[tuple[str, str], str]:
    """Texto de cada cuadro de avance, por (cultivo, labor). Un cuadro puede seguir en la página siguiente."""
    out: dict[tuple[str, str], str] = {}
    for t in paginas:
        m = _TITULO.search(_magyp.sin_tildes(t).upper())
        if not m:
            continue
        cultivo = m[2].lower()
        if cultivo in CULTIVOS:
            clave = (cultivo, m[1].lower())
            out[clave] = out.get(clave, "") + "\n" + t
    return out


def total_pais(texto: str, labor: str) -> dict:
    """Renglones del total país: campaña en curso (antes del rótulo) y anterior (después)."""
    # Algunos números salen partidos ("4 .532.170").
    texto = re.sub(r"(\d) \.(\d{3})", r"\1.\2", texto)
    lineas = [ln.strip() for ln in texto.splitlines()]
    for i, ln in enumerate(lineas):
        if _magyp.sin_tildes(ln).upper() != "TOTAL PAIS" or i == 0:
            continue
        m = _CAMPANIA.match(lineas[i - 1])
        if not m:
            break
        nums = [_numero(x) for x in m[3].split()]
        res = {"campania": 2000 + int(m[1]), "area": nums[0]}
        if labor == "cosecha":
            if len(nums) < 4:
                raise ValueError(f"Renglón del total país incompleto: {lineas[i - 1]!r}")
            res["pct"], res["cosechada"] = _alinear(nums[1:-2]), nums[-1]
        else:
            res["pct"] = _alinear(nums[1:])
        res["pct_anterior"] = [None] * 6
        if i + 1 < len(lineas):
            m2 = _CAMPANIA.match(lineas[i + 1])
            if m2:
                ant = [_numero(x) for x in m2[3].split()][1:]
                res["pct_anterior"] = _alinear(ant[:6] if len(ant) > 6 else ant)
        return res
    raise ValueError("No encontré el total país en el cuadro.")


def leer(contenido: bytes, columnas=COLUMNAS) -> pd.DataFrame:
    paginas = _magyp._texto_paginas(contenido)
    informe = fecha_del_informe(paginas)
    encontrados = cuadros(paginas)
    if not encontrados:
        raise ValueError(f"El informe semanal del {informe:%d/%m/%Y} no trae cuadros de avance de siembra ni cosecha.")
    filas: dict[date, dict] = {}
    for (cultivo, labor), texto in encontrados.items():
        semanas = _semanas(texto, informe)
        tot = total_pais(texto, labor)
        for j, d in enumerate(semanas):
            f = filas.setdefault(d, {"fecha": pd.Timestamp(d)})
            f[f"{cultivo}_{labor}_pct"] = tot["pct"][j]
            f[f"{cultivo}_{labor}_pct_anterior"] = tot["pct_anterior"][j]
            f[f"{cultivo}_{labor}_area_ha"] = tot["area"]
        if labor == "cosecha":
            filas[semanas[-1]][f"{cultivo}_cosecha_cosechada_ha"] = tot["cosechada"]
    df = pd.DataFrame(sorted(filas.values(), key=lambda f: f["fecha"]))
    return df.reindex(columns=["fecha", *columnas])


def combinar(nuevo: pd.DataFrame, anterior: pd.DataFrame | None) -> pd.DataFrame:
    """El informe nuevo reemplaza las semanas que repite; lo que no trae (vacío) se toma de lo guardado."""
    if anterior is None or not len(anterior):
        return nuevo
    a = anterior.reindex(columns=nuevo.columns).set_index("fecha")
    n = nuevo.set_index("fecha")
    out = n.combine_first(a).reindex(columns=n.columns)
    return out.sort_index().reset_index()


def validar(nuevo: pd.DataFrame, anterior: pd.DataFrame | None, columnas=COLUMNAS) -> list[str]:
    errores = []
    if list(nuevo.columns) != ["fecha", *columnas]:
        return [f"Columnas inesperadas: {list(nuevo.columns)}"]
    if not nuevo["fecha"].is_monotonic_increasing or nuevo["fecha"].duplicated().any():
        errores.append("Fechas desordenadas o repetidas.")
    datos = [c for c in columnas if nuevo[c].notna().any()]
    if not any(c.endswith("_pct") for c in datos):
        errores.append("Ningún cultivo tiene avance.")
    for c in datos:
        v = nuevo[c].dropna()
        if c.endswith(("_pct", "_pct_anterior")) and not v.between(0, 100).all():
            errores.append(f"{c}: porcentaje fuera de 0-100.")
        if c.endswith("_ha") and not v.between(0, 25e6).all():
            errores.append(f"{c}: hectáreas fuera de rango.")
    for c in [c for c in datos if c.endswith("_area_ha")]:
        if not nuevo[c].dropna().between(1_000, 25e6).all():
            errores.append(f"{c}: área fuera de rango (1.000-25 millones de ha).")
    return errores
