"""Reglas de validación (código propio, deterministas). Las usa el agente de Validación.

Cada regla devuelve hallazgos: {codigo, archivo, detalle, datos}. Un hallazgo detiene
el proceso antes de que el dato llegue a los Sheets. Las reglas reproducen la doble
validación manual que hacía el analista y los errores típicos del SOP.
"""
from datetime import date
from pathlib import Path
from statistics import median

import pandas as pd

from wbr import bitacora
from wbr.config import CFG

R = CFG["reglas"]

# columna que identifica cada tarea: un mismo valor no puede aparecer dos veces
ID_TAREA = {"respuestas": "id_tarea", "calidad_flujo": "pregunta_id", "flujo_c": "pregunta_id"}

# columnas, columna de fecha, ventana esperada ("semana" | "cuatro" | None), revisar cobertura diaria
ESPEC = {
    "productividad": (["fecha", "rater", "tareas", "horas"], "fecha", "semana", True),
    "roster": (["mes", "rater", "nombre", "equipo", "estado", "fecha_ingreso"], None, None, False),
    "respuestas": (["id_tarea", "fecha_creacion", "fecha_completado", "proyecto", "flujo", "etiqueta", "rater", "correcta"],
                   "fecha_completado", "semana", False),
    "externo": (["semana_inicio", "rater", "horas_conectado", "adherencia_pct"], None, None, False),
    "etiquetas_nuevas": (["etiqueta", "tareas"], None, None, False),
    "flujos_rater": (["fecha", "rater", "flujo_codigo", "tareas", "correctas", "accuracy"], "fecha", "cuatro", True),
    "externo_rater": (["semana_inicio", "rater", "horas_conectado", "adherencia_pct"], "semana_inicio", "cuatro", False),
    "roster_bi": (["mes", "rater", "nombre", "equipo", "estado"], None, None, False),
    "calidad_flujo": (["fecha_completado", "fecha_creacion", "rater", "etiqueta", "pregunta_id", "correcta"],
                      "fecha_completado", "semana", False),
    "calidad_etiqueta": (["semana_inicio", "etiqueta", "flujo", "tareas", "correctas", "accuracy"], None, None, False),
    "flujo_c": (["fecha_completado", "fecha_creacion", "rater", "etiqueta", "pregunta_id", "correcta"],
                "fecha_completado", "semana", False),
}


def leer(ruta) -> pd.DataFrame:
    ruta = str(ruta)
    return pd.read_excel(ruta) if ruta.endswith(".xlsx") else pd.read_csv(ruta, dtype=str)


