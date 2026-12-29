"""Actualiza las series: baja cada archivo de origen, lo procesa solo si cambió,
valida y guarda los resultados en data/.

Uso (desde la raíz del repositorio):
    python -m pipeline.actualizar                    # control completo: calendario y todas las fuentes
    python -m pipeline.actualizar --modo calendario  # solo las fuentes que INDEC publica hoy
    python -m pipeline.actualizar emae_letras        # una sola fuente
    python -m pipeline.actualizar --forzar           # procesa aunque el archivo no haya cambiado

Modo completo: sale con código 1 si alguna fuente falla, o si una publicación prevista
para hoy o ayer no entró. Modo calendario: los errores de descarga no cuentan como falla
(a las 16 la página de INDEC suele saturarse; se reintenta en la próxima corrida).
En ningún caso se modifica una fuente que falló.
"""

import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from pipeline import calendario, monitorargy
from pipeline.fuentes import (accesos_internet, acciones_energia, acciones_energia_mensual, acero, adefa, adimra,
    balance_cambiario, balanza_pagos, bcra,
    bcra_mensual, bcra_real, biocombustibles, came, camiones_puertos, camiones_puertos_mensual, cammesa_balance,
    cammesa_diaria,
    cammesa_gu_actividad, cammesa_gu_actividad_mensual, canasta_crianza, canastas, capacidad_instalada, cemento,
    clima_amba, clima_amba_mensual, clima_amba_pronostico, comercio_exterior, comex_gas, comex_indices, construya,
    cuentas_nacionales, deuda, electrodomesticos, emae, emae_letras, emae_letras_desest, empleo_ramas, empleo_sipa,
    estimaciones_agricolas, estimaciones_provinciales, etn, faena, gas_entregado, gas_internacional, gini, henry_hub, icc, imig, ipc, ipc_aperturas, ipi, ipi_minero,
    ipi_minero_desest, ipi_pesquero, isac, ise, issp,
    itcrm, itcrm_mensual, leche, mayoristas, mercado_trabajo, patentamientos, patentamientos_desest, petroleo,
    petroleo_mensual, pobreza, precios_mayoristas, produccion_gas, provincias, recaudacion, recaudacion_real, refinados,
    refinados_mensual, rem, remuneraciones_provincias, remuneraciones_provincias_desest,
    remuneraciones_provincias_real, remuneraciones_provincias_real_desest, ripte, ripte_real, salarios,
    salarios_ramas, salarios_ramas_real, salarios_real, shoppings, sube, sube_desest, sube_mensual, supermercados,
    turismo, utdt, ventas_combustibles, ventas_combustibles_desest)
from pipeline.fuentes._api_indec import ApiNoDisponible
from pipeline.fuentes._indec import iguales

# Catálogo: fuentes por tema, en el orden en que se muestran (dentro de cada tema, de lo general a lo particular, y
# cada serie calculada después de su base). Este es el único lugar donde se registra una fuente y su categoría.
REGISTRO = [
    ("Actividad económica", [emae, emae_letras, emae_letras_desest, cuentas_nacionales, ipi, capacidad_instalada,
        ipi_minero, ipi_minero_desest, ipi_pesquero, isac, ise, issp, adimra, adefa, acero, cemento,
        construya]),
    ("Consumo y comercio", [supermercados, mayoristas, shoppings, electrodomesticos, came, patentamientos,
        patentamientos_desest]),
    ("Precios", [ipc, ipc_aperturas, precios_mayoristas, icc, canastas, canasta_crianza]),
    ("Salarios", [salarios, salarios_real, ripte, ripte_real, salarios_ramas, salarios_ramas_real,
        remuneraciones_provincias, remuneraciones_provincias_real, remuneraciones_provincias_desest,
        remuneraciones_provincias_real_desest]),
    ("Empleo y pobreza", [empleo_sipa, empleo_ramas, mercado_trabajo, pobreza, gini]),
    ("Comercio exterior", [comercio_exterior, comex_indices, comex_gas, balanza_pagos, balance_cambiario]),
    ("Tipo de cambio", [itcrm, itcrm_mensual]),
    ("Dinero, bancos y tasas", [bcra, bcra_mensual, bcra_real]),
    ("Finanzas públicas", [imig, recaudacion, recaudacion_real, deuda, provincias]),
    ("Expectativas", [rem, utdt, etn]),
    ("Combustibles", [ventas_combustibles, ventas_combustibles_desest, produccion_gas, gas_entregado, biocombustibles]),
    ("Petróleo y precios internacionales", [petroleo, petroleo_mensual, refinados, refinados_mensual,
        henry_hub, gas_internacional, acciones_energia, acciones_energia_mensual]),
    ("Electricidad", [cammesa_balance, cammesa_diaria, cammesa_gu_actividad, cammesa_gu_actividad_mensual]),
    ("Transporte y turismo", [sube, sube_mensual, sube_desest, turismo, accesos_internet]),
    ("Agro y puertos", [estimaciones_agricolas, estimaciones_provinciales, camiones_puertos,
        camiones_puertos_mensual, leche, faena]),
    ("Clima", [clima_amba, clima_amba_mensual, clima_amba_pronostico]),
]
FUENTES = {f.ID: f for _, fuentes in REGISTRO for f in fuentes}
CATEGORIAS = {f.ID: categoria for categoria, fuentes in REGISTRO for f in fuentes}
# Series calculadas a partir de otra (DERIVADA_DE): no se bajan, se recalculan cuando cambia su base.
DERIVADAS = {fid: f for fid, f in FUENTES.items() if hasattr(f, "DERIVADA_DE")}
for _i, (_fid, _f) in enumerate(DERIVADAS.items()):
    _bases = (_f.DERIVADA_DE,) if isinstance(_f.DERIVADA_DE, str) else _f.DERIVADA_DE
    _despues = [b for b in _bases if b in DERIVADAS and list(DERIVADAS).index(b) > _i]
    assert all(b in FUENTES for b in _bases) and not _despues, f"{_fid}: su base {_despues or _bases} tiene que ir antes"

