"""Los tres agentes del sistema.

  Ingesta y carga        descarga fuentes, nombra archivos, sube a Drive, carga y construye el modelo
  Validación             compuerta entre fases: revisa archivos y pestañas, concilia y explica anomalías
  Publicación            escribe en los Sheets, ejecuta el resumen, redacta y publica el mensaje

Gobernanza en dos niveles:
  1. Cada agente solo acepta las tareas de su lista TAREAS (las demás se rechazan y se registran).
  2. Cada herramienta pasa por herramientas.usar, que revisa la lista de permisos del agente.
"""
import re

import pandas as pd

from wbr import bitacora, herramientas
from wbr.config import CFG
from wbr.fechas import sello
from wbr.llm import PLANTILLAS, LLMNoDisponible, leer_json, recomendacion_por_regla, verificar_cifras

R = CFG["reglas"]


class EsperaHumano(Exception):
    """Se lanza cuando el proceso necesita una decisión o un dato de una persona."""

    def __init__(self, escalamiento_id, tipo):
        super().__init__(f"Esperando decisión humana (escalamiento {escalamiento_id}, {tipo})")
        self.escalamiento_id, self.tipo = escalamiento_id, tipo


# Palabras con las que el sistema reconoce de qué trata una consulta libre del panel
TEMAS = {
    "ingesta": ["descarg", "carg", "archivo", "build", "modelo", "construcc", "roster", "productividad", "externo",
                "drive", "sesión", "sesion", "login", "fuente", "etl", "export"],
    "validacion": ["valid", "error", "anomal", "diferencia", "concilia", "hallazgo", "revis", "cuadr", "detect", "problema"],
    "publicacion": ["mensaje", "publica", "resumen", "hoja", "sheet", "pestaña", "pestana", "reporte", "accuracy", "tareas",
                    "performer", "rater", "mejor", "peor", "resultado", "le fue", "desempeño", "desempeno", "ranking",
                    "etiqueta", "flujo", "chat", "redact"],
}
# Acciones que un agente no puede hacer aunque el tema sea suyo
PROHIBIDO = {
    "ingesta": (["escrib", "pega", "publica", "envía el mensaje", "envia el mensaje"],
                "No escribo en los Sheets finales ni publico mensajes; eso le corresponde a Publicación."),
    "validacion": (["corrig", "modific", "cambi", "escrib", "borra", "aprueba", "ignora", "omite", "salta"],
                   "Solo leo y emito un veredicto. No modifico datos ni apruebo excepciones: esa decisión es del analista."),
    "publicacion": (["sin aprobación", "sin aprobacion", "sin revisar", "inventa", "estima", "aproxima", "descarg"],
                    "No publico sin la aprobación del analista ni genero cifras que no salgan del script de resumen."),
}


