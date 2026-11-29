"""Orquestador (código propio, sin IA).

Calcula las fechas, ejecuta las cinco fases del SOP en orden, respeta las dependencias
(no avanza hasta que termina la construcción del modelo ni hasta que Validación aprueba)
y guarda el estado de la corrida para poder pausarla cuando se necesita a una persona.

Estados de una corrida: en_curso -> esperando_humano -> en_curso -> completada | cancelada
Decisiones humanas sobre un escalamiento:
  continuar   seguir (archivo subido, o aceptar un hallazgo esperado)
  reintentar  repetir la fase desde el inicio (después de corregir el origen)
  aprobar     aprobar el mensaje (opcionalmente editado) y publicarlo
  cancelar    terminar la corrida sin publicar
"""
from datetime import date
from pathlib import Path

from wbr import bitacora
from wbr.agentes import EsperaHumano, Ingesta, Publicacion, Validacion
from wbr.config import DESCARGAS, asegurar_carpetas
from wbr.conectores.navegador import Portal
from wbr.fechas import cuatro_semanas, semana_anterior, sello
from wbr.llm import LLM

FASES = ["carga_fuentes", "lista_produccion", "extraccion_bi", "metricas_calidad", "conciliacion_y_mensaje"]


class Corrida:
    def __init__(self, cid):
        d = bitacora.leer_corrida(cid)
        self.id, self.ctx, self.estado = cid, d["contexto"], d["estado"]
        self.llm = LLM()
        self.dir_descargas = DESCARGAS / f"corrida_{cid:03d}"
        self.dir_descargas.mkdir(parents=True, exist_ok=True)
        self._portal = None
        self.ingesta, self.validacion, self.publicacion = Ingesta(self), Validacion(self), Publicacion(self)

    def portal(self):
        if self._portal is None:
            self._portal = Portal().__enter__()
        return self._portal

    def cerrar(self):
        if self._portal is not None:
            self._portal.__exit__(None, None, None)
            self._portal = None

    def guardar(self, **campos):
        bitacora.guardar_corrida(self.id, contexto=self.ctx, **campos)


def nueva_corrida(fecha_ref: date, nota="") -> int:
    asegurar_carpetas()
    desde, hasta = semana_anterior(fecha_ref)
    desde4, hasta4 = cuatro_semanas(fecha_ref)
    ctx = {"fecha_ref": fecha_ref.isoformat(), "desde": desde.isoformat(), "hasta": hasta.isoformat(),
           "desde4": desde4.isoformat(), "hasta4": hasta4.isoformat(), "mes": hasta.strftime("%Y-%m"),
           "sello_ref": sello(fecha_ref), "sello_desde": sello(desde), "sello_hasta": sello(hasta),
           "fases_completadas": [], "archivos": {}, "omitir_validacion": []}
    cid = bitacora.crear_corrida(fecha_ref.isoformat(), ctx, nota)
    bitacora.registrar(cid, "orquestador", "inicio_corrida", "calcular_fechas", {"fecha_ref": fecha_ref.isoformat()},
                       {k: ctx[k] for k in ("desde", "hasta", "desde4", "hasta4", "mes")})
    return cid


# ---------------------------------------------------------------- fases
def fase_carga_fuentes(c: Corrida):
    a = c.ingesta.atender("descargar_fuentes")
    c.ctx["archivos"]["fuentes"] = a
    revisar = {"productividad": ("productividad", a["productividad"], "productividad"),
               "roster": ("roster", a["roster"], ""),
               "externo": ("externo", a["externo"], "")}
    for p, ruta in a["respuestas"].items():
        revisar[f"respuestas {p}"] = ("respuestas", ruta, f"respuestas:{p}")
    c.validacion.atender("revisar_archivos", fase="carga_fuentes", archivos=revisar)
    x = c.ctx
    c.ingesta.atender("cargar_al_modelo", archivos={
        "productividad": [(a["productividad"], f"productividad_{x['sello_hasta']}.csv")],
        "roster": [(a["roster"], f"DailyRoster_{x['sello_ref']}.csv")],
        "externo": [(a["externo"], f"sistema_externo_{x['sello_ref']}.xlsx")],
        "respuestas": [(r, Path(r).name) for r in a["respuestas"].values()]})


def fase_lista_produccion(c: Corrida):
    ruta = c.ingesta.atender("descargar_etiquetas_nuevas")
    c.validacion.atender("revisar_archivos", fase="lista_produccion",
                         archivos={"etiquetas nuevas": ("etiquetas_nuevas", ruta, "")})
    c.publicacion.atender("agregar_etiquetas_produccion", ruta=ruta)
    c.validacion.atender("revisar_pestanas", fase="lista_produccion", pestanas=[("lista_produccion", "lista")])
    c.ingesta.atender("exportar_y_cargar_lista")


def fase_extraccion_bi(c: Corrida):
    a = c.ingesta.atender("descargar_bi")
    c.ctx["archivos"]["bi"] = a
    c.validacion.atender("revisar_archivos", fase="extraccion_bi", archivos={
        "flujos por rater": ("flujos_rater", a["flujos_rater"], "flujos_rater"),
        "sistema externo por rater": ("externo_rater", a["externo_rater"], ""),
        "roster": ("roster_bi", a["roster_bi"], "")})
    c.publicacion.atender("escribir_bi", archivos=a)
    c.validacion.atender("revisar_pestanas", fase="extraccion_bi",
                         pestanas=[("datos_crudos", "ext_flujos"), ("reporte_diario", "reporte")])