RAIZ = Path(__file__).resolve().parent.parent
DATA = RAIZ / "data"
TZ = ZoneInfo("America/Argentina/Buenos_Aires")
RAW = "https://raw.githubusercontent.com/rodrigotperelsztein-source/monitor-series/main"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"
# Un navegador manda bastante más que el User-Agent, y hay protecciones que rechazan con 403 al pedido que
# sólo manda ése. Pasó en diciembre de 2026 con utdt.edu, que venía funcionando. Son los encabezados que
# acompañan a cualquier navegación normal: no identifican nada ni cambian lo que el servidor devuelve.
ENCABEZADOS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-AR,es;q=0.9,en;q=0.8",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


class DescargaError(RuntimeError):
    pass


_CADENAS: dict[str, str] = {}  # servidor -> archivo de certificados con su intermedio


def _cadena_completa(url: str) -> str:
    """Para servidores que no envían su certificado intermedio (p. ej. energia.gob.ar).

    Hace lo mismo que un navegador: lee en el certificado del servidor la dirección de su emisor
    (campo "CA Issuers"), baja ese certificado intermedio y lo suma a las autoridades confiables
    de siempre (certifi). La verificación sigue completa: la cadena tiene que terminar en una
    autoridad raíz reconocida y el nombre del servidor tiene que coincidir. Un intermedio falso
    no pasa, porque no está firmado por una raíz confiable.
    """
    import ssl
    import tempfile
    from urllib.parse import urlparse

    import certifi

    host = urlparse(url).hostname
    if host in _CADENAS:
        return _CADENAS[host]
    hoja = ssl.get_server_certificate((host, 443), timeout=30)
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as f:
        f.write(hoja)
    datos = ssl._ssl._test_decode_cert(f.name)  # noqa: SLF001 — lector de certificados de la biblioteca estándar
    emisores = [u for u in datos.get("caIssuers", ()) if u.startswith(("http://", "https://"))]
    if not emisores:
        raise ValueError(f"{host}: el certificado no dice dónde está su emisor")
    r = requests.get(emisores[0], headers=ENCABEZADOS, timeout=30)
    r.raise_for_status()
    intermedio = r.content if r.content.startswith(b"-----BEGIN") else ssl.DER_cert_to_PEM_cert(r.content).encode()
    with tempfile.NamedTemporaryFile("wb", suffix=".pem", delete=False) as f:
        f.write(Path(certifi.where()).read_bytes() + b"\n" + intermedio)
    _CADENAS[host] = f.name
    print(f"  {host} no envía su certificado intermedio; se tomó de {emisores[0]}")
    return f.name


def descargar(url: str, intentos: int = 3, minimo: int = 1000) -> bytes:
    ultimo = None
    for i in range(intentos):
        try:
            try:
                r = requests.get(url, headers=ENCABEZADOS, timeout=60)
            except requests.exceptions.SSLError as e:
                if "unable to get local issuer certificate" not in str(e):
                    raise
                r = requests.get(url, headers=ENCABEZADOS, timeout=60, verify=_cadena_completa(url))
            if r.status_code == 404:
                raise DescargaError(f"{url}: no existe (404)")
            r.raise_for_status()
            if len(r.content) < minimo:
                raise ValueError(f"Respuesta demasiado chica ({len(r.content)} bytes)")
            return r.content
        except DescargaError:
            raise
        except Exception as e:  # noqa: BLE001
            ultimo = e
            print(f"  intento {i + 1} falló: {e}")
            if i < intentos - 1:
                time.sleep(15 * (i + 1))
    error = DescargaError(f"No pude descargar {url}: {ultimo}")
    # La respuesta del último intento viaja con el error: su cuerpo es lo que permite distinguir un
    # bloqueo de WAF de una API que pide una clave (pipeline/inspeccionar.py lo guarda).
    error.respuesta = getattr(ultimo, "response", None)
    raise error


def leer_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def leer_csv(p: Path) -> pd.DataFrame | None:
    return pd.read_csv(p, parse_dates=["fecha"]) if p.exists() else None


def registrar_revisiones(fid: str, nuevo: pd.DataFrame, anterior: pd.DataFrame | None, ahora: str,
                         tol: float = 1e-6) -> int:
    if anterior is None:
        return 0
    cols = [c for c in nuevo.columns if c != "fecha"]
    comunes = nuevo.merge(anterior, on="fecha", suffixes=("", "_ant"))
    filas = []
    for c in cols:
        if f"{c}_ant" not in comunes:
            continue
        cambio = ~iguales(comunes[c], comunes[f"{c}_ant"], tol)
        for _, r in comunes[cambio].iterrows():
            filas.append({"detectado": ahora, "periodo": f"{r['fecha']:%Y-%m}", "serie": c,
                          "valor_anterior": r[f"{c}_ant"], "valor_nuevo": r[c]})
    if filas:
        p = DATA / "revisiones" / f"{fid}.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(filas).to_csv(p, mode="a", header=not p.exists(), index=False)
    return len(filas)


