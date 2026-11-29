"""Panel web del analista (Streamlit).

Permite iniciar la corrida semanal, subir el archivo del sistema externo, resolver
escalamientos (anomalías, errores), editar y aprobar el mensaje, consultar a los
agentes y revisar la bitácora.   Ejecutar:  streamlit run panel/app.py
"""
import json
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wbr import bitacora, config  # noqa: E402
from wbr.conectores.hojas import LIBROS, PESTANAS, hojas  # noqa: E402
from wbr.orquestador import FASES  # noqa: E402

st.set_page_config(page_title="Asistente WBR", page_icon="📊", layout="wide")

NOMBRE_FASE = {"carga_fuentes": "1. Carga de fuentes", "lista_produccion": "2. Lista de producción",
               "extraccion_bi": "3. Extracción BI", "metricas_calidad": "4. Métricas de calidad",
               "conciliacion_y_mensaje": "5. Conciliación y mensaje"}
NOMBRE_AGENTE = {"ingesta": "Ingesta y carga", "validacion": "Validación", "publicacion": "Publicación y comunicación",
                 "orquestador": "Orquestador", "analista": "Analista"}


def cli(*args):
    # UTF-8 explícito: en Windows la consola usa otra codificación y las tildes rompen la lectura del resultado
    entorno = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    r = subprocess.run([sys.executable, "-m", "wbr.cli", *args], cwd=config.RAIZ, capture_output=True, text=True,
                       encoding="utf-8", env=entorno)
    if r.returncode != 0:
        st.error(r.stderr[-1500:])
        return {}
    return json.loads(r.stdout.strip().splitlines()[-1])


def corridas():
    con = bitacora.conectar()
    df = pd.read_sql_query("SELECT id, fecha_ref, estado, fase, inicio, fin FROM corridas ORDER BY id DESC", con)
    con.close()
    return df


def proximo_lunes():
    hoy = date.today()
    return hoy - timedelta(days=hoy.weekday())


# ------------------------------------------------------------------ barra lateral
with st.sidebar:
    st.title("📊 Asistente WBR")
    st.caption("Sistema multiagente · Data Science at Work")
    try:
        requests.get(config.CFG["portal_url"] + "/login", timeout=2)
        st.success("Réplica de sistemas: en línea")
    except requests.RequestException:
        st.error("Réplica de sistemas apagada. Ejecute: python -m replica.app")
    from wbr.llm import LLM
    _llm = LLM()
    st.write(f"**LLM:** {_llm.proveedor} · {_llm.modelo}")
    if _llm.proveedor == "gemini" and not os.environ.get("GEMINI_API_KEY"):
        st.warning("No se encontró GEMINI_API_KEY en el archivo .env: se usará el respaldo determinista.")
    st.write(f"**Sheets:** {config.CFG['hojas']['backend']} · **Chat:** {config.CFG['chat']['backend']}")
    st.divider()
    st.subheader("Nueva corrida")
    fecha = st.date_input("Fecha de la corrida (lunes)", proximo_lunes())
    if st.button("▶ Iniciar corrida", type="primary", use_container_width=True):
        with st.spinner("Los agentes están trabajando…"):
            r = cli("nueva", "--fecha", fecha.isoformat(), "--nota", "panel")
        st.session_state["corrida"] = r.get("corrida")
        st.rerun()

tab_corrida, tab_bitacora, tab_consulta, tab_sheets, tab_metricas = st.tabs(
    ["Corrida", "Bitácora", "Consultar a un agente", "Sheets", "Métricas"])

df_c = corridas()

