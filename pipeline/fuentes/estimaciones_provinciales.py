"""Estimaciones agrícolas por provincia: superficie sembrada, cosechada y producción, por cultivo y campaña.

Fuente: datos abiertos de la Secretaría de Agricultura, Ganadería y Pesca, dataset "Estimaciones agrícolas"
(https://datos.magyp.gob.ar/dataset/estimaciones-agricolas). El CSV cambia de nombre en cada publicación
(estimaciones-agricolas-AAAA-MM.csv), así que el enlace se busca en la página del dataset (ver _enlace.py).

El archivo viene por departamento, con unas 160.000 filas desde la campaña 1969/1970 y 41 cultivos. Acá se suman
los departamentos a total por provincia y se guardan los diecisiete cultivos extensivos que interesan, desde la
campaña 2010/2011. Las hortalizas, frutales y cultivos regionales del archivo quedan afuera.

Una fila por campaña, con fecha el 1 de julio del año en que empieza (2024/2025 -> 2024-07-01), que es cuando
arranca el año agrícola. Por cultivo y provincia, tres columnas: superficie sembrada, superficie cosechada y
producción. Son 175 pares cultivo-provincia con datos y 525 columnas; el archivo es ancho por la misma razón que
ipc_aperturas, que tiene 547.

Las campañas cerradas se revisan: la Secretaría corrige estimaciones viejas, así que las revisiones quedan
registradas (REGISTRAR_REVISIONES, por defecto en True).
"""

import io
from datetime import date

import pandas as pd

from pipeline.fuentes import _enlace
from pipeline.fuentes._indec import Columna, slug

ID = "estimaciones_provinciales"
NOMBRE = "Estimaciones agrícolas por provincia: superficie y producción por cultivo (Secretaría de Agricultura)"
PAGINA = "https://datos.magyp.gob.ar/dataset/estimaciones-agricolas"
URL = PAGINA
EXTENSION = "csv"
FRECUENCIA = "A"
ORGANISMO = "Secretaría de Agricultura, Ganadería y Pesca (Estimaciones Agrícolas)"
UNIDAD = "Toneladas"
PRIMER_PERIODO = "2010-07-01"
CALENDARIO = ""
GUARDAR_ORIGINAL = False       # son 15 MB por publicación y el dato que se guarda es el agregado
# La Secretaría republica el dataset cada varios meses, sin fecha fija: el nombre del archivo que estaba en
# diciembre de 2026 era el de marzo de 2026. Se tolera un año y medio sin novedades antes de avisar.
MAX_DIAS_SIN_NOVEDAD = 550

PATRON = r"/download/estimaciones-agricolas-\d{4}-\d{2}\.csv$"
PRIMERA_CAMPANIA = "2010/2011"

