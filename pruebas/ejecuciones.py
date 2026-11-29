"""Ejecuciones medidas para el documento final.

Serie A: 13 corridas semanales normales (lunes 7 de septiembre a lunes 30 de noviembre).
Serie B: 13 corridas semanales: 2 normales (para tener historial) y 11 con una falla
         inyectada cada una, para medir si el sistema la detecta antes de publicar.

Las decisiones humanas las toma un "analista simulado" que hace lo mismo que haría
Rodrigo en el panel: subir el archivo externo, corregir el origen de una falla y
reintentar, y aprobar el mensaje. Todo queda en la bitácora con su hora.

Requiere la réplica corriendo:  python -m replica.app
Uso:  python -m pruebas.ejecuciones  -> escribe resultados en resultados/
"""
import json
import shutil
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from datos_sinteticos import generar
from replica import etl
from wbr import bitacora, config, orquestador
from wbr.conectores.hojas import hojas

SALIDA = config.RAIZ / "resultados"
LUNES = [date(2026, 9, 7) + timedelta(weeks=i) for i in range(13)]

# falla -> (tipo de escalamiento esperado, códigos aceptados (basta uno), cómo la corrige el analista)
FALLAS = {
    "sesion_expirada": ("sesion", [], "volver a iniciar sesión"),
    "externo_ausente": ("falta_archivo", [], "subir el archivo"),
    "filas_truncadas": ("anomalia", ["conteo_atipico"], "volver a exportar"),
    "build_falla": ("falla_construccion", [], "reconstruir el modelo"),
    "etiqueta_excluida_en_lista": ("anomalia", ["etiqueta_excluida_en_lista"], "quitar la etiqueta de la lista"),
    "fechas_corridas": ("anomalia", ["fechas_fuera_de_rango", "dias_faltantes"], "corregir el filtro de fechas"),
    "columna_faltante": ("anomalia", ["columnas"], "exportar la vista correcta"),
    "encabezado_duplicado": ("anomalia", ["encabezado_duplicado"], "volver a exportar"),
    "codigo_desconocido": ("anomalia", ["codigo_desconocido"], "agregar la regla de reemplazo o corregir el origen"),
    "build_incompleto": ("anomalia", ["dias_faltantes"], "reconstruir el modelo completo"),
    "diferencia_sheets": ("anomalia", ["diferencia_conciliacion"], "volver a pegar los datos"),
}


def subir_externo(fecha_ref):
    desde, _ = orquestador.semana_anterior(fecha_ref)
    nombre = f"sistema_externo_{desde:%Y%m%d}.xlsx"
    shutil.copy(config.INSUMOS_EXTERNOS / nombre, config.ENTRADA_MANUAL / nombre)


def corregir(falla):
    """Lo que haría el analista al recibir el escalamiento: corregir el origen."""
    config.fijar_fallas([])
    if falla == "etiqueta_excluida_en_lista":
        h = hojas()
        df = h.leer("lista_produccion", "lista")
        h.reemplazar_datos("lista_produccion", "lista", df[~df["etiqueta"].str.startswith("EXC_")].reset_index(drop=True))
    if falla == "build_incompleto":
        etl.construir()


