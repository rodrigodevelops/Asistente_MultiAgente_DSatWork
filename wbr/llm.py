"""Capa del modelo de lenguaje, independiente del proveedor.

El LLM hace cuatro cosas: explicar hallazgos, recomendar al analista qué decidir ante una
anomalía, entender y responder consultas libres, y redactar el mensaje semanal. Nunca calcula cifras
ni ejecuta acciones:
recibe un resumen ya calculado por Python ("hechos") y su salida pasa por
`verificar_cifras`, que rechaza cualquier número que no exista en esos hechos.

Proveedores (config.json -> llm.proveedor):
  simulado : plantillas deterministas, sin costo (desarrollo y pruebas)
  gemini   : Google Gemini API  (variable GEMINI_API_KEY)
  claude   : Anthropic API      (variable ANTHROPIC_API_KEY)
  openai   : OpenAI API         (variable OPENAI_API_KEY)
"""
import json
import os
import re

import requests

from wbr.config import CFG

MODELOS_POR_DEFECTO = {"gemini": "gemini-3.1-flash-lite", "claude": "claude-haiku-5-5", "openai": "gpt-5-nano"}
# USD por millón de tokens (entrada, salida), para estimar el costo de cada corrida en la bitácora
PRECIOS = {"claude-haiku-5-5": (0.10, 0.50), "gpt-5-nano": (0.05, 0.40), "gemini-3.1-flash-lite": (0.0, 0.0), "simulado": (0.0, 0.0)}

SISTEMA_BASE = (
    "Eres {agente}, un agente de un sistema que actualiza el reporte semanal (WBR) de un equipo de calidad. "
    "Tu alcance: {alcance}. Responde en español, breve y claro. "
    "Usa únicamente los datos del bloque HECHOS. No inventes cifras, fechas ni nombres: "
    "si un dato no está en HECHOS, di que no tienes esa información. No incluyas cálculos propios."
)


