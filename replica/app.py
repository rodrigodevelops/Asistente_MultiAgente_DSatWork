"""Réplica web de los sistemas del trabajo (solo para desarrollo y demo).

Reemplaza, con datos sintéticos, a:
  /cliente/...  la plataforma del cliente (acceso con inicio de sesión tipo OAuth)
  /bi/...       la herramienta de BI con sus tablas y botón de exportación
  /etl          las apps de la herramienta ETL (cargar archivos y construir el modelo)

El agente de Ingesta la opera con un navegador automatizado, igual que se haría con
los sistemas reales: llenar filtros, presionar botones y descargar CSV.
Ejecutar:  python -m replica.app
"""
import io
import os
import sqlite3
import threading
import time
from functools import wraps

import pandas as pd
from flask import Flask, Response, redirect, render_template_string, request, session, url_for

from replica import etl
from wbr.config import CFG, DB_CLIENTE, DB_MODELO, fallas_activas

app = Flask(__name__)
app.secret_key = "replica-solo-demo"
DEMORA_BUILD_S = float(os.environ.get("REPLICA_DEMORA_BUILD", "2"))

BASE = """<!doctype html><html><head><meta charset="utf-8"><title>{{ titulo }}</title>
<style>body{font-family:system-ui,sans-serif;margin:24px;color:#222} table{border-collapse:collapse;font-size:12px}
td,th{border:1px solid #ccc;padding:3px 6px} .barra{background:#2d3e50;color:#fff;padding:8px 12px;margin:-24px -24px 16px}
form{margin:10px 0} input,select,button{margin-right:8px;padding:4px} .err{color:#b00}</style></head>
<body><div class="barra">{{ sistema }}</div><h2>{{ titulo }}</h2>{{ cuerpo|safe }}</body></html>"""


def pagina(sistema, titulo, cuerpo):
    return render_template_string(BASE, sistema=sistema, titulo=titulo, cuerpo=cuerpo)


# ---------------------------------------------------------------- sesión
def requiere_sesion(f):
    @wraps(f)
    def envuelta(*a, **k):
        if not session.get("autorizado"):
            return redirect(url_for("login", next=request.full_path))
        return f(*a, **k)
    return envuelta


