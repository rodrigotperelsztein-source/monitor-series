"""Importaciones de gas natural licuado y exportaciones de gas natural por gasoducto, mensuales.

Fuente: INDEC, bases de microdatos de comercio exterior (comex.indec.gob.ar), un zip por año con
las operaciones por mes, posición NCM y país:
  - importaciones de GNL: NCM 2711.11.00 (gas natural licuado), valor CIF y peso neto;
  - exportaciones de gas natural en estado gaseoso: NCM 2711.21.00 (sale por gasoducto), valor FOB
    y peso neto, en total y a Chile, Brasil y Uruguay.

Cada zip trae un CSV de exportaciones (desde 2025 hay dos: uno que prioriza la NCM y otro que prioriza
el país en el secreto estadístico; se usa el que prioriza la NCM) y uno de importaciones. Los formatos
cambian con los años (en 2002 las columnas se llaman "FOB(u$s)" y "CIF(u$s)" y los números vienen
con espacios), así que las columnas se buscan por nombre. Los valores protegidos por secreto
estadístico ("s") dejan el mes vacío en vez de sumarlo incompleto.

La primera vez se bajan todos los años desde 2002; después, el año en curso y el anterior, que es lo
que el INDEC revisa. Un mes sin operaciones vale cero.
"""

import io
import re
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd

from pipeline.fuentes._indec import Columna

ID = "comex_gas"
NOMBRE = "Importaciones de GNL y exportaciones de gas natural por gasoducto"
PAGINA = "https://comex.indec.gob.ar/#/database"
BASE = "https://comex.indec.gob.ar/files/zips/{flujo}_{anio}_M.zip"
EXTENSION = "csv"
FRECUENCIA = "M"
ORGANISMO = "INDEC (bases de comercio exterior)"
UNIDAD = "Millones de dólares"
PRIMER_PERIODO = "2002-01-01"
CALENDARIO = ""
GUARDAR_ORIGINAL = False
REGISTRAR_REVISIONES = False
MAX_DIAS_SIN_NOVEDAD = 75

HISTORIA = Path(__file__).resolve().parents[2] / "data" / f"{ID}.csv"

GNL = "27111100"
GAS = "27112100"
PAISES = {"chile": "208", "brasil": "203", "uruguay": "225"}

# id -> (flujo, NCM, país o None, medida)
SERIES = {
    "gnl_imp_usd": ("imp", GNL, None, "usd"),
    "gnl_imp_t": ("imp", GNL, None, "t"),
    "gas_exp_usd": ("exp", GAS, None, "usd"),
    "gas_exp_t": ("exp", GAS, None, "t"),
}
for _p, _c in PAISES.items():
    SERIES[f"gas_exp_{_p}_usd"] = ("exp", GAS, _c, "usd")
    SERIES[f"gas_exp_{_p}_t"] = ("exp", GAS, _c, "t")

_NOMBRES = {"chile": "Chile", "brasil": "Brasil", "uruguay": "Uruguay"}
COLUMNAS = {
    "gnl_imp_usd": Columna("", "Importaciones de gas natural licuado (NCM 2711.11), valor CIF"),
    "gnl_imp_t": Columna("", "Importaciones de gas natural licuado (NCM 2711.11), peso neto", unidad="Toneladas"),
    "gas_exp_usd": Columna("", "Exportaciones de gas natural por gasoducto (NCM 2711.21), valor FOB, total"),
    "gas_exp_t": Columna("", "Exportaciones de gas natural por gasoducto (NCM 2711.21), peso neto, total",
                         unidad="Toneladas"),
}
for _p, _n in _NOMBRES.items():
    COLUMNAS[f"gas_exp_{_p}_usd"] = Columna("", f"Exportaciones de gas natural por gasoducto a {_n}, valor FOB")
    COLUMNAS[f"gas_exp_{_p}_t"] = Columna("", f"Exportaciones de gas natural por gasoducto a {_n}, peso neto",
                                          unidad="Toneladas")