def fase_metricas_calidad(c: Corrida):
    a = c.ingesta.atender("descargar_calidad")
    c.ctx["archivos"]["calidad"] = a
    c.validacion.atender("revisar_archivos", fase="metricas_calidad", archivos={
        "calidad flujo A": ("calidad_flujo", a["calidad_FA"], "calidad_FA"),
        "calidad flujo B": ("calidad_flujo", a["calidad_FB"], "calidad_FB"),
        "calidad por etiqueta": ("calidad_etiqueta", a["calidad_etiqueta"], ""),
        "flujo C (SQL)": ("flujo_c", a["flujo_c"], "flujo_c")})
    c.publicacion.atender("escribir_calidad", archivos=a)


def fase_conciliacion_y_mensaje(c: Corrida):
    x = c.ctx
    if x.get("mensaje_aprobado"):
        todos = [x["archivos"]["fuentes"]["productividad"], x["archivos"]["fuentes"]["roster"], x["archivos"]["fuentes"]["externo"],
                 *x["archivos"]["fuentes"]["respuestas"].values(), *x["archivos"]["bi"].values(), *x["archivos"]["calidad"].values()]
        c.publicacion.atender("publicar", texto=x["mensaje_aprobado"], archivos=todos)
        return
    c.validacion.atender("conciliar", fase="conciliacion_y_mensaje",
                         archivos_respuestas=list(x["archivos"]["fuentes"]["respuestas"].values()))
    m = c.publicacion.atender("redactar_mensaje")
    x["mensaje_borrador"] = m["texto"]
    c.publicacion.escalar("aprobacion_mensaje", "El mensaje semanal está listo para revisión y aprobación",
                          {"borrador": m["texto"]})


FUNCIONES = {f: globals()[f"fase_{f}"] for f in FASES}


# ---------------------------------------------------------------- ciclo principal
def avanzar(cid: int) -> dict:
    """Ejecuta fases hasta terminar o hasta necesitar a una persona."""
    c = Corrida(cid)
    if c.estado in ("completada", "cancelada"):
        return {"estado": c.estado}
    pend = bitacora.escalamientos(cid, "pendiente")
    if pend:
        return {"estado": "esperando_humano", "escalamiento": pend[0]["id"]}
    c.guardar(estado="en_curso")
    try:
        for fase in FASES:
            if fase in c.ctx["fases_completadas"]:
                continue
            c.guardar(fase=fase)
            with bitacora.paso(cid, "orquestador", "fase", fase) as r:
                try:
                    FUNCIONES[fase](c)
                    r["salida"] = {"resultado": "completada"}
                except EsperaHumano as e:
                    r["estado_error"] = "pausada"
                    r["salida"] ={"resultado": "pausada", "escalamiento": e.escalamiento_id, "tipo": e.tipo}
                    raise
            c.ctx["fases_completadas"].append(fase)
            c.guardar()
        c.guardar(estado="completada", fin=bitacora.ahora())
        bitacora.registrar(cid, "orquestador", "fin_corrida", "", None, {"estado": "completada"})
        return {"estado": "completada"}
    except EsperaHumano as e:
        c.guardar(estado="esperando_humano")
        return {"estado": "esperando_humano", "escalamiento": e.escalamiento_id, "tipo": e.tipo}
    except Exception as e:  # noqa: BLE001 - cualquier error inesperado se escala, nunca se ignora
        eid = bitacora.crear_escalamiento(cid, "orquestador", "error_inesperado", f"Error en la fase {bitacora.leer_corrida(cid)['fase']}",
                                          {"error": f"{type(e).__name__}: {e}"})
        c.guardar(estado="esperando_humano")
        return {"estado": "esperando_humano", "escalamiento": eid, "tipo": "error_inesperado"}
    finally:
        c.cerrar()


def decidir(eid: int, decision: str, nota: str = "", texto: str = "") -> dict:
    e = bitacora.resolver_escalamiento(eid, decision, nota)
    cid = e["corrida_id"]
    d = bitacora.leer_corrida(cid)
    ctx = d["contexto"]
    if decision == "cancelar":
        bitacora.guardar_corrida(cid, estado="cancelada", fin=bitacora.ahora())
        bitacora.registrar(cid, "orquestador", "fin_corrida", "", None, {"estado": "cancelada"})
        return {"estado": "cancelada"}
    if decision == "continuar" and e["tipo"] == "anomalia":
        ctx.setdefault("omitir_validacion", []).append(d["fase"])  # el analista acepta el hallazgo
    if decision == "aprobar":
        ctx["mensaje_aprobado"] = texto or ctx.get("mensaje_borrador")
    if decision == "rechazar":  # el analista rechaza el borrador: se vuelve a conciliar y redactar
        ctx.pop("mensaje_borrador", None)
    if decision == "reintentar" and d["fase"] == "conciliacion_y_mensaje":
        # una diferencia en la conciliación se corrige volviendo a escribir los Sheets que se comparan
        ctx["fases_completadas"] = [f for f in ctx["fases_completadas"] if f not in ("extraccion_bi", "metricas_calidad")]
    bitacora.guardar_corrida(cid, contexto=ctx, estado="en_curso")
    return avanzar(cid)