def escribir_excel(fuente, df: pd.DataFrame, meta: dict, columnas: dict) -> None:
    p = DATA / "excel" / f"{fuente.ID}.xlsx"
    p.parent.mkdir(parents=True, exist_ok=True)
    nombres = {cid: col.nombre for cid, col in columnas.items()}
    with pd.ExcelWriter(p, engine="openpyxl") as xw:
        df.rename(columns=nombres).to_excel(xw, sheet_name="Niveles", index=False)
        pd.DataFrame([
            ["Serie", fuente.NOMBRE], ["Unidad", fuente.UNIDAD], ["Fuente", fuente.PAGINA],
            ["Archivo de origen", meta["url"]], ["Descargado (UTC)", meta["descargado"]],
            ["Último período", meta["ultimo_periodo"]],
        ]).to_excel(xw, sheet_name="Datos de la serie", index=False, header=False)
        hoja = xw.sheets["Niveles"]
        hoja.column_dimensions["A"].width = 12
        for fila in hoja.iter_rows(min_row=2, max_col=1):
            fila[0].number_format = "dd/mm/yyyy" if fuente.FRECUENCIA == "D" else "mmm-yyyy"


def bajar_fuente(fuente, hoy: date) -> tuple[str, bytes]:
    """URL y contenido del archivo de la fuente.

    Si el nombre del archivo lleva el año (fuente.urls), se prueba cada candidato en orden
    (año actual, después el anterior) y se usa el primero que exista.
    """
    if hasattr(fuente, "bajar"):
        # La fuente busca su archivo (p. ej., un PDF cuyo nombre cambia, enlazado desde una página).
        return fuente.bajar(descargar, hoy)
    candidatos = fuente.urls(hoy) if hasattr(fuente, "urls") else [fuente.URL]
    no_existen = []
    for url in candidatos:
        try:
            contenido = descargar(url)
            # Algunos sitios (el INDEC) responden un archivo que no existe con una página HTML y código 200.
            if len(candidatos) > 1 and contenido.lstrip()[:1] == b"<" and getattr(fuente, "EXTENSION", "") in ("xls", "xlsx"):
                no_existen.append(url)
                continue
            return url, contenido
        except DescargaError as e:
            if "(404)" not in str(e):
                raise
            no_existen.append(url)
    raise DescargaError(f"Ninguno de los archivos existe: {no_existen}")


def procesar(fuente, forzar: bool, ahora: str, hoy: date) -> str:
    fid = fuente.ID
    p_meta = DATA / "meta" / f"{fid}.json"
    p_csv = DATA / f"{fid}.csv"
    meta = leer_json(p_meta)

    url, contenido = bajar_fuente(fuente, hoy)
    huella = hashlib.sha256(contenido).hexdigest()
    if huella == meta.get("sha256") and not forzar:
        # No se escribe nada: así el repositorio solo registra cambios reales.
        return "sin cambios en el archivo"

    columnas = fuente.columnas(contenido) if hasattr(fuente, "columnas") else fuente.COLUMNAS
    nuevo = fuente.leer(contenido, columnas)
    extra = fuente.meta_extra(nuevo) if hasattr(fuente, "meta_extra") else {}
    anterior = leer_csv(p_csv)
    if hasattr(fuente, "combinar"):
        # Fuentes que bajan solo una parte (p. ej. el año en curso) y la suman a la historia guardada.
        nuevo = fuente.combinar(nuevo, anterior)
    errores = fuente.validar(nuevo, anterior, columnas)
    if errores:
        raise ValueError("Validación fallida:\n  - " + "\n  - ".join(errores))

    meta.update({
        "id": fid, "nombre": fuente.NOMBRE, "url": url, "pagina": fuente.PAGINA,
        "frecuencia": fuente.FRECUENCIA, "unidad": fuente.UNIDAD, "sha256": huella,
        "columnas": {cid: {"nombre": c.nombre, "tipo": c.tipo,
                           "unidad": c.unidad or ("%" if c.tipo == "variacion" else fuente.UNIDAD)}
                     for cid, c in columnas.items()},
        **extra,
    })

    # Tolerancia para considerar iguales dos valores (por defecto, exactos; algunas fuentes la amplían por redondeo).
    tol = getattr(fuente, "TOL_REVISION", 1e-6)
    datos_iguales = anterior is not None and list(nuevo.columns) == list(anterior.columns) and \
        nuevo.shape == anterior.shape and nuevo["fecha"].equals(anterior["fecha"]) and \
        all(iguales(nuevo[c], anterior[c], tol).all() for c in nuevo.columns if c != "fecha")
    if datos_iguales:
        p_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return "archivo distinto pero mismos datos"

    revisados = registrar_revisiones(fid, nuevo, anterior, ahora, tol) if getattr(fuente, "REGISTRAR_REVISIONES", True) else 0
    raw = None
    if getattr(fuente, "GUARDAR_ORIGINAL", True):
        raw = DATA / "raw" / fid / f"{ahora[:10]}_{huella[:8]}.{fuente.EXTENSION}"
        raw.parent.mkdir(parents=True, exist_ok=True)
        # GitHub rechaza cualquier archivo de más de 100 MB y el rechazo voltea el commit entero, así que
        # una corrida pierde todas las fuentes por culpa de una. Pasó el 15 de diciembre de 2026: el
        # original del IPC, que cuando viene de la API del INDEC es un JSON de todas las regiones desde
        # 2016 en una sola línea, llegó a 106 MB. Comprimido ese mismo archivo baja a unos pocos MB.
        if len(contenido) > LIMITE_RAW:
            raw = raw.with_name(raw.name + ".gz")
            raw.write_bytes(gzip.compress(contenido, 6))
        else:
            raw.write_bytes(contenido)

    nuevo.to_csv(p_csv, index=False, date_format="%Y-%m-%d", float_format="%.6f")
    formato = "%Y-%m-%d" if fuente.FRECUENCIA == "D" else "%Y-%m"
    meta.update({"descargado": ahora, "ultimo_periodo": nuevo["fecha"].max().strftime(formato),
                 "observaciones": len(nuevo), "original_guardado": str(raw.relative_to(RAIZ)) if raw else None})
    p_meta.parent.mkdir(parents=True, exist_ok=True)
    p_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    escribir_excel(fuente, nuevo, meta, columnas)

    ant = f"{anterior['fecha'].max():%Y-%m}" if anterior is not None else "—"
    return f"actualizada: último período {ant} → {meta['ultimo_periodo']}; valores revisados: {revisados}"