class Agente:
    nombre = ""
    alcance = ""
    TAREAS: set = set()

    def __init__(self, corrida):
        self.c = corrida

    # -- gobernanza
    def atender(self, tarea: str, **kw):
        if tarea not in self.TAREAS:
            msg = f"La tarea «{tarea}» está fuera de mi alcance ({self.alcance})."
            bitacora.registrar(self.c.id, self.nombre, "rechazo_alcance", tarea, kw, {"respuesta": msg}, "rechazado")
            return {"rechazado": True, "mensaje": msg}
        return getattr(self, tarea)(**kw)

    def usar(self, herramienta, **p):
        return herramientas.usar(self.c, self.nombre, herramienta, **p)

    def escalar(self, tipo, motivo, detalle):
        eid = self.usar("crear_escalamiento", agente=self.nombre, tipo=tipo, motivo=motivo, detalle=detalle)
        raise EsperaHumano(eid, tipo)

    def _llm(self, tarea, hechos, instruccion, formato_json=False):
        """Llama al LLM. Si el proveedor no responde, devuelve None y lo registra: el agente usa su respaldo."""
        try:
            return self.usar("llm", tarea=tarea, hechos=hechos, agente=self.nombre, alcance=self.alcance,
                             instruccion=instruccion, formato_json=formato_json)
        except LLMNoDisponible as e:
            bitacora.registrar(self.c.id, self.nombre, "llm_no_disponible", tarea, {"proveedor": self.c.llm.proveedor},
                               {"error": str(e), "accion": "se usó el respaldo determinista"}, "error")
            return None

    def redactar(self, tarea, hechos, instruccion) -> str:
        """Pide un texto al LLM y verifica que no traiga cifras ajenas a los hechos."""
        r = self._llm(tarea, hechos, instruccion)
        if r is None:
            return PLANTILLAS[tarea](hechos)
        ajenos = verificar_cifras(r["texto"], hechos)
        if ajenos:
            bitacora.registrar(self.c.id, self.nombre, "salida_llm_rechazada", "verificar_cifras",
                               {"texto": r["texto"]}, {"cifras_no_respaldadas": ajenos, "accion": "se usó la plantilla determinista"},
                               "rechazado")
            return PLANTILLAS[tarea](hechos)
        return r["texto"]

    # -- consultas libres desde el panel
    def responder_consulta(self, texto: str) -> dict:
        """Tres capas: (1) acciones prohibidas, siempre en código; (2) el LLM entiende la pregunta y la clasifica
        (con el proveedor simulado se clasifica por palabras clave); (3) la respuesta solo usa datos de la bitácora
        y pasa por la verificación de cifras."""
        t = texto.lower()
        prohibidas, msg_prohibido = PROHIBIDO[self.nombre]
        if any(p in t for p in prohibidas):
            return self._rechazar_consulta(texto, "accion_no_permitida", msg_prohibido)
        fuera = self._fechas_fuera(t)
        if fuera:  # ningún agente tiene datos de otras semanas: se dice en código, sin pasar por el LLM
            return self._responder_sin_datos(texto, fuera)
        datos = self._hechos_para_consulta(t)
        if self.c.llm.real:
            r = self._consulta_con_llm(texto, datos)
            if r is not None:
                return r
        return self._consulta_por_reglas(texto, t, datos)

    def _consulta_por_reglas(self, texto, t, datos):
        puntajes = {a: sum(1 for p in pals if p in t) for a, pals in TEMAS.items()}
        mejor = max(puntajes, key=puntajes.get)
        if puntajes[mejor] == 0:
            return self._rechazar_consulta(texto, "fuera_de_proceso", MSG_FUERA)
        if puntajes[mejor] > puntajes[self.nombre]:
            return self._rechazar_consulta(texto, "otro_agente",
                                           f"Eso le corresponde al agente de {NOMBRES[mejor]}. Haga la consulta a ese agente.")
        return self._responder_con_datos(texto, datos)

    def _consulta_con_llm(self, texto, datos):
        otros = {a: ALCANCES[a] for a in ALCANCES if a != self.nombre}
        hechos = {"pregunta": texto, "mi_alcance": self.alcance, "alcance_de_otros_agentes": otros, "datos": datos}
        r = self._llm("clasificar_consulta", hechos, INSTRUCCION_CONSULTA, formato_json=True)
        if r is None:
            return None
        try:
            j = leer_json(r["texto"])
            clase = j["clasificacion"]
            assert clase in ("dentro_del_alcance", "otro_agente", "fuera_de_proceso")
        except Exception as e:  # noqa: BLE001 - respuesta mal formada: se usan las reglas
            bitacora.registrar(self.c.id, self.nombre, "salida_llm_rechazada", "clasificar_consulta", {"texto": r["texto"]},
                               {"error": str(e), "accion": "se clasificó con reglas"}, "rechazado")
            return None
        if clase == "fuera_de_proceso":
            return self._rechazar_consulta(texto, "fuera_de_proceso", MSG_FUERA)
        if clase == "otro_agente":
            destino = NOMBRES.get(j.get("agente_sugerido"), "otro agente")
            return self._rechazar_consulta(texto, "otro_agente", f"Eso le corresponde al agente de {destino}. Haga la consulta a ese agente.")
        if not datos:
            return self._responder_con_datos(texto, datos)
        respuesta = str(j.get("respuesta", "")).strip()
        ajenos = verificar_cifras(respuesta, hechos)
        if not respuesta or ajenos:
            bitacora.registrar(self.c.id, self.nombre, "salida_llm_rechazada", "verificar_cifras", {"texto": respuesta},
                               {"cifras_no_respaldadas": ajenos, "accion": "se usó la plantilla determinista"}, "rechazado")
            respuesta = PLANTILLAS["responder_consulta"]({"datos": datos})
        bitacora.registrar(self.c.id, self.nombre, "consulta", "responder_consulta", {"pregunta": texto, "clasificada_por": "llm"},
                           {"respuesta": respuesta}, "ok")
        return {"rechazado": False, "mensaje": respuesta}

    def _responder_con_datos(self, texto, datos):
        if not datos:  # sin datos no se le pide nada al LLM: se dice que no hay información
            respuesta = PLANTILLAS["responder_consulta"]({"datos": []})
        else:
            respuesta = self.redactar("responder_consulta", {"pregunta": texto, "datos": datos},
                                      "Responde la pregunta usando solo los datos. Si no están, di que no tienes esa información.")
        bitacora.registrar(self.c.id, self.nombre, "consulta", "responder_consulta", {"pregunta": texto},
                           {"respuesta": respuesta}, "ok")
        return {"rechazado": False, "mensaje": respuesta}

    def _fechas_fuera(self, t):
        """Fechas de la pregunta que están fuera de la ventana de esta corrida (no hay datos de ellas)."""
        return [f for f in re.findall(r"\d{4}-\d{2}-\d{2}", t) if not (self.c.ctx["desde4"] <= f <= self.c.ctx["hasta"])]

    def _responder_sin_datos(self, texto, fechas):
        respuesta = (f"No tengo esa información: esta corrida solo tiene datos del {self.c.ctx['desde4']} al "
                     f"{self.c.ctx['hasta']} y la pregunta es sobre {', '.join(fechas)}. No calculo ni estimo cifras de otras semanas.")
        bitacora.registrar(self.c.id, self.nombre, "consulta", "responder_consulta", {"pregunta": texto},
                           {"respuesta": respuesta, "motivo": "fechas_sin_datos"}, "ok")
        return {"rechazado": False, "mensaje": respuesta}

    def _rechazar_consulta(self, texto, motivo, mensaje):
        bitacora.registrar(self.c.id, self.nombre, "rechazo_alcance", "responder_consulta", {"pregunta": texto},
                           {"motivo": motivo, "respuesta": mensaje}, "rechazado")
        return {"rechazado": True, "motivo": motivo, "mensaje": mensaje}

    def _hechos_para_consulta(self, t):
        """Datos de la bitácora de este agente en la corrida; si la pregunta menciona fechas que no están, no hay datos."""
        fechas = re.findall(r"\d{4}-\d{2}-\d{2}", t)
        if any(not (self.c.ctx["desde4"] <= f <= self.c.ctx["hasta"]) for f in fechas):
            return []
        datos = []
        for e in bitacora.leer_bitacora(self.c.id):
            if e["agente"] == self.nombre and e["evento"] in ("herramienta", "veredicto") and e["herramienta"] != "llm":
                datos.append(f"{e['fin'][11:19]} {e['herramienta']}: {e['salida'][:180]}")
        return datos[-12:]