@app.route("/login", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST":
        if "sesion_expirada" in fallas_activas():
            error = "Sesión expirada. Vuelva a autenticarse con su proveedor de identidad (MFA requerido)."
        elif request.form.get("usuario") == CFG["portal_usuario"] and request.form.get("clave") == CFG["portal_clave"]:
            return redirect(url_for("autorizar", next=request.args.get("next", "/")))
        else:
            error = "Usuario o clave incorrectos."
    cuerpo = f"""<form method="post"><input id="usuario" name="usuario" placeholder="usuario">
      <input id="clave" name="clave" type="password" placeholder="clave"><button id="entrar">Entrar</button></form>
      <p class="err" id="error">{error}</p>"""
    return pagina("Proveedor de identidad", "Iniciar sesión", cuerpo)


@app.route("/autorizar", methods=["GET", "POST"])
def autorizar():
    if request.method == "POST":
        session["autorizado"] = True
        return redirect(request.args.get("next", "/"))
    cuerpo = '<p>La aplicación solicita acceso a sus datos.</p><form method="post"><button id="autorizar">Autorizar</button></form>'
    return pagina("Proveedor de identidad", "Autorizar acceso", cuerpo)


@app.route("/")
@requiere_sesion
def inicio():
    return pagina("Portal", "Sistemas disponibles", "<ul><li><a href='/cliente'>Plataforma del cliente</a></li>"
                  "<li><a href='/bi'>Herramienta BI</a></li><li><a href='/etl'>Apps de carga (ETL)</a></li></ul>")


# ---------------------------------------------------------------- consultas
def q(db, sql, params=()):
    con = sqlite3.connect(db, timeout=30)
    try:
        return pd.read_sql_query(sql, con, params=params)
    finally:
        con.close()


def rango(f):
    return request.args.get("desde", ""), request.args.get("hasta", "")


def t_productividad():
    d, h = rango(request.args)
    return q(DB_CLIENTE, "SELECT fecha, rater, tareas, horas FROM productividad WHERE fecha BETWEEN ? AND ? ORDER BY fecha, rater", (d, h))


def t_roster_historico():
    mes = request.args.get("mes", "")
    return q(DB_CLIENTE, "SELECT mes, rater, nombre, equipo, estado, fecha_ingreso FROM roster WHERE mes = ? ORDER BY rater", (mes,))


def t_respuestas():
    d, h = rango(request.args)
    proyecto = request.args.get("proyecto", "")
    df = q(DB_CLIENTE, """SELECT id_tarea, fecha_creacion, fecha_completado, proyecto, flujo, etiqueta, rater, correcta
                          FROM respuestas WHERE proyecto = ? AND fecha_completado BETWEEN ? AND ? ORDER BY id_tarea""", (proyecto, d, h))
    if "tareas_duplicadas" in fallas_activas() and proyecto == "Proyecto 1" and len(df):
        df = pd.concat([df, df.sample(frac=0.02, random_state=1)]).sort_values("id_tarea")  # el dashboard repite ~2 % de las tareas
    if "filas_truncadas" in fallas_activas() and proyecto == "Proyecto 2":
        df = df.head(int(len(df) * 0.55))  # la exportación se corta a la mitad
    return df


def _rango_bi():
    d, h = rango(request.args)
    if "fechas_corridas" in fallas_activas() and d:
        # el filtro de fechas se aplicó de lunes a domingo en vez de domingo a sábado
        d = (pd.Timestamp(d) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        h = (pd.Timestamp(h) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    return d, h


def t_flujos_rater():
    d, h = _rango_bi()
    return q(DB_MODELO, """SELECT fecha, rater, flujo AS flujo_codigo, tareas, correctas,
                                 ROUND(100.0 * correctas / tareas, 2) AS accuracy
                          FROM m_metricas_rater WHERE fecha BETWEEN ? AND ? ORDER BY fecha, rater, flujo""", (d, h))


def t_externo_rater():
    d, h = _rango_bi()
    return q(DB_MODELO, "SELECT semana_inicio, rater, horas_conectado, adherencia_pct FROM m_externo WHERE semana_inicio BETWEEN ? AND ? ORDER BY 1, 2", (d, h))


def t_roster_bi():
    return q(DB_MODELO, "SELECT mes, rater, nombre, equipo, estado FROM m_roster WHERE mes = (SELECT MAX(mes) FROM m_roster) ORDER BY rater")


def t_etiquetas_nuevas():
    d, h = _rango_bi()
    return q(DB_MODELO, """SELECT etiqueta, SUM(tareas) AS tareas FROM m_etiquetas
                          WHERE fecha BETWEEN ? AND ? AND etiqueta NOT IN (SELECT etiqueta FROM m_lista_produccion)
                          GROUP BY etiqueta ORDER BY etiqueta""", (d, h))


def t_calidad_flujo():
    d, h = _rango_bi()
    flujo = request.args.get("flujo", "")
    return q(DB_MODELO, """SELECT fecha_completado, fecha_creacion, rater, etiqueta, pregunta_id, correcta
                          FROM m_calidad_detalle WHERE flujo = ? AND fecha_completado BETWEEN ? AND ?
                          ORDER BY fecha_completado, pregunta_id""", (flujo, d, h))


def t_calidad_etiqueta():
    df = q(DB_MODELO, "SELECT fecha, etiqueta, flujo, tareas, correctas FROM m_etiquetas")
    if df.empty:
        return df
    f = pd.to_datetime(df["fecha"])
    df["semana_inicio"] = (f - pd.to_timedelta((f.dt.weekday + 1) % 7, unit="D")).dt.strftime("%Y-%m-%d")
    g = df.groupby(["semana_inicio", "etiqueta", "flujo"], as_index=False)[["tareas", "correctas"]].sum()
    g["accuracy"] = (100 * g["correctas"] / g["tareas"]).round(2)
    return g.sort_values(["semana_inicio", "flujo", "etiqueta"])


TABLAS = {
    # clave: (sistema, título, función, campos del filtro)
    "cliente/productividad": ("Plataforma del cliente", "Productividad", t_productividad, ["desde", "hasta"]),
    "cliente/roster": ("Plataforma del cliente", "Roster histórico", t_roster_historico, ["mes"]),
    "cliente/respuestas": ("Plataforma del cliente", "Detalle de respuestas", t_respuestas, ["proyecto", "desde", "hasta"]),
    "bi/etiquetas_nuevas": ("Herramienta BI", "Etiquetas nuevas de producción", t_etiquetas_nuevas, ["desde", "hasta"]),
    "bi/flujos_rater": ("Herramienta BI", "Métricas de flujos por rater", t_flujos_rater, ["desde", "hasta"]),
    "bi/externo_rater": ("Herramienta BI", "Métricas del sistema externo por rater", t_externo_rater, ["desde", "hasta"]),
    "bi/roster": ("Herramienta BI", "Roster", t_roster_bi, []),
    "bi/calidad_flujo": ("Herramienta BI", "Calidad por flujo", t_calidad_flujo, ["flujo", "desde", "hasta"]),
    "bi/calidad_etiqueta": ("Herramienta BI", "Calidad por etiqueta", t_calidad_etiqueta, []),
}

OPCIONES = {"proyecto": CFG["reglas"]["proyectos"], "flujo": ["FA", "FB"]}


def campo_html(c):
    valor = request.args.get(c, "")
    if c in OPCIONES:
        ops = "".join(f"<option {'selected' if o == valor else ''}>{o}</option>" for o in OPCIONES[c])
        return f'<select id="{c}" name="{c}">{ops}</select>'
    tipo = "month" if c == "mes" else "date"
    return f'<input id="{c}" name="{c}" type="{tipo}" value="{valor}">'


def a_csv(df):
    texto = df.to_csv(index=False)
    f = fallas_activas()
    lineas = texto.splitlines()
    if "encabezado_duplicado" in f and len(lineas) > 10 and request.path.endswith("flujos_rater.csv"):
        lineas.insert(len(lineas) // 2, lineas[0])  # el encabezado aparece repetido a mitad del archivo
    texto = "\n".join(lineas) + "\n"
    return texto


@app.route("/<sis>/<tabla>")
@requiere_sesion
def ver_tabla(sis, tabla):
    clave = f"{sis}/{tabla}"
    if clave not in TABLAS:
        return pagina("Portal", "No encontrado", "<p>La tabla no existe.</p>"), 404
    sistema, titulo, fn, campos = TABLAS[clave]
    filtros = ""
    if campos:
        filtros = f'<form method="get">{"".join(campo_html(c) for c in campos)}<button id="aplicar">Aplicar filtro</button></form>'
    listo = all(request.args.get(c) for c in campos)
    vista = ""
    if listo:
        df = fn()
        vista = (f'<p>{len(df)} filas. <a id="exportar" href="/{clave}.csv?{request.query_string.decode()}">Exportar CSV</a></p>'
                 + df.head(15).to_html(index=False))
    else:
        vista = "<p>Seleccione los filtros y presione Aplicar.</p>"
    return pagina(sistema, titulo, filtros + vista)


@app.route("/<sis>/<tabla>.csv")
@requiere_sesion
def exportar(sis, tabla):
    clave = f"{sis}/{tabla}"
    sistema, titulo, fn, campos = TABLAS[clave]
    df = fn()
    f = fallas_activas()
    if clave == "bi/flujos_rater":
        if "columna_faltante" in f:
            df = df.drop(columns=["correctas"])
        if "codigo_desconocido" in f and len(df):
            df.loc[df.index[::7], "flujo_codigo"] = "FA2"
    nombre = tabla + ".csv"
    return Response(a_csv(df), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={nombre}"})


@app.route("/cliente")
@app.route("/bi")
@requiere_sesion
def indice():
    pref = request.path.strip("/")
    items = "".join(f'<li><a href="/{k}">{v[1]}</a></li>' for k, v in TABLAS.items() if k.startswith(pref))
    return pagina(TABLAS[next(k for k in TABLAS if k.startswith(pref))][0], "Tablas", f"<ul>{items}</ul>")


# ---------------------------------------------------------------- ETL
_hilo = {"t": None}


@app.route("/etl", methods=["GET", "POST"])
@requiere_sesion
def etl_pagina():
    resultado = ""
    if request.method == "POST":
        accion = request.form.get("accion")
        if accion == "cargar":
            try:
                r = etl.cargar(request.form.get("app"))
                resultado = f"Carga terminada: {r['app']}, {len(r['archivos'])} archivo(s), {r['filas']} filas"
            except Exception as e:  # noqa: BLE001
                resultado = f"Error en la carga: {e}"
        elif accion == "construir":
            def tarea():
                time.sleep(DEMORA_BUILD_S)
                etl.construir()
            conm = sqlite3.connect(DB_MODELO)
            conm.executescript(etl.ESQUEMA)
            conm.execute("INSERT OR REPLACE INTO modelo_estado VALUES (1, 'construyendo', datetime('now'), NULL, NULL)")
            conm.commit(); conm.close()
            _hilo["t"] = threading.Thread(target=tarea, daemon=True)
            _hilo["t"].start()
            resultado = "Construcción iniciada"
    est = etl.estado_modelo()
    opciones = "".join(f"<option>{a}</option>" for a in etl.COLUMNAS)
    cuerpo = f"""<form method="post"><select id="app" name="app">{opciones}</select>
      <button id="cargar" name="accion" value="cargar">Ejecutar carga</button></form>
      <form method="post"><button id="construir" name="accion" value="construir">Construir modelo</button></form>
      <p id="resultado">{resultado}</p>
      <p>Estado del modelo: <b id="estado">{est['estado']}</b> <span id="detalle">{est.get('detalle') or ''}</span></p>"""
    return pagina("Apps de carga (ETL)", "Carga y construcción del modelo", cuerpo)


if __name__ == "__main__":
    puerto = int(CFG["portal_url"].rsplit(":", 1)[1])
    app.run(host="127.0.0.1", port=puerto, debug=False, threaded=True)