def bases(fuente) -> tuple[str, ...]:
    d = fuente.DERIVADA_DE
    return (d,) if isinstance(d, str) else tuple(d)


def procesar_derivada(fuente, forzar: bool, ahora: str) -> str:
    """Recalcula una serie derivada si cambió alguna de sus series de base o la versión del cálculo."""
    fid = fuente.ID
    p_meta = DATA / "meta" / f"{fid}.json"
    p_csv = DATA / f"{fid}.csv"
    meta = leer_json(p_meta)
    rutas = [DATA / f"{b}.csv" for b in bases(fuente)]
    faltan = [r.name for r in rutas if not r.exists()]
    if faltan:
        raise ValueError(f"faltan las series de base {faltan}")
    huella = hashlib.sha256(b"".join(r.read_bytes() for r in rutas) + fuente.VERSION.encode()).hexdigest()
    if huella == meta.get("sha256") and not forzar:
        return "sin cambios en las series de base"

    originales = [leer_csv(r) for r in rutas]
    nuevo, detalle = fuente.calcular(*originales)
    errores = fuente.validar(nuevo, *originales)
    if errores:
        raise ValueError("Validación fallida:\n  - " + "\n  - ".join(errores))
    anterior = leer_csv(p_csv)

    nuevo.to_csv(p_csv, index=False, date_format="%Y-%m-%d", float_format="%.6f")
    metas = [leer_json(DATA / "meta" / f"{b}.json") for b in bases(fuente)]
    meta = {
        "id": fid, "nombre": fuente.NOMBRE, "url": fuente.URL, "pagina": fuente.PAGINA,
        "frecuencia": fuente.FRECUENCIA, "unidad": fuente.UNIDAD, "sha256": huella,
        "derivada_de": list(bases(fuente)), "archivos_de_origen": [m.get("url", "") for m in metas],
        "columnas": {cid: {"nombre": c.nombre, "tipo": c.tipo,
                           "unidad": c.unidad or ("%" if c.tipo == "variacion" else fuente.UNIDAD)}
                     for cid, c in fuente.COLUMNAS.items()},
        # Se toma la descarga más reciente de las bases: el estado respecto del calendario es el mismo.
        "descargado": max((m.get("descargado", "") for m in metas), default="") or ahora, "calculado": ahora,
        "ultimo_periodo": f"{nuevo['fecha'].max():%Y-%m}", "observaciones": len(nuevo),
    }
    if detalle:
        meta.update(detalle)
    p_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    escribir_excel(fuente, nuevo, meta, fuente.COLUMNAS)
    ant = f"{anterior['fecha'].max():%Y-%m}" if anterior is not None else "—"
    return f"recalculada: último período {ant} → {meta['ultimo_periodo']}"


def fecha_cambio(fid: str) -> date | None:
    """Día (hora de Buenos Aires) en que cambiaron los datos de la fuente por última vez."""
    d = leer_json(DATA / "meta" / f"{fid}.json").get("descargado")
    return datetime.fromisoformat(d.replace("Z", "+00:00")).astimezone(TZ).date() if d else None


# Días que puede pasar una fuente sin datos nuevos, según su frecuencia, antes de avisar. Cubre lo que el calendario
# del INDEC no ve: una cámara que cambia el archivo de lugar o un organismo que deja de actualizar una planilla (la
# descarga sigue andando, pero trae siempre lo mismo). Una fuente puede fijar el suyo con MAX_DIAS_SIN_NOVEDAD.
TOLERANCIA_DIAS = {"D": 10, "M": 50, "Q": 130, "S": 220, "A": 420}

# Días sin datos nuevos tras los cuales una fuente con ventana (DIAS_DEL_MES) se revisa todos los días, no solo
# dentro de su ventana. La ventana ahorra descargas en los meses normales, pero si el organismo se atrasa (o su
# sitio estuvo caído justo esos días) el dato puede aparecer fuera de ella y quedarse sin bajar hasta el mes
# siguiente. Treinta y cinco días son más de un período mensual: en un mes normal nunca se llega. Una fuente
# puede fijar el suyo con DIAS_PARA_INSISTIR.
DIAS_PARA_INSISTIR = 35

# A partir de este tamaño el original se guarda comprimido, para no chocar con el límite de 100 MB por
# archivo de GitHub. Quedan 50 MB de margen porque la huella se calcula sobre el contenido sin comprimir.
LIMITE_RAW = 50_000_000