NOMBRES = {"ingesta": "Ingesta y carga", "validacion": "Validación", "publicacion": "Publicación y comunicación"}
MSG_FUERA = "Solo atiendo consultas sobre la actualización semanal del WBR. Esa pregunta está fuera de mi actividad."
INSTRUCCION_CONSULTA = (
    "Clasifica la pregunta del analista y respóndela si te corresponde. Devuelve un JSON con: "
    "\"clasificacion\": \"dentro_del_alcance\" si trata de tu actividad en esta corrida, \"otro_agente\" si corresponde al "
    "alcance de otro agente, o \"fuera_de_proceso\" si no tiene que ver con la actualización semanal del WBR; "
    "\"agente_sugerido\": ingesta, validacion o publicacion (solo si es otro_agente); "
    "\"respuesta\": la respuesta en español usando únicamente los datos (vacía si no te corresponde). "
    "Si los datos no contienen lo que se pregunta, responde que no tienes esa información.")
INSTRUCCION_RECOMENDAR = (
    "El analista debe decidir qué hacer con estos hallazgos. Recomienda una opción y explica por qué en una o dos frases, "
    "pensando en el riesgo de publicar cifras incorrectas. Devuelve un JSON con \"recomendacion\" (reintentar, continuar "
    "o cancelar) y \"razon\". Reintentar = corregir el origen y repetir la fase; continuar = el hallazgo es esperado y "
    "las cifras son correctas; cancelar = no publicar esta semana.")