# ------------------------------------------------------------------ corrida
with tab_corrida:
    if df_c.empty:
        st.info("Todavía no hay corridas. Inicie una desde la barra lateral.")
    else:
        ids = df_c["id"].tolist()
        actual = st.session_state.get("corrida") or ids[0]
        cid = st.selectbox("Corrida", ids, index=ids.index(actual) if actual in ids else 0,
                           format_func=lambda i: f"#{i} · lunes {df_c.set_index('id').loc[i, 'fecha_ref']} · "
                                                 f"{df_c.set_index('id').loc[i, 'estado']}")
        st.session_state["corrida"] = cid
        c = bitacora.leer_corrida(cid)
        x = c["contexto"]
        a, b, d = st.columns(3)
        a.metric("Estado", c["estado"].replace("_", " "))
        b.markdown(f"**Semana (dom–sáb)**  \n{x['desde']} → {x['hasta']}")
        d.markdown(f"**Ventana de 4 semanas**  \n{x['desde4']} → {x['hasta4']}")
        cols = st.columns(len(FASES))
        for col, f in zip(cols, FASES):
            icono = "✅" if f in x["fases_completadas"] else ("⏸️" if f == c["fase"] and c["estado"] == "esperando_humano" else
                                                            ("⏳" if f == c["fase"] else "⚪"))
            col.write(f"{icono} {NOMBRE_FASE[f]}")

        pend = bitacora.escalamientos(cid, "pendiente")
        for e in pend:
            det = json.loads(e["detalle"]) if e["detalle"].startswith("{") else {"texto": e["detalle"]}
            st.divider()
            st.subheader(f"🙋 Se necesita su decisión · {NOMBRE_AGENTE.get(e['agente'], e['agente'])}")
            st.write(f"**{e['motivo']}**")
            if e["tipo"] == "falta_archivo":
                st.warning(det.get("accion_sugerida", ""))
                arch = st.file_uploader(f"Archivo esperado: {det.get('archivo_esperado')}", type=["xlsx"])
                if arch and st.button("Subir y continuar", type="primary"):
                    (config.ENTRADA_MANUAL / det["archivo_esperado"]).write_bytes(arch.getvalue())
                    with st.spinner("Continuando…"):
                        cli("decidir", "--escalamiento", str(e["id"]), "--decision", "continuar", "--nota", "archivo subido desde el panel")
                    st.rerun()
            elif e["tipo"] == "aprobacion_mensaje":
                texto = st.text_area("Borrador del mensaje (puede editarlo antes de aprobar)", det.get("borrador", ""), height=260)
                c1, c2, c3 = st.columns(3)
                if c1.button("✅ Aprobar y publicar", type="primary"):
                    with st.spinner("Publicando…"):
                        cli("decidir", "--escalamiento", str(e["id"]), "--decision", "aprobar", "--texto", texto)
                    st.rerun()
                if c2.button("↩ Rechazar y volver a redactar"):
                    cli("decidir", "--escalamiento", str(e["id"]), "--decision", "rechazar"); st.rerun()
                if c3.button("✖ Cancelar corrida"):
                    cli("decidir", "--escalamiento", str(e["id"]), "--decision", "cancelar"); st.rerun()
            else:
                if det.get("explicacion"):
                    st.info(det["explicacion"])
                rec = det.get("recomendacion")
                if rec:
                    origen = "el agente (LLM)" if rec.get("fuente") == "llm" else "la regla de respaldo"
                    st.success(f"**Recomendación de Validación: {rec['recomendacion'].capitalize()}** "
                               f"(sugerida por {origen}). {rec.get('razon', '')}  \nLa decisión es suya.")
                if det.get("hallazgos"):
                    hz = pd.DataFrame(det["hallazgos"])
                    difs = [x["datos"] for x in det["hallazgos"] if x["codigo"] == "diferencia_conciliacion"]
                    if difs:
                        st.write("**Diferencias entre la data cruda y los Sheets**")
                        tabla_d = pd.DataFrame([{"Flujo": d["flujo"], "Indicador": d["indicador"], "Dónde": d["fuente_sheets"],
                                                 "Data cruda": d["crudo"], "Sheets": d["sheets"],
                                                 "Diferencia": f"{d['dif']:+g} {d.get('unidad', '')}".strip(),
                                                 "Dif. %": "" if d.get("dif_pct") is None else f"{d['dif_pct']:+g} %",
                                                 "Faltan": ", ".join(d.get("faltantes", []))} for d in difs])
                        st.dataframe(tabla_d, use_container_width=True, hide_index=True)
                    otros_h = hz[hz["codigo"] != "diferencia_conciliacion"]
                    if len(otros_h):
                        st.dataframe(otros_h[["codigo", "archivo", "detalle"]], use_container_width=True, hide_index=True)
                if det.get("error"):
                    st.error(det["error"])
                if det.get("accion_sugerida"):
                    st.warning(det["accion_sugerida"])
                nota = st.text_input("Nota para la bitácora (opcional)", key=f"nota{e['id']}")
                c1, c2, c3 = st.columns(3)
                if c1.button("🔁 Reintentar fase (ya corregí el origen)", type="primary"):
                    with st.spinner("Reintentando…"):
                        cli("decidir", "--escalamiento", str(e["id"]), "--decision", "reintentar", "--nota", nota)
                    st.rerun()
                if e["tipo"] == "anomalia" and c2.button("➡ Continuar (el hallazgo es esperado)"):
                    with st.spinner("Continuando…"):
                        cli("decidir", "--escalamiento", str(e["id"]), "--decision", "continuar", "--nota", nota or "aceptado por el analista")
                    st.rerun()
                if c3.button("✖ Cancelar corrida"):
                    cli("decidir", "--escalamiento", str(e["id"]), "--decision", "cancelar", "--nota", nota); st.rerun()
        if c["estado"] == "completada":
            st.success("Corrida completada: Sheets actualizados, mensaje publicado y archivos respaldados.")
            if x.get("mensaje_aprobado"):
                with st.expander("Mensaje publicado"):
                    st.text(x["mensaje_aprobado"])