# Las provincias en que cada cultivo tiene datos desde 2010/2011. Está escrito y no deducido del archivo porque
# las columnas de una serie no pueden cambiar sin que nos enteremos: si aparece un par nuevo (un cultivo que
# llega a una provincia donde no se sembraba), leer() corta y avisa en vez de descartarlo en silencio.
PAMPA = ["Buenos Aires", "Córdoba", "Entre Ríos", "La Pampa", "San Luis", "Santa Fe"]
NORTE = ["Catamarca", "Chaco", "Formosa", "Jujuy", "Salta", "Santiago del Estero", "Tucumán"]
CULTIVOS: dict[str, list[str]] = {
    "soja total": [*PAMPA, *NORTE, "Corrientes", "Misiones"],
    "maíz": [*PAMPA, *NORTE, "Corrientes", "Misiones"],
    "trigo total": [*PAMPA, *NORTE, "Corrientes"],
    "trigo candeal": [*PAMPA, "Catamarca", "Formosa", "Salta", "Santiago del Estero", "Tucumán"],
    "girasol": [*PAMPA, "Catamarca", "Chaco", "Corrientes", "Formosa", "Salta", "Santiago del Estero", "Tucumán"],
    "sorgo": [*PAMPA, *NORTE, "Corrientes"],
    "cebada total": [*PAMPA, "Salta", "Santiago del Estero", "Tucumán"],
    "arroz": ["Chaco", "Corrientes", "Entre Ríos", "Formosa", "Santa Fe"],
    "maní": ["Buenos Aires", "Córdoba", "La Pampa", "San Luis", "Santa Fe",   # sin Entre Ríos
             "Catamarca", "Jujuy", "Salta", "Santiago del Estero", "Tucumán"],
    "centeno": [*PAMPA, "Catamarca", "Corrientes", "Salta", "Santiago del Estero", "Tucumán"],
    "avena": [*PAMPA, "Corrientes", "Jujuy", "Salta", "Santiago del Estero", "Tucumán"],
    "alpiste": ["Buenos Aires", "Córdoba", "Entre Ríos", "La Pampa", "Salta", "Santa Fe"],
    "cártamo": ["Buenos Aires", "Córdoba", "La Pampa", "Santa Fe", "Chaco", "Formosa", "Jujuy", "Salta",
                "Santiago del Estero"],
    "colza": [*PAMPA, "Catamarca", "Chaco", "Salta", "Santiago del Estero", "Tucumán"],
    "lino": ["Buenos Aires", "Córdoba", "Entre Ríos", "Salta", "Santa Fe"],
    "mijo": ["Buenos Aires", "Córdoba", "Entre Ríos", "La Pampa", "San Luis", "Chaco", "Salta"],
    "poroto total": ["Buenos Aires", "Córdoba", "San Luis", "Catamarca", "Chaco", "Jujuy", "Salta",
                     "Santiago del Estero", "Tucumán"],
}
# Columna del CSV -> sufijo y nombre de la serie. La producción viene en toneladas métricas.
MEDIDAS = {"superficie_sembrada_ha": ("sembrada_ha", "superficie sembrada", "Hectáreas"),
           "superficie_cosechada_ha": ("cosechada_ha", "superficie cosechada", "Hectáreas"),
           "produccion_tm": ("produccion_t", "producción", "Toneladas")}

PARES = [(c, p) for c, provincias in CULTIVOS.items() for p in sorted(provincias)]
COLUMNAS = {}
for _cultivo, _provincia in PARES:
    for _origen, (_sufijo, _que, _unidad) in MEDIDAS.items():
        COLUMNAS[f"{slug(_cultivo)}_{slug(_provincia)}_{_sufijo}"] = Columna(
            "", f"{_cultivo.capitalize()} en {_provincia}: {_que}", unidad=_unidad)


def campania_a_fecha(campania: str) -> pd.Timestamp:
    """"2024/2025" -> 2024-07-01, el arranque del año agrícola."""
    return pd.Timestamp(year=int(campania.split("/")[0]), month=7, day=1)


def bajar(descargar, hoy: date) -> tuple[str, bytes]:
    url = _enlace.buscar(descargar, PAGINA, PATRON)
    return url, descargar(url, minimo=5_000_000)