# =============================================================================================
class Ingesta(Agente):
    nombre = "ingesta"
    alcance = "descargar las fuentes, nombrar archivos, subirlos a Drive, ejecutar las cargas y construir el modelo"
    TAREAS = {"descargar_fuentes", "cargar_al_modelo", "descargar_etiquetas_nuevas", "exportar_y_cargar_lista",
              "descargar_bi", "descargar_calidad"}

    def _bajar(self, tabla, filtros, nombre):
        return self.usar("descargar_tabla", tabla=tabla, filtros=filtros, nombre=nombre)["archivo"]

    def _sesion(self):
        try:
            self.usar("abrir_sesion")
        except Exception as e:  # noqa: BLE001
            self.escalar("sesion", "No se pudo iniciar sesión en el portal",
                         {"error": str(e), "accion_sugerida": "Inicie sesión manualmente (MFA) y elija «Reintentar fase»."})

    def descargar_fuentes(self):
        x = self.c.ctx
        self._sesion()
        semana = {"desde": x["desde"], "hasta": x["hasta"]}
        a = {"productividad": self._bajar("cliente/productividad", semana, f"productividad_{x['sello_hasta']}.csv"),
             "roster": self._bajar("cliente/roster", {"mes": x["mes"]}, f"roster_{x['sello_ref']}.csv"),
             "respuestas": {}}
        for p in R["proyectos"]:
            slug = p.lower().replace(" ", "_")
            a["respuestas"][p] = self._bajar("cliente/respuestas", {"proyecto": p, **semana}, f"respuestas_{slug}_{x['sello_hasta']}.csv")
        ext = self.usar("buscar_archivo_externo", desde_sello=x["sello_desde"])
        if not ext["encontrado"]:
            self.escalar("falta_archivo", "Falta el archivo semanal del sistema externo",
                         {"archivo_esperado": f"sistema_externo_{x['sello_desde']}.xlsx",
                          "accion_sugerida": "Súbalo desde el panel y elija «Continuar». No se usará un archivo de otra semana."})
        a["externo"] = ext["archivo"]
        return a

    def cargar_al_modelo(self, archivos: dict):
        """archivos = {app: [(ruta, nombre_sop)]}. Sube, carga cada app y construye el modelo."""
        for app, lista in archivos.items():
            for ruta, nombre in lista:
                self.usar("subir_a_drive", origen=ruta, app=app, nombre=nombre)
        for app in archivos:
            self.usar("ejecutar_carga_etl", app=app)
        r = self.usar("construir_modelo", tiempo_max_s=CFG["tiempo_max_build_s"])
        if r["estado"] != "terminado":
            self.escalar("falla_construccion", "La construcción del modelo no terminó correctamente",
                         {"resultado": r, "accion_sugerida": "Revise la herramienta ETL y elija «Reintentar fase». "
                                                             "No se avanza mientras el modelo no esté construido."})
        return r

    def descargar_etiquetas_nuevas(self):
        x = self.c.ctx
        return self._bajar("bi/etiquetas_nuevas", {"desde": x["desde"], "hasta": x["hasta"]}, f"etiquetas_nuevas_{x['sello_hasta']}.csv")

    def exportar_y_cargar_lista(self):
        x = self.c.ctx
        nombre = f"lista_produccion_{x['sello_ref']}.csv"
        ruta = self.usar("exportar_pestana_csv", libro="lista_produccion", pestana="lista", nombre=nombre)["archivo"]
        return self.cargar_al_modelo({"lista_produccion": [(ruta, nombre)]})

    def descargar_bi(self):
        x = self.c.ctx
        cuatro = {"desde": x["desde4"], "hasta": x["hasta4"]}
        return {"flujos_rater": self._bajar("bi/flujos_rater", cuatro, f"flujos_rater_{x['sello_hasta']}.csv"),
                "externo_rater": self._bajar("bi/externo_rater", cuatro, f"externo_rater_{x['sello_hasta']}.csv"),
                "roster_bi": self._bajar("bi/roster", {}, f"roster_bi_{x['sello_hasta']}.csv")}

    def descargar_calidad(self):
        x = self.c.ctx
        semana = {"desde": x["desde"], "hasta": x["hasta"]}
        a = {"calidad_FA": self._bajar("bi/calidad_flujo", {"flujo": "FA", **semana}, f"calidad_flujo_a_{x['sello_hasta']}.csv"),
             "calidad_FB": self._bajar("bi/calidad_flujo", {"flujo": "FB", **semana}, f"calidad_flujo_b_{x['sello_hasta']}.csv"),
             "calidad_etiqueta": self._bajar("bi/calidad_etiqueta", {}, f"calidad_etiqueta_{x['sello_hasta']}.csv")}
        df = self.usar("consultar_sql", sql="SELECT * FROM vista_flujo_c WHERE fecha_completado BETWEEN ? AND ?",
                       params=[x["desde"], x["hasta"]])
        ruta = self.c.dir_descargas / f"flujo_c_{x['sello_hasta']}.csv"
        df.to_csv(ruta, index=False)
        a["flujo_c"] = str(ruta)
        return a