def correr(fecha_ref, falla=None, serie=""):
    escalados = []
    config.fijar_fallas([falla] if falla and falla not in ("externo_ausente", "etiqueta_excluida_en_lista") else [])
    if falla == "etiqueta_excluida_en_lista":
        hojas().agregar_filas("lista_produccion", "lista", pd.DataFrame({"etiqueta": ["EXC_etiqueta_058"]}))
    if falla != "externo_ausente":
        subir_externo(fecha_ref)  # el analista sube el archivo al iniciar
    t0 = time.perf_counter()
    cid = orquestador.nueva_corrida(fecha_ref, nota=f"{serie} {falla or 'normal'}")
    r = orquestador.avanzar(cid)
    reintentos = 0
    while r["estado"] == "esperando_humano":
        e = bitacora.escalamientos(cid, "pendiente")[0]
        detalle = json.loads(e["detalle"]) if e["detalle"].startswith("{") else {}
        codigos = sorted({h["codigo"] for h in detalle.get("hallazgos", [])})
        escalados.append({"tipo": e["tipo"], "codigos": codigos, "agente": e["agente"]})
        if e["tipo"] == "aprobacion_mensaje":
            r = orquestador.decidir(e["id"], "aprobar", "aprobado sin cambios")
        elif e["tipo"] == "falta_archivo":
            subir_externo(fecha_ref)
            r = orquestador.decidir(e["id"], "continuar", "archivo subido")
        elif falla and reintentos < 2:
            corregir(falla)
            reintentos += 1
            r = orquestador.decidir(e["id"], "reintentar", FALLAS[falla][2])
        else:  # falso positivo (o persiste tras corregir): el analista lo revisa y lo acepta
            r = orquestador.decidir(e["id"], "continuar", "revisado por el analista: aceptado")
    total = time.perf_counter() - t0
    esc = bitacora.escalamientos(cid)
    espera = sum((datetime.fromisoformat(x["resuelto"]) - datetime.fromisoformat(x["creado"])).total_seconds() for x in esc)
    bit = bitacora.leer_bitacora(cid)
    llm = [b for b in bit if b["evento"] == "llm"]
    tokens = sum(json.loads(b["salida"]).get("tokens_entrada", 0) + json.loads(b["salida"]).get("tokens_salida", 0) for b in llm)
    resultado = {"serie": serie, "corrida": cid, "fecha_ref": fecha_ref.isoformat(), "falla": falla or "ninguna",
                 "estado_final": r["estado"], "duracion_s": round(total, 1), "espera_humana_s": round(espera, 1),
                 "escalamientos": len(esc), "tipos": [x["tipo"] for x in escalados],
                 "registros_bitacora": len(bit), "llamadas_llm": len(llm), "tokens_llm": tokens}
    if falla:
        tipo_esp, codigos_esp = FALLAS[falla][:2]
        primero = next((x for x in escalados if x["tipo"] != "aprobacion_mensaje"), None)
        resultado["detectada"] = bool(primero and primero["tipo"] == tipo_esp and (not codigos_esp or bool(set(codigos_esp) & set(primero["codigos"]))))
        resultado["detectada_por"] = (primero or {}).get("agente")
        resultado["hallazgos"] = (primero or {}).get("codigos")
        resultado["segundos_hasta_deteccion"] = round(
            (datetime.fromisoformat(esc[0]["creado"]) - datetime.fromisoformat(bitacora.leer_corrida(cid)["inicio"])).total_seconds(), 1)
    otros = [x for x in escalados if x["tipo"] not in ("aprobacion_mensaje",)]
    if falla:
        otros = otros[1:]  # el primero es la detección de la falla inyectada
    resultado["falsos_positivos"] = sum(1 for x in otros if not (falla and x["tipo"] == FALLAS[falla][0]))
    print(json.dumps(resultado, ensure_ascii=False))
    return resultado


def main():
    SALIDA.mkdir(exist_ok=True)
    filas = []
    generar.generar()
    for lunes in LUNES:
        filas.append(correr(lunes, None, "A"))
    shutil.copy(config.DB_SISTEMA, SALIDA / "sistema_serie_A.db")

    generar.generar()
    plan = [None, None] + list(FALLAS)
    for lunes, falla in zip(LUNES, plan):
        filas.append(correr(lunes, falla, "B"))
    shutil.copy(config.DB_SISTEMA, SALIDA / "sistema_serie_B.db")
    pd.DataFrame(filas).to_csv(SALIDA / "ejecuciones.csv", index=False)
    print("Listo:", SALIDA / "ejecuciones.csv")


if __name__ == "__main__":
    main()
