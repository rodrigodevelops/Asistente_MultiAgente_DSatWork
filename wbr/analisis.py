"""Cálculos en Python (sin IA): script de resumen y conciliación data cruda vs. Sheets.

El LLM nunca calcula: recibe solo el resultado de estas funciones.
"""
import pandas as pd

from wbr.config import CFG
from wbr.conectores.hojas import PESTANAS

R = CFG["reglas"]
NOMBRES = {**R["codigos_flujo"], "FC": "Flujo C"}


def _acc(c, t):
    return round(100 * c / t, 2) if t else None


def _etiquetas(df, n=2, minimo=10):
    """Mejores y peores etiquetas por accuracy (con un mínimo de tareas para que sea representativo)."""
    df = df[df["tareas"] >= minimo].copy()
    if df.empty:
        return "", ""
    df["accuracy"] = (100 * df["correctas"] / df["tareas"]).round(2)
    df = df.sort_values(["accuracy", "tareas"], ascending=[False, False])
    fmt = lambda d: ", ".join(f"{r.etiqueta} ({r.accuracy}%)" for r in d.itertuples())
    return fmt(df.head(n)), fmt(df.tail(n).iloc[::-1])


def calcular_resumen(h, desde: str, hasta: str) -> pd.DataFrame:
    """Réplica del script de resumen: una fila por flujo con sus métricas de la semana."""
    filas = []
    et = h.leer("metricas_calidad", "etiquetas_raw")
    et["semana_inicio"] = et["semana_inicio"].astype(str)
    previa = (pd.Timestamp(desde) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    for codigo, pestana in (("FA", "flujo_a_raw"), ("FB", "flujo_b_raw")):
        df = h.leer("metricas_calidad", pestana)
        t, c = len(df), int(df["correcta"].astype(int).sum())
        e_sem = et[(et["semana_inicio"] == desde) & (et["flujo"] == codigo)]
        e_prev = et[(et["semana_inicio"] == previa) & (et["flujo"] == codigo)]
        acc_prev = _acc(int(e_prev["correctas"].sum()), int(e_prev["tareas"].sum()))
        mejores, peores = _etiquetas(e_sem)
        acc = _acc(c, t)
        filas.append([f"{desde} a {hasta}", NOMBRES[codigo], t, c, acc, acc_prev,
                      round(acc - acc_prev, 2) if acc is not None and acc_prev is not None else None,
                      int(df["rater"].nunique()), mejores, peores])
    dc = h.leer("metricas_calidad", "flujo_c_raw")
    dc["correcta"] = dc["correcta"].astype(int)
    g = dc.groupby("etiqueta", as_index=False)["correcta"].agg(tareas="count", correctas="sum")
    mejores, peores = _etiquetas(g, minimo=5)  # el flujo C tiene menos volumen por etiqueta
    filas.append([f"{desde} a {hasta}", "Flujo C", len(dc), int(dc["correcta"].sum()), _acc(int(dc["correcta"].sum()), len(dc)),
                  None, None, int(dc["rater"].nunique()), mejores, peores])
    return pd.DataFrame(filas, columns=PESTANAS[("metricas_calidad", "resumen")])


def conciliar(h, archivos_respuestas: list, flujo_c: pd.DataFrame, desde: str, hasta: str) -> dict:
    """Recalcula desde la data cruda y compara con lo que quedó pegado en los Sheets."""
    tol = R["tolerancia_accuracy_pp"]
    crudo = pd.concat([pd.read_csv(a, dtype={"correcta": int}) for a in archivos_respuestas])
    crudo = crudo[(crudo["fecha_completado"] >= desde) & (crudo["fecha_completado"] <= hasta)]
    comparaciones = []

    def comparar(flujo, indicador, valor_crudo, valor_hoja, fuente, tolerancia=0, faltantes=None):
        dif = None if valor_crudo is None or valor_hoja is None else round(valor_hoja - valor_crudo, 2)
        ok = dif is not None and abs(dif) <= tolerancia
        x = {"flujo": flujo, "indicador": indicador, "fuente_sheets": fuente, "crudo": valor_crudo, "sheets": valor_hoja,
             "dif": dif, "unidad": "pp" if indicador == "accuracy" else "",
             "dif_pct": round(100 * dif / valor_crudo, 1) if dif is not None and valor_crudo and indicador != "accuracy" else None,
             "ok": ok}
        if faltantes:
            x["faltantes"] = faltantes
        comparaciones.append(x)

    resumen = h.leer("metricas_calidad", "resumen").set_index("flujo")
    ext = h.leer("datos_crudos", "ext_flujos")
    ext["fecha"] = ext["fecha"].astype(str)
    ext = ext[(ext["fecha"] >= desde) & (ext["fecha"] <= hasta)]
    rep = h.leer("reporte_diario", "reporte")
    rep["fecha"] = rep["fecha"].astype(str)
    rep = rep[(rep["fecha"] >= desde) & (rep["fecha"] <= hasta)]

    for codigo, pestana in (("FA", "flujo_a_raw"), ("FB", "flujo_b_raw")):
        nombre = NOMBRES[codigo]
        cf = crudo[crudo["flujo"] == codigo]
        t, c = len(cf), int(cf["correcta"].sum())
        hoja = h.leer("metricas_calidad", pestana)
        hoja["correcta"] = hoja["correcta"].astype(int)
        comparar(nombre, "tareas", t, len(hoja), f"Métricas de calidad / {pestana}")
        comparar(nombre, "correctas", c, int(hoja["correcta"].sum()), f"Métricas de calidad / {pestana}")
        faltan = sorted(set(cf["rater"]) - set(hoja["rater"]))
        comparar(nombre, "raters", int(cf["rater"].nunique()), int(hoja["rater"].nunique()), f"Métricas de calidad / {pestana}",
                 faltantes=faltan)
        # accuracy que resultaría de la pestaña tal como quedó pegada
        comparar(nombre, "accuracy", _acc(c, t), _acc(int(hoja["correcta"].sum()), len(hoja)),
                 f"Métricas de calidad / {pestana}", tol)
        comparar(nombre, "tareas", t, int(ext[ext["flujo"] == nombre]["tareas"].sum()), "Datos crudos / ext_flujos (semana)")
        comparar(nombre, "tareas", t, int(rep[rep["flujo"] == nombre]["tareas"].sum()), "Reporte diario (semana)")
        if nombre in resumen.index:
            comparar(nombre, "accuracy", _acc(c, t), float(resumen.loc[nombre, "accuracy"]), "Métricas de calidad / resumen", tol)
    hc = h.leer("metricas_calidad", "flujo_c_raw")
    comparar("Flujo C", "tareas", len(flujo_c), len(hc), "Métricas de calidad / flujo_c_raw")
    comparar("Flujo C", "correctas", int(flujo_c["correcta"].astype(int).sum()), int(hc["correcta"].astype(int).sum()),
             "Métricas de calidad / flujo_c_raw")
    difs = [x for x in comparaciones if not x["ok"]]
    return {"estado": "ok" if not difs else "con_diferencias", "semana": f"{desde} a {hasta}",
            "comparaciones": len(comparaciones), "diferencias": difs}