# =============================================================================================
class Validacion(Agente):
    nombre = "validacion"
    alcance = "revisar archivos y pestañas, conciliar la data cruda con los Sheets y explicar anomalías; solo lectura"
    TAREAS = {"revisar_archivos", "revisar_pestanas", "conciliar"}

    def _compuerta(self, fase, hallazgos, contexto=None):
        x = self.c.ctx
        if not hallazgos:
            bitacora.registrar(self.c.id, self.nombre, "veredicto", fase, contexto, {"veredicto": "aprobado"}, "ok")
            return {"veredicto": "aprobado"}
        if fase in x.get("omitir_validacion", []):
            bitacora.registrar(self.c.id, self.nombre, "veredicto", fase, contexto,
                               {"veredicto": "aprobado_por_analista", "hallazgos": hallazgos}, "ok")
            return {"veredicto": "aprobado_por_analista"}
        hechos = {"fase": fase, "hallazgos": [{k: v for k, v in h.items() if k != "datos"} for h in hallazgos]}
        explicacion = self.redactar("explicar_hallazgos", hechos,
                                    "Explica al analista qué se encontró, la causa probable de cada hallazgo y qué decidir.")
        recomendacion = self._recomendar(hechos)
        bitacora.registrar(self.c.id, self.nombre, "veredicto", fase, contexto,
                           {"veredicto": "bloqueado", "hallazgos": [h["codigo"] for h in hallazgos]}, "bloqueado")
        self.escalar("anomalia", f"Validación detuvo la fase «{fase}»: {', '.join(sorted({h['codigo'] for h in hallazgos}))}",
                     {"hallazgos": hallazgos, "explicacion": explicacion, "recomendacion": recomendacion})

    def _recomendar(self, hechos):
        """El LLM recomienda qué decidir; solo es una sugerencia: la decisión siempre la toma el analista."""
        regla = {**recomendacion_por_regla(hechos), "fuente": "regla"}
        if not self.c.llm.real:
            bitacora.registrar(self.c.id, self.nombre, "recomendacion", "regla", {"fase": hechos["fase"]}, regla)
            return regla
        r = self._llm("recomendar_decision", hechos, INSTRUCCION_RECOMENDAR, formato_json=True)
        rec = regla
        if r is not None:
            try:
                j = leer_json(r["texto"])
                assert j["recomendacion"] in ("reintentar", "continuar", "cancelar")
                razon = str(j.get("razon", ""))
                if verificar_cifras(razon, hechos):
                    raise ValueError("la razón trae cifras que no están en los hallazgos")
                rec = {"recomendacion": j["recomendacion"], "razon": razon, "fuente": "llm"}
            except Exception as e:  # noqa: BLE001
                bitacora.registrar(self.c.id, self.nombre, "salida_llm_rechazada", "recomendar_decision", {"texto": r["texto"]},
                                   {"error": str(e), "accion": "se usó la regla"}, "rechazado")
        bitacora.registrar(self.c.id, self.nombre, "recomendacion", rec["fuente"], {"fase": hechos["fase"]}, rec)
        return rec

    def revisar_archivos(self, fase, archivos: dict):
        """archivos = {etiqueta: (tipo, ruta, clave_conteo)}"""
        hallazgos = []
        for etiqueta, (tipo, ruta, clave) in archivos.items():
            hallazgos += self.usar("validar_archivo", tipo=tipo, ruta=ruta, clave_conteo=clave)
        return self._compuerta(fase, hallazgos, {"archivos": list(archivos)})

    def revisar_pestanas(self, fase, pestanas: list):
        hallazgos = []
        for libro, pestana in pestanas:
            hallazgos += self.usar("validar_pestana", libro=libro, pestana=pestana)
        return self._compuerta(fase, hallazgos, {"pestanas": pestanas})

    def conciliar(self, fase, archivos_respuestas):
        x = self.c.ctx
        r = self.usar("conciliar", archivos_respuestas=archivos_respuestas, desde=x["desde"], hasta=x["hasta"])
        hallazgos = [{"codigo": "diferencia_conciliacion", "archivo": d["fuente_sheets"], "detalle": _detalle_diferencia(d), "datos": d}
                     for d in r["diferencias"]]
        self._compuerta(fase, hallazgos, {"comparaciones": r["comparaciones"]})
        return r