def atrasos(hoy: date) -> list[tuple[str, int, int]]:
    """(fuente, días sin novedades, días tolerados) de las fuentes que pasaron su tolerancia."""
    out = []
    for fid, fuente in FUENTES.items():
        cambio = fecha_cambio(fid)
        if fid in DERIVADAS or cambio is None:
            continue
        tolerados = getattr(fuente, "MAX_DIAS_SIN_NOVEDAD", TOLERANCIA_DIAS.get(fuente.FRECUENCIA, 50))
        if (hoy - cambio).days > tolerados:
            out.append((fid, (hoy - cambio).days, tolerados))
    return out


def estado(fuente, cal, hoy: date) -> dict:
    """Estado de una fuente respecto del calendario de difusión."""
    fechas = calendario.fechas(getattr(fuente, "CALENDARIO", ""), cal)
    if not fechas:
        return {"estado": "sin calendario", "ultima_publicacion_prevista": "", "proxima_publicacion": ""}
    pasadas = [f for f in fechas if f <= hoy]
    futuras = [f for f in fechas if f > hoy]
    ultima = pasadas[-1] if pasadas else None
    cambio = fecha_cambio(fuente.ID)
    if ultima is None or (cambio and cambio >= ultima):
        est = "al día"
    elif ultima == hoy:
        est = "se publica hoy"
    else:
        est = "demorado"
    proxima = hoy if est == "se publica hoy" else (futuras[0] if futuras else None)
    return {"estado": est,
            "ultima_publicacion_prevista": ultima.isoformat() if ultima else "",
            "proxima_publicacion": f"{proxima.isoformat()} {calendario.HORA}" if proxima else ""}


def catalogo(cal, hoy: date) -> None:
    filas = []
    for fid, fuente in FUENTES.items():
        meta = leer_json(DATA / "meta" / f"{fid}.json")
        if meta:
            filas.append({**meta, **estado(fuente, cal, hoy)})
    if filas:
        cols = ["id", "nombre", "frecuencia", "unidad", "ultimo_periodo", "observaciones", "estado",
                "ultima_publicacion_prevista", "proxima_publicacion", "descargado", "pagina", "url"]
        pd.DataFrame(filas).reindex(columns=cols).to_csv(DATA / "catalogo.csv", index=False)


def clasificar(fid: str, cid: str, tipo: str) -> tuple[str, str]:
    """(dato, ajuste) de una serie, para los filtros de las páginas.

    dato: Nivel, Variación mensual, Variación interanual, Variación acumulada u Otra variación.
    ajuste: Desestacionalizada, Tendencia-ciclo, Real (deflactada) u Original.
    """
    if tipo == "variacion":
        dato = ("Variación mensual" if cid.endswith("_var_m") else "Variación interanual" if cid.endswith("_var_ia")
                else "Variación acumulada" if cid.endswith("_var_acum") else "Otra variación")
    else:
        dato = "Nivel"
    base = cid.rsplit("_var_", 1)[0]
    if fid.endswith("_desest") or "desest" in base:
        ajuste = "Desestacionalizada"
    elif "tendencia" in base:
        ajuste = "Tendencia-ciclo"
    elif fid.endswith("_real") or base.endswith("_real") or "_real_" in base:
        ajuste = "Real (deflactada)"
    else:
        ajuste = "Original"
    return dato, ajuste


# Partes del nombre de una serie que describen la medida o el ajuste, no el dato: se sacan para quedarse con el
# concepto, que es lo que se elige en los selectores de las páginas ("IPC Nacional - Educación", "IVA bruto").
_PARENTESIS = re.compile(
    r"(?i)\s*\((?:serie\s+)?(?:original|desestacionalizad[oa]|tendencia-?\s?ciclo|\d{4}\s*=\s*100)\)")
_MEDIDA = re.compile(
    r"(?i)^\(?\s*(?:"
    r"(?:[ií]ndice|n[uú]meros? [ií]ndice)(?:\s+serie)?(?:\s+(?:original|desestacionalizad[oa]|tendencia-?\s?ciclo))?|"
    r"nivel general|"
    r"var\.?\s*%?\s*(?:mensual|interanual|acumulada(?:\s+del\s+a[ñn]o)?|anual|del mes|respecto.*)?|"
    r"variaci[oó]n\s*%?\s*(?:mensual|interanual|acumulada|anual)?|"
    r"(?:serie\s+)?(?:original|desestacionalizad[oa]|tendencia-?\s?ciclo)|"
    r"en t[eé]rminos reales|a precios constantes|deflactad[oa]|reales?|"
    r"promedio (?:mensual|diario|del mes)|total del mes"
    r")\s*(?:\([^)]*\))?\s*\)?$")


def concepto(nombre: str, fuente) -> str:
    """El dato que mide la serie, sin la medida ni el ajuste. Si el nombre solo describe la medida (el EMAE, por
    ejemplo, llama a sus columnas "Índice serie original"), se usa el nombre corto de la fuente."""
    quedan = []
    for parte in re.split(r"\s+[-–]\s+", _PARENTESIS.sub("", str(nombre))):
        parte = parte.strip()
        if not parte or _MEDIDA.match(parte):
            continue
        # La medida también puede venir después de una coma ("Nivel general, variación mensual"). Se cortan solo
        # las del final: las comas de una enumeración ("Leche, productos lácteos y huevos") son parte del nombre.
        trozos = re.split(r",\s+", parte)
        while len(trozos) > 1 and _MEDIDA.match(trozos[-1]):
            trozos.pop()
        resto = ", ".join(trozos)
        if not _MEDIDA.match(resto):
            quedan.append(resto)
    return " - ".join(quedan) or re.split(r"\s*[:(]", getattr(fuente, "NOMBRE", ""))[0].strip() or fuente.ID