def _csv(z: zipfile.ZipFile, flujo: str) -> str:
    """Nombre del CSV de operaciones de un zip (no los de totales)."""
    nombres = [n for n in z.namelist() if n.lower().endswith(".csv")]
    if flujo == "exports":
        cand = [n for n in nombres if re.match(r"expon?m\d\d\.csv$", Path(n).name.lower())]
        cand.sort(key=lambda n: "expon" not in Path(n).name.lower())  # primero el que prioriza la NCM
    else:
        cand = [n for n in nombres if re.match(r"impom\d\d\.csv$", Path(n).name.lower())]
    if not cand:
        raise ValueError(f"No encontré el CSV de {flujo} en el zip: {nombres}")
    return cand[0]


def _filtrar(contenido: bytes, flujo: str) -> tuple[list[str], str]:
    """Filas de gas (NCM 2711.11 y 2711.21) en formato común, y el último mes con datos del archivo."""
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        texto = z.read(_csv(z, flujo)).decode("latin1")
    lineas = texto.splitlines()
    enc = [c.strip() for c in lineas[0].split(";")]
    bajo = [c.lower() for c in enc]
    i_ncm, i_pais = 2, 3
    i_kg = next(i for i, c in enumerate(bajo) if c.startswith("pnet"))
    clave = "fob" if flujo == "exports" else "cif"
    i_val = next(i for i, c in enumerate(bajo) if c.startswith(clave))
    if not (bajo[0].startswith("a") and bajo[1] == "mes" and bajo[2] == "ncm"):
        raise ValueError(f"Encabezado inesperado en {flujo}: {enc}")
    filas, ultimo = [], ""
    for linea in lineas[1:]:
        c = linea.split(";")
        if len(c) <= i_val:
            continue
        mes = f"{c[0].strip()}-{int(c[1]):02d}"
        ultimo = max(ultimo, mes)
        ncm = c[i_ncm].strip()
        if ncm in (GNL, GAS):
            filas.append(";".join([flujo[:3], mes, ncm, c[i_pais].strip(), c[i_kg].strip(), c[i_val].strip()]))
    if not ultimo:
        raise ValueError(f"El archivo de {flujo} no trae operaciones.")
    return filas, ultimo


def bajar(descargar, hoy: date) -> tuple[str, bytes]:
    desde = hoy.year - 1 if HISTORIA.exists() else int(PRIMER_PERIODO[:4])
    urls, salida = [], ["flujo;mes;ncm;pais;kg;usd"]
    for anio in range(desde, hoy.year + 1):
        for flujo in ("exports", "imports"):
            url = BASE.format(flujo=flujo, anio=anio)
            try:
                contenido = descargar(url)
            except Exception as e:  # noqa: BLE001  DescargaError vive en pipeline.actualizar (importarlo sería circular)
                # En los primeros meses del año el zip del año en curso todavía no existe.
                if anio == hoy.year and hoy.month <= 4 and "404" in str(e):
                    print(f"  aviso: todavía no está {url}")
                    continue
                raise
            filas, ultimo = _filtrar(contenido, flujo)
            salida += filas
            salida.append(f"#ultimo;{flujo[:3]};{anio};{ultimo}")
            urls.append(url)
    return " ".join(urls), ("\n".join(salida) + "\n").encode()


def _numero(x: str) -> float:
    x = x.strip().replace(".", "").replace(",", ".")
    if x.lower().startswith("s"):
        return float("nan")  # secreto estadístico
    return float(x)


def leer(contenido: bytes, columnas=COLUMNAS) -> pd.DataFrame:
    filas, ultimos = [], {"exp": {}, "imp": {}}
    for linea in contenido.decode().splitlines()[1:]:
        c = linea.split(";")
        if c[0] == "#ultimo":
            ultimos[c[1]][c[2]] = c[3]
            continue
        filas.append({"flujo": c[0], "mes": c[1], "ncm": c[2], "pais": c[3], "kg": c[4], "usd": c[5]})
    if not ultimos["exp"] or not ultimos["imp"]:
        raise ValueError("Faltan los archivos de exportaciones o de importaciones.")
    anios = sorted(set(ultimos["exp"]) & set(ultimos["imp"]))
    fin = min(max(ultimos["exp"].values()), max(ultimos["imp"].values()))
    meses = pd.period_range(f"{anios[0]}-01", fin, freq="M")
    ops = pd.DataFrame(filas, columns=["flujo", "mes", "ncm", "pais", "kg", "usd"])
    secretos = []
    if len(ops):
        for k in ("kg", "usd"):
            ops[k] = ops[k].map(_numero)
        secretos = sorted(set(ops.loc[ops[["kg", "usd"]].isna().any(axis=1), "mes"]))
    df = pd.DataFrame({"fecha": meses.to_timestamp()})
    for cid, (flujo, ncm, pais, medida) in SERIES.items():
        sel = ops[(ops["flujo"] == flujo) & (ops["ncm"] == ncm)]
        if pais:
            sel = sel[sel["pais"] == pais]
        col = "usd" if medida == "usd" else "kg"
        # Un mes con algún valor secreto queda vacío; un mes sin operaciones vale cero.
        suma = sel.groupby("mes")[col].apply(lambda s: s.sum() if s.notna().all() else float("nan"))
        serie = pd.Series(0.0, index=meses.strftime("%Y-%m"))
        serie.update(suma.dropna())
        serie[[m for m in suma.index if pd.isna(suma[m]) and m in serie.index]] = float("nan")
        df[cid] = serie.to_numpy() / (1e6 if medida == "usd" else 1000)
    df = df[["fecha", *columnas]]
    df.attrs["meses_con_secreto"] = secretos
    df.attrs["confidenciales"] = sorted(set(ops.loc[(ops["pais"] == "999") & (ops["flujo"] == "exp"), "mes"]))
    return df