def _tokens(texto):
    return max(1, len(texto) // 4)


class LLMNoDisponible(Exception):
    """El proveedor no respondió (sin clave, sin internet, cuota agotada). El agente usa su respaldo determinista."""


def leer_json(texto: str) -> dict:
    """Extrae el primer objeto JSON de la respuesta del modelo (tolera ```json ... ``` alrededor)."""
    m = re.search(r"\{.*\}", texto, re.DOTALL)
    if not m:
        raise ValueError("La respuesta del modelo no contiene JSON")
    return json.loads(m.group(0))


class LLM:
    def __init__(self, proveedor=None, modelo=None):
        self.proveedor = proveedor or CFG["llm"]["proveedor"]
        if self.proveedor == "simulado":
            self.modelo = "simulado"
        else:
            self.modelo = modelo or CFG["llm"].get("modelo") or MODELOS_POR_DEFECTO.get(self.proveedor)

    @property
    def real(self) -> bool:
        return self.proveedor != "simulado"

    def generar(self, tarea: str, hechos: dict, agente: str, alcance: str, instruccion: str, formato_json=False) -> dict:
        sistema = SISTEMA_BASE.format(agente=agente, alcance=alcance)
        if formato_json:
            sistema += " Responde SOLO con un objeto JSON válido, sin texto adicional."
        usuario = f"TAREA: {instruccion}\n\nHECHOS:\n{json.dumps(hechos, ensure_ascii=False, default=str, indent=1)}"
        if self.proveedor == "simulado":
            texto = PLANTILLAS[tarea](hechos)
            tin, tout = _tokens(sistema + usuario), _tokens(texto)
        else:
            try:
                if self.proveedor == "claude":
                    texto, tin, tout = self._claude(sistema, usuario)
                elif self.proveedor == "openai":
                    texto, tin, tout = self._openai(sistema, usuario)
                elif self.proveedor == "gemini":
                    texto, tin, tout = self._gemini(sistema, usuario, formato_json)
                else:
                    raise ValueError(f"Proveedor de LLM desconocido: {self.proveedor}")
            except Exception as e:  # noqa: BLE001
                raise LLMNoDisponible(f"{self.proveedor}/{self.modelo}: {type(e).__name__}: {str(e)[:300]}") from e
        pin, pout = PRECIOS.get(self.modelo, (0, 0))
        return {"texto": texto.strip(), "proveedor": self.proveedor, "modelo": self.modelo,
                "tokens_entrada": tin, "tokens_salida": tout, "costo_usd": round((tin * pin + tout * pout) / 1e6, 6),
                "prompt": usuario}

    def _claude(self, sistema, usuario):
        from anthropic import Anthropic
        r = Anthropic().messages.create(model=self.modelo, max_tokens=900, system=sistema,
                                        messages=[{"role": "user", "content": usuario}])
        return r.content[0].text, r.usage.input_tokens, r.usage.output_tokens

    def _openai(self, sistema, usuario):
        from openai import OpenAI
        r = OpenAI().chat.completions.create(model=self.modelo, messages=[
            {"role": "system", "content": sistema}, {"role": "user", "content": usuario}])
        return r.choices[0].message.content, r.usage.prompt_tokens, r.usage.completion_tokens

    def _gemini(self, sistema, usuario, formato_json=False):
        clave = os.environ.get("GEMINI_API_KEY")
        if not clave:
            raise RuntimeError("No se encontró GEMINI_API_KEY (defínala en el archivo .env)")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.modelo}:generateContent"
        cuerpo = {"systemInstruction": {"parts": [{"text": sistema}]},
                  "contents": [{"role": "user", "parts": [{"text": usuario}]}],
                  "generationConfig": {"temperature": 0.2}}
        if formato_json:
            cuerpo["generationConfig"]["responseMimeType"] = "application/json"
        # la clave va en el encabezado, no en la URL, para que no quede en registros
        r = requests.post(url, headers={"x-goog-api-key": clave}, timeout=60, json=cuerpo)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
        j = r.json()
        u = j.get("usageMetadata", {})
        partes = j["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in partes), u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0)


def listar_modelos_gemini() -> list[str]:
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                     headers={"x-goog-api-key": os.environ.get("GEMINI_API_KEY", "")}, timeout=30)
    r.raise_for_status()
    return [m["name"].split("/", 1)[1] for m in r.json().get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", [])]


# ---------------------------------------------------------------- verificación de cifras
NUM = re.compile(r"(?<![\w.])-?\d+(?:[.,]\d+)*(?![\w])")


def _numeros_en(obj, acc):
    if isinstance(obj, dict):
        for v in obj.values():
            _numeros_en(v, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _numeros_en(v, acc)
    elif isinstance(obj, bool):
        pass
    elif isinstance(obj, (int, float)):
        acc.add(round(float(obj), 2))
    elif isinstance(obj, str):
        for m in NUM.findall(obj):
            n = _a_numero(m)
            if n is not None:
                acc.add(round(n, 2))
    return acc


def _a_numero(t):
    t = t.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", t) else t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def verificar_cifras(texto: str, hechos: dict) -> list[str]:
    """Devuelve los números del texto que NO aparecen en los hechos (lista vacía = texto válido).
    Se permiten enteros de 0 a 10 (enumeraciones y conteos pequeños) y los componentes de fechas."""
    permitidos = _numeros_en(hechos, set())
    for v in list(permitidos):
        permitidos.add(abs(v))
    texto_sin_fechas = re.sub(r"\d{4}-\d{2}-\d{2}", lambda m: "" if m.group(0) in json.dumps(hechos, default=str) else m.group(0), texto)
    ajenos = []
    for m in NUM.findall(texto_sin_fechas):
        n = _a_numero(m)
        if n is None or (n.is_integer() and 0 <= n <= 10):
            continue
        if not any(abs(n - p) < 0.006 for p in permitidos):
            ajenos.append(m)
    # fechas ISO que no estén en los hechos también son ajenas
    ajenos += [f for f in re.findall(r"\d{4}-\d{2}-\d{2}", texto) if f not in json.dumps(hechos, default=str)]
    return ajenos


# ---------------------------------------------------------------- plantillas del modo simulado
CAUSAS = {
    "archivo_vacio": "la descarga terminó antes de tiempo o el filtro no devolvió datos",
    "encabezado_duplicado": "la exportación incluyó el encabezado dos veces; al pegarlo se mezclaría con los datos",
    "columnas": "la tabla del dashboard cambió de columnas o se exportó una vista distinta",
    "fechas_fuera_de_rango": "el filtro de fechas no se aplicó de domingo a sábado",
    "dias_faltantes": "la construcción del modelo no terminó o no incluyó todos los días",
    "conteo_atipico": "la exportación salió incompleta (se cortó) o se descargó un filtro distinto",
    "codigo_desconocido": "apareció un código de flujo nuevo que no está en la tabla de reemplazos",
    "etiqueta_excluida_en_lista": "se agregó a la lista de producción una etiqueta de la categoría que debe excluirse",
    "reemplazo_pendiente": "quedaron códigos de flujo sin reemplazar por su nombre",
    "tarea_duplicada": "la fuente entregó la misma tarea más de una vez; inflaría el conteo de tareas y movería el accuracy",
    "etiqueta_duplicada": "la etiqueta se agregó dos veces a la lista de producción",
    "semana_duplicada": "la semana ya estaba en el reporte diario y se agregaría dos veces",
    "diferencia_conciliacion": "lo pegado en los Sheets no coincide con la data cruda (pegado incompleto o modelo desactualizado)",
    "falla_construccion": "la herramienta ETL reportó un error al construir el modelo",
    "sesion": "la sesión del portal expiró y requiere volver a autenticarse",
}


def _p_explicar(h):
    lineas = [f"Detuve el proceso en la fase «{h.get('fase', '')}» porque encontré {len(h['hallazgos'])} problema(s):"]
    vistas = set()
    for x in h["hallazgos"]:
        lineas.append(f"- {x['archivo']}: {x['detalle']}.")
        if x["codigo"] not in vistas:  # la causa probable se explica una vez por tipo de hallazgo
            lineas[-1] += f" Causa probable: {CAUSAS.get(x['codigo'], 'revisar manualmente')}."
            vistas.add(x["codigo"])
    lineas.append("No se publicó nada. Corrija el origen y elija «Reintentar fase», o «Continuar» si el cambio es esperado.")
    return "\n".join(lineas)


def _p_mensaje(h):
    lineas = [f"Hola equipo, los datos del WBR ya están actualizados para la semana del {h['semana_desde']} al {h['semana_hasta']}. "
              "Usé las etiquetas que trabajaron los raters de producción durante la semana; si quieren confirmar si una etiqueta "
              "fue incluida, me avisan. El archivo de métricas de calidad también está actualizado.", "",
              "Resumen por flujo:"]
    for f in h["flujos"]:
        var = "" if f["variacion_pp"] is None else f" ({'+' if f['variacion_pp'] >= 0 else ''}{f['variacion_pp']} pp vs. semana previa)"
        lineas.append(f"- {f['flujo']}: {f['tareas']} tareas, accuracy {f['accuracy']}%{var}, {f['raters']} raters. "
                      f"Mejores etiquetas: {f['mejores_etiquetas'] or 'sin datos suficientes'}. "
                      f"Por revisar: {f['peores_etiquetas'] or 'sin datos suficientes'}.")
    return "\n".join(lineas)


def _p_consulta(h):
    if not h.get("datos"):
        return "No tengo esa información en los datos de esta corrida. Puedo responder sobre lo que registré en la bitácora."
    return "Esto es lo que registré en esta corrida:\n" + "\n".join(f"- {d}" for d in h["datos"])


# Regla de respaldo para la recomendación (la usa el modo simulado o si el LLM no responde)
REINTENTAR = {"archivo_vacio", "encabezado_duplicado", "columnas", "fechas_fuera_de_rango", "dias_faltantes", "conteo_atipico",
              "etiqueta_excluida_en_lista", "etiqueta_duplicada", "reemplazo_pendiente", "semana_duplicada", "diferencia_conciliacion",
              "tarea_duplicada"}


def recomendacion_por_regla(h):
    codigos = sorted({x["codigo"] for x in h["hallazgos"]})
    if any(c in REINTENTAR for c in codigos):
        return {"recomendacion": "reintentar",
                "razon": "Los hallazgos indican datos incompletos o mal exportados; conviene corregir el origen y repetir la fase "
                         "antes de publicar."}
    return {"recomendacion": "continuar", "razon": "Los hallazgos no afectan las cifras publicadas; puede continuar si los reconoce."}


def _p_recomendar(h):
    return json.dumps(recomendacion_por_regla(h), ensure_ascii=False)


PLANTILLAS = {"explicar_hallazgos": _p_explicar, "redactar_mensaje": _p_mensaje, "responder_consulta": _p_consulta,
              "recomendar_decision": _p_recomendar, "clasificar_consulta": lambda h: ""}