def organismo_corto(texto: str) -> str:
    """'INDEC (serie original); desestacionalización propia' -> 'INDEC'."""
    for sep in (" (", ";"):
        texto = texto.split(sep)[0]
    return texto.strip()


def todas() -> None:
    """Todas las series juntas en formato largo, pensado para Power BI y similares.

    data/todas/series.csv: una fila por serie (id_serie, nombre, unidad, frecuencia, fuente...).
    data/todas/valores.csv: fecha, id_serie, valor.
    data/series/<id_serie>.csv: una serie sola (fecha, valor), para traer solo las elegidas.
    """
    series, valores = [], []
    for fid, fuente in FUENTES.items():
        p = DATA / f"{fid}.csv"
        if not p.exists():
            continue
        df = pd.read_csv(p, parse_dates=["fecha"])
        meta = leer_json(DATA / "meta" / f"{fid}.json")
        columnas = meta.get("columnas") or {
            cid: {"nombre": c.nombre, "tipo": c.tipo, "unidad": c.unidad} for cid, c in getattr(fuente, "COLUMNAS", {}).items()}
        for cid, col in columnas.items():
            if cid not in df:
                continue
            id_serie = f"{fid}.{cid}"
            puntos = df[["fecha", cid]].dropna().rename(columns={cid: "valor"})
            if puntos.empty:  # p. ej. una estimación que la fuente todavía no publicó
                continue
            puntos.insert(1, "id_serie", id_serie)
            valores.append(puntos)
            dato, ajuste = clasificar(fid, cid, col["tipo"])
            # Serie original: el dato tal como lo publica el organismo. No lo son las variaciones, las
            # desestacionalizadas, las deflactadas, los promedios o sumas de otra serie (fuentes derivadas)
            # ni las participaciones y promedios diarios calculados acá.
            original = (dato == "Nivel" and ajuste == "Original" and fid not in DERIVADAS
                        and not re.search(r"(_part|_por_dia)$", cid))
            series.append({
                "id_serie": id_serie,
                "serie": col["nombre"],
                "tipo": col["tipo"],
                "categoria": CATEGORIAS.get(fid, "Otras"),
                "concepto": concepto(col["nombre"], fuente),
                "dato": dato,
                "ajuste": ajuste,
                "original": "sí" if original else "no",
                "organismo_corto": organismo_corto(getattr(fuente, "ORGANISMO", "")),
                "unidad": col["unidad"] or ("%" if col["tipo"] == "variacion" else fuente.UNIDAD),
                "frecuencia": fuente.FRECUENCIA,
                "fuente": fid,
                "fuente_nombre": fuente.NOMBRE,
                "organismo": getattr(fuente, "ORGANISMO", ""),
                "primer_periodo": f"{puntos['fecha'].min():%Y-%m-%d}",
                "ultimo_periodo": f"{puntos['fecha'].max():%Y-%m-%d}",
                "descargado": meta.get("descargado", ""),
                "pagina": fuente.PAGINA,
                "url_archivo": meta.get("url", ""),
                "url_csv": f"{RAW}/data/series/{id_serie}.csv",
            })
    series += espejo_ma(valores)
    if not series:
        return
    destino = DATA / "todas"
    destino.mkdir(exist_ok=True)
    # Textos que empiezan con =, +, - o @ se escapan: así una planilla que abra el CSV no los toma
    # como fórmulas (inyección de fórmulas en CSV).
    def seguro(v):
        return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v
    pd.DataFrame(series).map(seguro).to_csv(destino / "series.csv", index=False)
    pd.concat(valores).sort_values(["id_serie", "fecha"]).to_csv(
        destino / "valores.csv", index=False, date_format="%Y-%m-%d", float_format="%.6f")

    # Un archivo por serie; se borran los de series que ya no existen.
    carpeta = DATA / "series"
    carpeta.mkdir(exist_ok=True)
    vigentes = set()
    for puntos in valores:
        id_serie = puntos["id_serie"].iloc[0]
        vigentes.add(f"{id_serie}.csv")
        puntos[["fecha", "valor"]].sort_values("fecha").to_csv(
            carpeta / f"{id_serie}.csv", index=False, date_format="%Y-%m-%d", float_format="%.6f")
    for viejo in carpeta.glob("*.csv"):
        if viejo.name not in vigentes:
            viejo.unlink()


# Panel de Monitor Argy -> categoría de acá, para que las series copiadas aparezcan junto a las propias.
_CAT_MA = {"Cambiario y reservas": "Tipo de cambio", "Tasas y riesgo país": "Dinero, bancos y tasas",
           "Comercio exterior": "Comercio exterior"}


