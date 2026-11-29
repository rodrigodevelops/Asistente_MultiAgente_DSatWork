"""Registro de herramientas y permisos por agente (gobernanza en código).

Un agente solo puede ejecutar las herramientas de su lista en PERMISOS. Cualquier
intento de usar otra se rechaza, se registra en la bitácora como `rechazo_permiso`
y no se ejecuta. Cada uso queda en la bitácora con entrada, salida y hora.
"""
from pathlib import Path

import pandas as pd

from wbr import analisis, bitacora, reglas
from wbr.conectores import otros
from wbr.conectores.hojas import hojas

PERMISOS = {
    "ingesta": {"abrir_sesion", "descargar_tabla", "consultar_sql", "buscar_archivo_externo", "subir_a_drive",
                "ejecutar_carga_etl", "construir_modelo", "exportar_pestana_csv", "llm", "crear_escalamiento"},
    "validacion": {"leer_pestana", "validar_archivo", "validar_pestana", "conciliar", "llm", "crear_escalamiento"},
    "publicacion": {"leer_pestana", "escribir_pestana", "agregar_filas", "ejecutar_resumen", "publicar_mensaje",
                    "respaldar_archivos", "llm", "crear_escalamiento"},
}


class FueraDePermiso(Exception):
    pass


def resumir(x):
    """Lo que se guarda en la bitácora como salida: nunca tablas completas."""
    if isinstance(x, pd.DataFrame):
        return {"filas": len(x), "columnas": list(x.columns)}
    if isinstance(x, Path):
        return str(x)
    if isinstance(x, dict) and "prompt" in x:  # llamadas al LLM: se guarda el prompt aparte en la entrada
        return {k: v for k, v in x.items() if k != "prompt"}
    return x


def usar(corrida, quien: str, cual: str, **params):
    """`quien` es el agente que pide la herramienta y `cual` el nombre de la herramienta."""
    if cual not in PERMISOS[quien]:
        bitacora.registrar(corrida.id, quien, "rechazo_permiso", cual, params,
                           {"motivo": f"La herramienta '{cual}' no está en la lista de {quien}"}, "rechazado")
        raise FueraDePermiso(f"{quien} no tiene permiso para usar '{cual}'")
    fn = REGISTRO[cual]
    entrada = {k: (v if not isinstance(v, pd.DataFrame) else f"<tabla de {len(v)} filas>") for k, v in params.items()}
    evento = "llm" if cual == "llm" else "herramienta"
    with bitacora.paso(corrida.id, quien, evento, cual, entrada) as r:
        resultado = fn(corrida, **params)
        r["salida"] = resumir(resultado)
        if evento == "llm":
            r["salida"]["prompt_caracteres"] = len(resultado["prompt"])
    return resultado


# ---------------------------------------------------------------- implementaciones
def _abrir_sesion(c):
    return c.portal().iniciar_sesion()


def _descargar_tabla(c, tabla, filtros, nombre):
    destino = c.dir_descargas / nombre
    return c.portal().descargar(tabla, filtros, destino)


def _consultar_sql(c, sql, params):
    return otros.consultar_sql(sql, tuple(params))


def _buscar_archivo_externo(c, desde_sello):
    p = otros.buscar_archivo_externo(desde_sello)
    return {"encontrado": bool(p), "archivo": str(p) if p else None}


def _subir_a_drive(c, origen, app, nombre):
    return {"destino": otros.subir_a_drive(Path(origen), app, nombre)}


def _ejecutar_carga_etl(c, app):
    return {"resultado": c.portal().etl_cargar(app)}


def _construir_modelo(c, tiempo_max_s):
    return c.portal().etl_construir(tiempo_max_s)


def _exportar_pestana_csv(c, libro, pestana, nombre):
    return {"archivo": str(hojas().exportar_csv(libro, pestana, c.dir_descargas / nombre))}


def _leer_pestana(c, libro, pestana):
    return hojas().leer(libro, pestana)


def _validar_archivo(c, tipo, ruta, clave_conteo=""):
    return reglas.validar_archivo(tipo, ruta, c.ctx, clave_conteo, c.id)


def _validar_pestana(c, libro, pestana):
    df = hojas().leer(libro, pestana)
    regla = {("lista_produccion", "lista"): reglas.validar_lista_produccion,
             ("datos_crudos", "ext_flujos"): reglas.validar_ext_flujos,
             ("reporte_diario", "reporte"): reglas.validar_reporte_diario}[(libro, pestana)]
    return regla(df)


def _conciliar(c, archivos_respuestas, desde, hasta):
    fc = otros.consultar_sql("SELECT * FROM vista_flujo_c WHERE fecha_completado BETWEEN ? AND ?", (desde, hasta))
    return analisis.conciliar(hojas(), archivos_respuestas, fc, desde, hasta)


def _escribir_pestana(c, libro, pestana, datos):
    return {"filas_escritas": hojas().reemplazar_datos(libro, pestana, datos)}


def _agregar_filas(c, libro, pestana, datos):
    return {"filas_agregadas": hojas().agregar_filas(libro, pestana, datos)}


def _ejecutar_resumen(c, desde, hasta):
    h = hojas()
    df = analisis.calcular_resumen(h, desde, hasta)
    h.reemplazar_datos("metricas_calidad", "resumen", df)
    return df


def _publicar_mensaje(c, texto):
    return otros.publicar_mensaje(texto)


def _respaldar_archivos(c, archivos, carpeta):
    return {"carpeta": otros.respaldar(archivos, carpeta), "archivos": len(archivos)}


def _llm(c, tarea, hechos, agente, alcance, instruccion, formato_json=False):
    return c.llm.generar(tarea, hechos, agente, alcance, instruccion, formato_json)


def _crear_escalamiento(c, agente, tipo, motivo, detalle):
    return bitacora.crear_escalamiento(c.id, agente, tipo, motivo, detalle)


REGISTRO = {n[1:]: f for n, f in globals().items() if n.startswith("_") and callable(f) and not n.startswith("__")}