def validar_archivo(tipo: str, ruta, ctx: dict, clave_conteo: str, corrida_id: int) -> list[dict]:
    cols, col_fecha, ventana, cobertura = ESPEC[tipo]
    nombre = Path(str(ruta)).name
    h = []

    def hallazgo(codigo, detalle, **datos):
        h.append({"codigo": codigo, "archivo": nombre, "detalle": detalle, "datos": datos})

    df = leer(ruta)
    if df.empty:
        hallazgo("archivo_vacio", "el archivo no tiene filas")
        return h
    # 1. encabezado repetido dentro de los datos
    repetidas = df[(df.astype(str) == pd.Series(df.columns, index=df.columns)).all(axis=1)]
    if len(repetidas):
        hallazgo("encabezado_duplicado", f"el encabezado aparece repetido {len(repetidas)} vez/veces dentro de los datos",
                 filas=[int(i) + 2 for i in repetidas.index])
        df = df.drop(repetidas.index)
    # 2. columnas esperadas
    faltan, sobran = [c for c in cols if c not in df.columns], [c for c in df.columns if c not in cols]
    if faltan or sobran:
        hallazgo("columnas", f"columnas faltantes {faltan} y sobrantes {sobran}", faltan=faltan, sobran=sobran)
    # 2b. tareas duplicadas (el mismo ID de tarea aparece más de una vez)
    col_id = ID_TAREA.get(tipo)
    if col_id and col_id in df.columns:
        repetidos = df[df[col_id].duplicated(keep=False)]
        if len(repetidos):
            ids = repetidos[col_id].astype(str).unique()
            extra = len(repetidos) - len(ids)
            hallazgo("tarea_duplicada", f"{len(ids)} tarea(s) aparecen más de una vez ({extra} fila(s) de más de {len(df)}); "
                     f"por ejemplo {', '.join(ids[:3])}", ids=list(ids[:20]), filas_de_mas=int(extra))
    # 3. rango de fechas y cobertura de días
    if col_fecha and ventana and col_fecha in df.columns:
        desde, hasta = (ctx["desde"], ctx["hasta"]) if ventana == "semana" else (ctx["desde4"], ctx["hasta4"])
        f = df[col_fecha].astype(str)
        fuera = f[(f < desde) | (f > hasta)]
        if len(fuera):
            hallazgo("fechas_fuera_de_rango", f"{len(fuera)} filas fuera del rango {desde} a {hasta} "
                     f"(el archivo va de {f.min()} a {f.max()})", desde=desde, hasta=hasta, minimo=f.min(), maximo=f.max())
        if cobertura:
            esperados = {d.isoformat() for d in pd.date_range(desde, hasta).date}
            faltantes = sorted(esperados - set(f))
            if faltantes:
                hallazgo("dias_faltantes", f"faltan {len(faltantes)} día(s) dentro del rango: {', '.join(faltantes[:5])}",
                         dias=faltantes)
    # 4. códigos de flujo conocidos
    if tipo == "flujos_rater" and "flujo_codigo" in df.columns:
        raros = sorted(set(df["flujo_codigo"]) - set(R["codigos_flujo"]))
        if raros:
            hallazgo("codigo_desconocido", f"códigos de flujo sin regla de reemplazo: {raros}", codigos=raros)
    # 5. volumen contra las corridas anteriores
    if clave_conteo:
        hist = bitacora.historial_conteos(clave_conteo, corrida_id)
        bitacora.guardar_conteo(clave_conteo, corrida_id, ctx["fecha_ref"], len(df))
        if len(hist) >= 2:
            m = median(hist)
            razon = len(df) / m if m else 1
            # La banda es ±30 % o, en volúmenes chicos, 5 desviaciones de Poisson (5·√m): con pocas filas
            # la variación natural de una semana a otra supera el 30 % y generaría falsas alarmas.
            abajo = max((1 - R["tolerancia_conteo_min"]) * m, 5 * m ** 0.5)
            arriba = max((R["tolerancia_conteo_max"] - 1) * m, 5 * m ** 0.5)
            if not (m - abajo <= len(df) <= m + arriba):
                hallazgo("conteo_atipico", f"{len(df)} filas contra una mediana de {int(m)} en las últimas {len(hist)} corridas "
                         f"({round(100 * razon)} %)", filas=len(df), mediana=m, razon=round(razon, 2))
    return h


def validar_lista_produccion(df: pd.DataFrame) -> list[dict]:
    h = []
    exc = df[df["etiqueta"].astype(str).str.startswith(R["prefijo_etiqueta_excluida"])]
    if len(exc):
        h.append({"codigo": "etiqueta_excluida_en_lista", "archivo": "Lista de producción",
                  "detalle": f"la lista contiene {len(exc)} etiqueta(s) de la categoría excluida: {list(exc['etiqueta'])[:5]}",
                  "datos": {"etiquetas": list(exc["etiqueta"])}})
    dup = df[df["etiqueta"].duplicated()]
    if len(dup):
        h.append({"codigo": "etiqueta_duplicada", "archivo": "Lista de producción",
                  "detalle": f"{len(dup)} etiqueta(s) repetidas", "datos": {"etiquetas": list(dup["etiqueta"])}})
    return h


def validar_ext_flujos(df: pd.DataFrame) -> list[dict]:
    validos = set(R["codigos_flujo"].values())
    raros = sorted(set(df["flujo"].astype(str)) - validos)
    if raros:
        return [{"codigo": "reemplazo_pendiente", "archivo": "Datos crudos / ext_flujos",
                 "detalle": f"quedaron valores sin reemplazar en la columna flujo: {raros}", "datos": {"valores": raros}}]
    return []


def validar_reporte_diario(df: pd.DataFrame) -> list[dict]:
    dup = df[df.duplicated(["fecha", "flujo"])]
    if len(dup):
        return [{"codigo": "semana_duplicada", "archivo": "Reporte diario",
                 "detalle": f"{len(dup)} fila(s) de fecha y flujo repetidas", "datos": {"fechas": sorted(set(dup["fecha"].astype(str)))[:7]}}]
    return []