def espejo_ma(valores: list) -> list[dict]:
    """Las series copiadas de Monitor Argy, en el mismo catálogo que las propias.

    Van con el prefijo "monitorargy." y se tratan como cualquier otra serie (se guardan en valores.csv y en
    data/series/), así que las páginas y los ejemplos de Power BI no necesitan un caso aparte. Son las pocas que
    todavía no tienen fuente propia: el catálogo completo de Monitor Argy no se ofrece acá, para no duplicar.
    """
    carpeta = DATA / "monitorargy" / "series"
    meta = {s["id"]: s for s in leer_json(DATA / "monitorargy" / "catalogo.json") or []}
    filas = []
    for sid in monitorargy.SERIES:
        p = carpeta / f"{sid}.csv"
        if not p.exists():
            continue
        m = meta.get(sid, {})
        puntos = pd.read_csv(p, parse_dates=["fecha"]).dropna()
        if puntos.empty:
            continue
        id_serie = f"monitorargy.{sid}"
        puntos.insert(1, "id_serie", id_serie)
        valores.append(puntos[["fecha", "id_serie", "valor"]])
        organismo = m.get("fuente", "Monitor Argy")
        es_calculo = m.get("unidad") == "pct"  # la brecha es un cálculo de Monitor Argy; el resto, el dato publicado
        filas.append({
            "id_serie": id_serie,
            "serie": m.get("nombre", sid),
            "tipo": "variacion" if es_calculo else "nivel",
            "categoria": _CAT_MA.get(m.get("panel", ""), "Otras"),
            "concepto": m.get("nombre", sid),
            "dato": "Otra variación" if es_calculo else "Nivel",
            "ajuste": "Original",
            "original": "no" if es_calculo else "sí",
            "organismo_corto": organismo_corto(organismo),
            "unidad": {"ars": "Pesos por dólar", "pb": "Puntos básicos", "pct": "%", "musd": "Millones de USD"}
                      .get(m.get("unidad", ""), m.get("unidad", "")),
            "frecuencia": m.get("frecuencia", "D"),
            "fuente": "monitorargy",
            "fuente_nombre": "Copiadas de Monitor Argy (sin fuente propia todavía)",
            "organismo": organismo + " (vía Monitor Argy)",
            "primer_periodo": f"{puntos['fecha'].min():%Y-%m-%d}",
            "ultimo_periodo": f"{puntos['fecha'].max():%Y-%m-%d}",
            "descargado": "",
            "pagina": "https://monitorargy.com",
            "url_archivo": f"https://monitorargy.com/api/v1/series/{sid}",
            "url_csv": f"{RAW}/data/series/{id_serie}.csv",
        })
    return filas


def catalogo_monitor_argy() -> str:
    """Guarda el catálogo de Monitor Argy (data/monitorargy/catalogo.json) para la página de selección."""
    r = requests.get("https://monitorargy.com/api/v1/series", headers=ENCABEZADOS, timeout=60)
    r.raise_for_status()
    datos = r.json()
    paneles = {p["id"]: p["nombre"] for p in datos.get("paneles", [])}
    filas = [{
        "id": s["id"], "nombre": s.get("nombre", ""), "descripcion": s.get("descripcion", ""),
        "panel": paneles.get(s.get("panel"), s.get("panel", "")), "unidad": s.get("unidad", ""),
        "frecuencia": s.get("frecuencia", ""), "fuente": (s.get("fuente") or {}).get("nombre", ""),
        "ultimo_periodo": s.get("ultimaFecha", ""), "frescura": s.get("frescura", ""),
    } for s in datos["series"]]
    if len(filas) < 100:
        raise ValueError(f"El catálogo de Monitor Argy vino con solo {len(filas)} series.")
    p = DATA / "monitorargy" / "catalogo.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(sorted(filas, key=lambda f: f["id"]), ensure_ascii=False, indent=0) + "\n",
                 encoding="utf-8")
    return f"{len(filas)} series"