# ------------------------------------------------------------------ bitácora
with tab_bitacora:
    if not df_c.empty:
        cid_b = st.selectbox("Corrida ", df_c["id"].tolist(), key="cid_b")
        b = pd.DataFrame(bitacora.leer_bitacora(cid_b))
        f1, f2 = st.columns(2)
        ag = f1.multiselect("Agente", sorted(b["agente"].unique()))
        ev = f2.multiselect("Evento", sorted(b["evento"].unique()))
        if ag:
            b = b[b["agente"].isin(ag)]
        if ev:
            b = b[b["evento"].isin(ev)]
        st.dataframe(b[["id", "inicio", "fin", "duracion_ms", "agente", "evento", "herramienta", "estado", "entrada", "salida"]],
                     use_container_width=True, hide_index=True, height=520)
        st.download_button("Descargar bitácora (CSV)", b.to_csv(index=False), f"bitacora_corrida_{cid_b}.csv")

# ------------------------------------------------------------------ consultas
with tab_consulta:
    if not df_c.empty:
        st.caption("Cada agente responde solo sobre su actividad y con los datos de la bitácora; lo demás lo rechaza.")
        c1, c2 = st.columns([1, 3])
        ag = c1.radio("Agente", ["ingesta", "validacion", "publicacion"], format_func=NOMBRE_AGENTE.get)
        cid_q = c1.selectbox("Corrida  ", df_c["id"].tolist(), key="cid_q")
        pregunta = c2.text_area("Pregunta", "¿Qué archivos descargaste en esta corrida?")
        if c2.button("Preguntar"):
            r = cli("consulta", "--corrida", str(cid_q), "--agente", ag, "--texto", pregunta)
            (c2.warning if r.get("rechazado") else c2.success)(r.get("mensaje", ""))

# ------------------------------------------------------------------ sheets
with tab_sheets:
    libro = st.selectbox("Libro", list(LIBROS))
    pestana = st.selectbox("Pestaña", [p for (l, p) in PESTANAS if l == libro])
    try:
        st.dataframe(hojas().leer(libro, pestana), use_container_width=True, hide_index=True, height=480)
    except Exception as e:  # noqa: BLE001
        st.error(str(e))

# ------------------------------------------------------------------ métricas
with tab_metricas:
    if not df_c.empty:
        con = bitacora.conectar()
        esc = pd.read_sql_query("SELECT corrida_id, tipo, creado, resuelto FROM escalamientos", con)
        con.close()
        m = df_c.dropna(subset=["fin"]).copy()
        m["duracion_min"] = (pd.to_datetime(m["fin"]) - pd.to_datetime(m["inicio"])).dt.total_seconds() / 60
        esc["espera_min"] = (pd.to_datetime(esc["resuelto"]) - pd.to_datetime(esc["creado"])).dt.total_seconds() / 60
        m = m.merge(esc.groupby("corrida_id").agg(escalamientos=("tipo", "count"), espera_humana_min=("espera_min", "sum")),
                    left_on="id", right_index=True, how="left")
        st.dataframe(m[["id", "fecha_ref", "estado", "duracion_min", "espera_humana_min", "escalamientos"]].round(2),
                     use_container_width=True, hide_index=True)
    res = config.RAIZ / "resultados" / "ejecuciones.csv"
    if res.exists():
        st.subheader("Ejecuciones medidas (pruebas)")
        st.dataframe(pd.read_csv(res), use_container_width=True, hide_index=True)