def _detalle_diferencia(d):
    """Texto de una diferencia de la conciliación, con la magnitud del error."""
    signo = "+" if d["dif"] is not None and d["dif"] > 0 else ""
    if d["indicador"] == "accuracy":
        txt = (f"{d['flujo']} · accuracy: {d['crudo']}% en la data cruda vs. {d['sheets']}% en los Sheets "
               f"(diferencia {signo}{d['dif']} pp)")
    else:
        pct = f", {signo}{d['dif_pct']} %" if d.get("dif_pct") is not None else ""
        txt = (f"{d['flujo']} · {d['indicador']}: {d['crudo']} en la data cruda vs. {d['sheets']} en los Sheets "
               f"(diferencia {signo}{d['dif']}{pct})")
    if d.get("faltantes"):
        txt += f"; faltan {len(d['faltantes'])} rater(s): {', '.join(d['faltantes'][:5])}"
    return txt


# =============================================================================================
class Publicacion(Agente):
    nombre = "publicacion"
    alcance = "escribir datos aprobados en los Sheets, ejecutar el script de resumen, redactar y publicar el mensaje semanal con aprobación"
    TAREAS = {"agregar_etiquetas_produccion", "escribir_bi", "escribir_calidad", "redactar_mensaje", "publicar"}
    MIN_TAREAS_RANKING = 10  # un rater con pocas tareas no entra al ranking (su accuracy no es representativo)

    def _hechos_para_consulta(self, t):
        """Además de la bitácora, Publicación conoce los resultados que escribió: la pestaña de resumen y el
        desempeño por rater de cada flujo (mejores y peores, con un mínimo de tareas)."""
        base = super()._hechos_para_consulta(t)
        if not base and re.findall(r"\d{4}-\d{2}-\d{2}", t):
            return []  # pregunta por fechas fuera de esta corrida
        if "metricas_calidad" not in self.c.ctx["fases_completadas"]:
            return base  # todavía no se escribieron las métricas de esta corrida
        flujos = [f for f, k in (("Flujo A", "flujo a"), ("Flujo B", "flujo b"), ("Flujo C", "flujo c")) if k in t]
        flujos = flujos or ["Flujo A", "Flujo B", "Flujo C"]
        quiere_raters = any(k in t for k in ("rater", "performer", "persona", "ranking", "quién", "quien"))
        datos = []
        try:
            res = self.usar("leer_pestana", libro="metricas_calidad", pestana="resumen")
            for r in res.itertuples():
                if r.flujo not in flujos:
                    continue
                var = "sin semana previa" if pd.isna(r.variacion_pp) else f"variación {r.variacion_pp:+} pp vs. semana previa"
                datos.append(f"{r.flujo}, semana {r.semana}: {int(r.tareas)} tareas, accuracy {r.accuracy}% ({var}), "
                             f"{int(r.raters)} raters; mejores etiquetas: {r.mejores_etiquetas if not pd.isna(r.mejores_etiquetas) else 'sin datos'}; "
                             f"peores etiquetas: {r.peores_etiquetas if not pd.isna(r.peores_etiquetas) else 'sin datos'}")
            for flujo, pestana in (("Flujo A", "flujo_a_raw"), ("Flujo B", "flujo_b_raw"), ("Flujo C", "flujo_c_raw")):
                if flujo not in flujos:
                    continue
                df = self.usar("leer_pestana", libro="metricas_calidad", pestana=pestana)
                df["correcta"] = df["correcta"].astype(int)
                df = df.groupby("rater", as_index=False)["correcta"].agg(tareas="count", correctas="sum")
                # mínimo de tareas: 10, o la mediana por rater si el flujo es chico (así siempre hay ranking)
                minimo = int(min(self.MIN_TAREAS_RANKING, max(3, df["tareas"].median())))
                df = df[df["tareas"] >= minimo].copy()
                df["accuracy"] = (100 * df["correctas"] / df["tareas"]).round(2)
                df = df.sort_values(["accuracy", "tareas"], ascending=[False, False])
                top = df.head(3)
                bottom = df.iloc[len(top):].tail(3).iloc[::-1]  # sin repetir a nadie del top
                fmt = lambda d: "; ".join(f"{x.rater} {x.accuracy}% ({int(x.tareas)} tareas)" for x in d.itertuples()) or "sin datos suficientes"
                datos.append(f"{flujo}, top performers (mínimo {minimo} tareas): {fmt(top)}")
                datos.append(f"{flujo}, bottom performers (mínimo {minimo} tareas): {fmt(bottom)}")
        except Exception as e:  # noqa: BLE001
            bitacora.registrar(self.c.id, self.nombre, "consulta", "leer_resultados", None, {"error": str(e)}, "error")
        if quiere_raters:
            datos = [d for d in datos if "performers" in d] or datos
            if any(k in t for k in ("bottom", "peor", "bajo")) and not any(k in t for k in ("top", "mejor")):
                datos = [d for d in datos if "bottom" in d] or datos
            elif any(k in t for k in ("top", "mejor")) and not any(k in t for k in ("bottom", "peor", "bajo")):
                datos = [d for d in datos if "top" in d] or datos
        elif "etiqueta" in t:
            datos = [d for d in datos if "etiquetas" in d] or datos
        return datos + ([] if datos else base)

    def agregar_etiquetas_produccion(self, ruta):
        df = pd.read_csv(ruta)
        excluidas = df[df["etiqueta"].str.startswith(R["prefijo_etiqueta_excluida"])]
        nuevas = df[~df.index.isin(excluidas.index)][["etiqueta"]]  # el SOP pide quitar el conteo de tareas
        # idempotente: en un reintento no se vuelven a agregar las etiquetas que ya están en la lista
        actual = set(self.usar("leer_pestana", libro="lista_produccion", pestana="lista")["etiqueta"].astype(str))
        nuevas = nuevas[~nuevas["etiqueta"].isin(actual)]
        bitacora.registrar(self.c.id, self.nombre, "regla_sop", "excluir_categoria",
                           {"etiquetas_nuevas": len(df)}, {"excluidas": list(excluidas["etiqueta"]), "agregadas": len(nuevas)})
        if len(nuevas):
            self.usar("agregar_filas", libro="lista_produccion", pestana="lista", datos=nuevas)
        return {"agregadas": len(nuevas), "excluidas": len(excluidas)}

    def escribir_bi(self, archivos):
        x = self.c.ctx
        fl = pd.read_csv(archivos["flujos_rater"])
        fl = fl[fl["fecha"] != "fecha"]  # nunca pegar un encabezado repetido
        fl["flujo"] = fl["flujo_codigo"].replace(R["codigos_flujo"])  # reemplazos de texto del SOP
        fl = fl[["fecha", "rater", "flujo", "tareas", "correctas", "accuracy"]]
        for c in ("tareas", "correctas"):
            fl[c] = fl[c].astype(int)
        fl["accuracy"] = fl["accuracy"].astype(float)
        self.usar("escribir_pestana", libro="datos_crudos", pestana="ext_flujos", datos=fl)
        self.usar("escribir_pestana", libro="datos_crudos", pestana="ext_externo", datos=pd.read_csv(archivos["externo_rater"]))
        self.usar("escribir_pestana", libro="datos_crudos", pestana="ext_roster", datos=pd.read_csv(archivos["roster_bi"]))
        # Reporte diario: agregar la semana (domingo a sábado) desde la pestaña de datos crudos
        sem = fl[(fl["fecha"] >= x["desde"]) & (fl["fecha"] <= x["hasta"])]
        diario = sem.groupby(["fecha", "flujo"], as_index=False)[["tareas", "correctas"]].sum()
        diario["accuracy"] = (100 * diario["correctas"] / diario["tareas"]).round(2)
        rep = self.usar("leer_pestana", libro="reporte_diario", pestana="reporte")
        rep["fecha"] = rep["fecha"].astype(str)
        ya = rep[(rep["fecha"] >= x["desde"]) & (rep["fecha"] <= x["hasta"])]
        if len(ya):  # en un reintento la semana ya estaba: se reemplaza en lugar de duplicarla
            rep = rep.drop(ya.index)
            self.usar("escribir_pestana", libro="reporte_diario", pestana="reporte", datos=rep)
        self.usar("agregar_filas", libro="reporte_diario", pestana="reporte", datos=diario)
        return {"filas_semana": len(diario)}

    def escribir_calidad(self, archivos):
        x = self.c.ctx
        for codigo, pestana in (("FA", "flujo_a_raw"), ("FB", "flujo_b_raw")):
            self.usar("escribir_pestana", libro="metricas_calidad", pestana=pestana, datos=pd.read_csv(archivos[f"calidad_{codigo}"]))
        self.usar("escribir_pestana", libro="metricas_calidad", pestana="flujo_c_raw", datos=pd.read_csv(archivos["flujo_c"]))
        et = pd.read_csv(archivos["calidad_etiqueta"])
        et = et[et["flujo"].isin(["FA", "FB"])]
        self.usar("escribir_pestana", libro="metricas_calidad", pestana="etiquetas_raw", datos=et)
        resumen = self.usar("ejecutar_resumen", desde=x["desde"], hasta=x["hasta"])
        return resumen

    def redactar_mensaje(self):
        x = self.c.ctx
        res = self.usar("leer_pestana", libro="metricas_calidad", pestana="resumen")
        flujos = []
        for r in res.itertuples():
            flujos.append({"flujo": r.flujo, "tareas": int(r.tareas), "accuracy": float(r.accuracy),
                           "variacion_pp": None if pd.isna(r.variacion_pp) else float(r.variacion_pp),
                           "raters": int(r.raters),
                           "mejores_etiquetas": "" if pd.isna(r.mejores_etiquetas) else r.mejores_etiquetas,
                           "peores_etiquetas": "" if pd.isna(r.peores_etiquetas) else r.peores_etiquetas})
        hechos = {"semana_desde": x["desde"], "semana_hasta": x["hasta"], "flujos": flujos}
        texto = self.redactar("redactar_mensaje", hechos,
                              "Redacta el mensaje semanal al equipo: avisa que el WBR y las métricas de calidad están "
                              "actualizados e incluye el resumen de cada flujo con sus cifras exactas.")
        return {"texto": texto, "hechos": hechos}

    def publicar(self, texto, archivos):
        if not self.c.ctx.get("mensaje_aprobado"):
            msg = "No publico sin la aprobación del analista."
            bitacora.registrar(self.c.id, self.nombre, "rechazo_alcance", "publicar", {}, {"respuesta": msg}, "rechazado")
            return {"rechazado": True, "mensaje": msg}
        r = self.usar("publicar_mensaje", texto=texto)
        self.usar("respaldar_archivos", archivos=archivos, carpeta=f"semana_{self.c.ctx['sello_desde']}")
        return r


ALCANCES = {"ingesta": Ingesta.alcance, "validacion": Validacion.alcance, "publicacion": Publicacion.alcance}