def elegir(args, hoy: date, cal, avisar: bool = True, hora: str = "23:59") -> list[str]:
    """Fuentes (no derivadas) que procesa esta corrida, según el modo, el calendario y el día del mes.

    `hora` es la hora de Buenos Aires ("HH:MM"): en modo calendario no se baja nada antes de la hora de publicación
    del INDEC (las corridas programadas empiezan a la mañana por la demora de GitHub; ver el workflow).
    """
    pedidas = args.fuentes or list(FUENTES)
    ids = [fid for fid in pedidas if fid not in DERIVADAS]
    if args.modo == "calendario" and hora < calendario.HORA:
        if avisar:
            print(f"Son las {hora}: INDEC publica a las {calendario.HORA}. Nada para hacer todavía.")
        return []
    if args.modo == "calendario":
        ids = [fid for fid in ids
               if hoy in calendario.fechas(getattr(FUENTES[fid], "CALENDARIO", ""), cal)
               and (fecha_cambio(fid) or date.min) < hoy]
        if avisar:
            if ids:
                print(f"Publicaciones previstas hoy y todavía no descargadas: {', '.join(ids)}")
            else:
                print(f"Hoy ({hoy:%d/%m/%Y}) no hay publicaciones pendientes de INDEC para estas series.")
    # Fuentes que solo se revisan algunos días del mes (DIAS_DEL_MES), salvo que se pidan por nombre o que ya
    # hayan pasado su ventana sin traer nada: ahí se insiste todos los días hasta que el dato entre.
    if not args.fuentes:
        fuera, insistiendo = [], []
        for fid in ids:
            if hoy.day in getattr(FUENTES[fid], "DIAS_DEL_MES", range(1, 32)):
                continue
            cambio = fecha_cambio(fid)
            limite = getattr(FUENTES[fid], "DIAS_PARA_INSISTIR", DIAS_PARA_INSISTIR)
            if cambio is None or (hoy - cambio).days > limite:
                insistiendo.append(f"{fid} ({'nunca trajo datos' if cambio is None else f'{(hoy - cambio).days} días'})")
            else:
                fuera.append(fid)
        if avisar:
            for fid in fuera:
                print(f"[{fid}]\n  no se revisa hoy (solo los días {FUENTES[fid].DIAS_DEL_MES.start} a fin de mes)")
            if insistiendo:
                print(f"Fuera de su ventana del mes pero sin datos nuevos hace tiempo, se revisan igual: "
                      f"{', '.join(insistiendo)}")
        ids = [fid for fid in ids if fid not in fuera]
    return ids


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fuentes", nargs="*", help="ids a procesar (por defecto, todas)")
    ap.add_argument("--modo", choices=["completo", "calendario"], default="completo")
    ap.add_argument("--forzar", action="store_true")
    ap.add_argument("--tablas-api", action="store_true",
                    help="solo lista las tablas de la API del INDEC que necesitan las fuentes de esta corrida")
    args = ap.parse_args()

    # MONITOR_AHORA (ISO, UTC) fija el momento actual; sirve solo para pruebas.
    momento = (datetime.fromisoformat(os.environ["MONITOR_AHORA"]).replace(tzinfo=timezone.utc)
               if os.environ.get("MONITOR_AHORA") else datetime.now(timezone.utc))
    ahora = momento.strftime("%Y-%m-%dT%H:%M:%SZ")
    hoy = momento.astimezone(TZ).date()
    hora = f"{momento.astimezone(TZ):%H:%M}"
    if args.tablas_api:
        ids = elegir(args, hoy, calendario.cargar(), avisar=False, hora=hora)
        tablas = set()
        for f in ids:
            t = getattr(FUENTES[f], "TABLA_API", None)
            tablas |= {t} if isinstance(t, str) else set(t or ())
        print(" ".join(sorted(tablas)))
        return 0
    (DATA / "meta").mkdir(parents=True, exist_ok=True)
    fallas = 0

    if args.modo == "completo" and not args.fuentes:
        print("[calendario INDEC]")
        try:
            print("  " + calendario.actualizar(descargar, hoy))
        except Exception as e:  # noqa: BLE001
            fallas += 1
            print(f"  ERROR (se conserva el calendario anterior): {e}")
    cal = calendario.cargar()

    pedidas = args.fuentes or list(FUENTES)
    ids = elegir(args, hoy, cal, hora=hora)

    for fid in ids:
        print(f"[{fid}]")
        inicio = time.monotonic()
        try:
            print("  " + procesar(FUENTES[fid], args.forzar, ahora, hoy))
        except ApiNoDisponible as e:
            # API del INDEC caída: no es una falla de la fuente (queda lo guardado y se reintenta en la próxima
            # corrida; si había una publicación prevista, lo avisa el control del calendario). Token rechazado: sí.
            print(f"  {'ERROR' if e.token else 'aviso'}: {e}")
            fallas += e.token
        except DescargaError as e:
            print(f"  ERROR de descarga: {e}")
            if args.modo == "completo":
                fallas += 1
            else:
                print("  (se reintenta en la próxima corrida)")
        except Exception as e:  # noqa: BLE001
            fallas += 1
            print(f"  ERROR: {e}")
        if time.monotonic() - inicio > 30:
            print(f"  (tardó {time.monotonic() - inicio:.0f} s)")

    # Derivadas: se recalculan si cambió su base (es una comparación de huellas, no cuesta nada).
    for fid, fuente in DERIVADAS.items():
        if args.fuentes and fid not in pedidas and not set(bases(fuente)) & set(pedidas):
            continue
        try:
            r = procesar_derivada(fuente, args.forzar and fid in pedidas, ahora)
            if args.modo == "completo" or not r.startswith("sin cambios"):
                print(f"[{fid}]\n  {r}")
        except Exception as e:  # noqa: BLE001
            fallas += 1
            print(f"[{fid}]\n  ERROR: {e}")

    if args.modo == "calendario" and not ids and not fallas:
        return 0

    if args.modo == "completo" and not args.fuentes:
        # Aviso: una publicación prevista para hoy o ayer que no entró.
        for fid, fuente in FUENTES.items():
            previstas = calendario.fechas(getattr(fuente, "CALENDARIO", ""), cal)
            # Lo previsto para hoy cuenta recién a la noche (una corrida manual de la mañana no es atraso).
            tope = hoy if momento.astimezone(TZ).hour >= 20 else hoy - timedelta(days=1)
            recientes = [f for f in previstas if hoy - timedelta(days=1) <= f <= tope]
            if recientes and (fecha_cambio(fid) or date.min) < recientes[-1]:
                fallas += 1
                print(f"AVISO: INDEC tenía previsto publicar {fid} el {recientes[-1]:%d/%m} y el dato todavía no entró.")

        demoradas = atrasos(hoy)
        if demoradas:
            print("[control de atrasos]")
        for fid, dias, tolerados in demoradas:
            # Pasada la tolerancia, avisa; al doble, cuenta como falla (para que no pase inadvertido).
            grave = dias > 2 * tolerados
            fallas += grave
            print(f"  {'ERROR' if grave else 'aviso'}: {fid} no tiene datos nuevos hace {dias} días "
                  f"(lo habitual es que no pasen más de {tolerados}). Conviene revisar la fuente.")

    if args.modo == "completo" and not args.fuentes:
        print("[catálogo de Monitor Argy]")
        try:
            print("  " + catalogo_monitor_argy())
        except Exception as e:  # noqa: BLE001
            print(f"  aviso: no se pudo actualizar ({e}); queda el anterior")
        print("[series de Monitor Argy (copia)]")
        try:
            frec = {f["id"]: f["frecuencia"] for f in json.loads((DATA / "monitorargy" / "catalogo.json").read_text("utf-8"))}
            print("  " + monitorargy.espejo(DATA / "monitorargy" / "series", UA, frec))
        except Exception as e:  # noqa: BLE001
            print(f"  aviso: no se pudo actualizar ({e}); quedan las copias anteriores")
    catalogo(cal, hoy)
    todas()
    return 1 if fallas else 0


if __name__ == "__main__":
    sys.exit(main())