def leer(contenido: bytes, columnas=COLUMNAS) -> pd.DataFrame:
    crudo = pd.read_csv(io.BytesIO(contenido),
                        usecols=["cultivo", "campania", "provincia", *MEDIDAS],
                        dtype={"cultivo": str, "campania": str, "provincia": str})
    crudo = crudo[crudo["campania"] >= PRIMERA_CAMPANIA]

    faltan = [c for c in CULTIVOS if c not in set(crudo["cultivo"])]
    if faltan:
        raise ValueError(f"El archivo no trae estos cultivos: {', '.join(faltan)}.")

    # Control de cobertura: lo que se guarda por provincia tiene que dar el mismo total que todo el archivo para
    # ese cultivo y campaña. Si no da, es que hay un par cultivo-provincia que no está en CULTIVOS y se estaría
    # perdiendo producción sin que se note.
    for cultivo, provincias in CULTIVOS.items():
        c = crudo[crudo["cultivo"] == cultivo]
        sobran = sorted(set(c[c["produccion_tm"] > 0]["provincia"]) - set(provincias))
        if sobran:
            campanias = sorted(set(c[c["provincia"].isin(sobran)]["campania"]))
            raise ValueError(f"{cultivo}: el archivo trae producción en {', '.join(sobran)}, que no está en "
                             f"CULTIVOS (campañas {campanias[0]} a {campanias[-1]}). Hay que agregarla.")

    filas = []
    for campania, bloque in crudo.groupby("campania", sort=True):
        fila = {"fecha": campania_a_fecha(campania)}
        porpro = bloque.groupby(["cultivo", "provincia"], sort=False)[list(MEDIDAS)].sum()
        for cultivo, provincia in PARES:
            valores = porpro.loc[(cultivo, provincia)] if (cultivo, provincia) in porpro.index else None
            for origen, (sufijo, _que, _unidad) in MEDIDAS.items():
                nombre = f"{slug(cultivo)}_{slug(provincia)}_{sufijo}"
                fila[nombre] = None if valores is None else float(valores[origen])
        filas.append(fila)
    return pd.DataFrame(filas, columns=["fecha", *columnas]).sort_values("fecha").reset_index(drop=True)


def validar(nuevo: pd.DataFrame, anterior: pd.DataFrame | None, columnas=COLUMNAS) -> list[str]:
    errores = []
    if list(nuevo.columns) != ["fecha", *columnas]:
        return [f"Columnas inesperadas: {len(nuevo.columns)} en vez de {len(columnas) + 1}"]
    if len(nuevo) < 14:
        errores.append(f"Muy pocas campañas: {len(nuevo)} (desde {PRIMERA_CAMPANIA} tiene que haber 15 o más).")
    if (nuevo["fecha"].dt.month != 7).any():
        errores.append("Hay fechas que no son 1 de julio.")

    # Sembrada >= cosechada: se puede sembrar y perder el lote, nunca cosechar de más.
    for cultivo, provincia in PARES:
        base = f"{slug(cultivo)}_{slug(provincia)}"
        s, c = nuevo[f"{base}_sembrada_ha"], nuevo[f"{base}_cosechada_ha"]
        mal = (c > s + 1) & s.notna() & c.notna()
        if mal.any():
            i = mal.idxmax()
            errores.append(f"{base}: cosechada mayor que sembrada en {nuevo.loc[i, 'fecha']:%Y}: "
                           f"{c[i]:,.0f} ha contra {s[i]:,.0f} ha sembradas.")
    if len(errores) > 6:
        errores = [*errores[:6], f"…y {len(errores) - 6} problema(s) más del mismo tipo."]

    # Las producciones nacionales de los cultivos grandes, como control de orden de magnitud.
    topes = {"soja total": (25e6, 90e6), "maíz": (15e6, 130e6), "trigo total": (8e6, 50e6), "girasol": (1e6, 15e6)}
    for cultivo, (lo, hi) in topes.items():
        cols = [f"{slug(cultivo)}_{slug(p)}_produccion_t" for p in CULTIVOS[cultivo]]
        total = nuevo[cols].sum(axis=1)
        fuera = total[~total.between(lo, hi)]
        if len(fuera):
            errores.append(f"{cultivo}: producción nacional fuera de {lo / 1e6:,.0f}-{hi / 1e6:,.0f} M t en "
                           f"{len(fuera)} campaña(s), p. ej. {nuevo.loc[fuera.index[0], 'fecha']:%Y}: "
                           f"{fuera.iloc[0] / 1e6:,.1f} M t.")

    if anterior is not None and len(anterior):
        perdidas = set(anterior["fecha"]) - set(nuevo["fecha"])
        if perdidas:
            errores.append(f"Se perdieron campañas ya guardadas: {sorted(f'{f:%Y}' for f in perdidas)}.")
    return errores