def meta_extra(nuevo: pd.DataFrame) -> dict:
    return {"meses_con_valores_secretos_en_lo_bajado": nuevo.attrs.get("meses_con_secreto", []),
            "meses_con_paises_confidenciales_en_lo_bajado": nuevo.attrs.get("confidenciales", [])}


def combinar(nuevo: pd.DataFrame, anterior: pd.DataFrame | None) -> pd.DataFrame:
    if anterior is None:
        return nuevo
    viejo = anterior[anterior["fecha"] < nuevo["fecha"].min()]
    return pd.concat([viejo, nuevo]).sort_values("fecha").reset_index(drop=True)[list(nuevo.columns)]


def validar(nuevo: pd.DataFrame, anterior: pd.DataFrame | None, columnas=COLUMNAS) -> list[str]:
    errores = []
    if list(nuevo.columns) != ["fecha", *columnas]:
        return [f"Columnas inesperadas: {list(nuevo.columns)}"]
    if nuevo["fecha"].min() != pd.Timestamp(PRIMER_PERIODO):
        errores.append(f"La serie no empieza en {PRIMER_PERIODO[:7]}.")
    esperado = pd.date_range(nuevo["fecha"].min(), nuevo["fecha"].max(), freq="MS")
    if len(esperado) != len(nuevo) or (nuevo["fecha"].to_numpy() != esperado.to_numpy()).any():
        errores.append("Los meses no son consecutivos o están repetidos.")
    if (nuevo[list(columnas)] < 0).any().any():
        errores.append("Hay valores negativos.")
    # El total exportado incluye a los tres países.
    for m in ("usd", "t"):
        partes = nuevo[[f"gas_exp_{p}_{m}" for p in PAISES]].sum(axis=1)
        if (partes > nuevo[f"gas_exp_{m}"] * 1.0001 + 1e-6).any():
            errores.append(f"Las exportaciones por país superan al total ({m}).")
    # Precio implícito: entre 20 y 3000 dólares la tonelada (GNL ~ 300-1000; gas por ducto ~ 100-400).
    for usd, t in (("gnl_imp_usd", "gnl_imp_t"), ("gas_exp_usd", "gas_exp_t")):
        grandes = nuevo[t] > 10_000
        precio = nuevo.loc[grandes, usd] * 1e6 / nuevo.loc[grandes, t]
        if ((precio < 20) | (precio > 3000)).any():
            errores.append(f"Precio implícito fuera de rango en {usd}: {precio[(precio < 20) | (precio > 3000)].round(0).to_dict()}")
    if nuevo["gas_exp_t"].sum() <= 0 or nuevo["gnl_imp_t"].sum() <= 0:
        errores.append("Las series vinieron en cero (¿cambió el formato?).")
    ultimo = nuevo["fecha"].max()
    if ultimo < pd.Timestamp.today().normalize() - pd.DateOffset(months=5):
        errores.append(f"El último mes ({ultimo:%Y-%m}) tiene más de cinco meses.")
    if anterior is not None and len(anterior) and ultimo < anterior["fecha"].max():
        errores.append("El último mes es anterior al de la versión guardada.")
    return errores
