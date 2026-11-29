"""Réplica de la herramienta ETL (apps de carga y construcción del modelo).

En el trabajo real esto lo hacen apps de una herramienta ETL que se activan con un
botón. Aquí se replica con Python: `cargar(app)` lee los archivos nuevos de la
carpeta de carga en Drive y los inserta en modelo.db; `construir()` arma las tablas
agregadas que consulta la herramienta BI.

Fallas que se pueden inyectar (solo en pruebas):
  build_incompleto -> el modelo omite el último día de la carga más reciente
  build_falla      -> la construcción termina en error
"""
import shutil
import sqlite3
from datetime import datetime

import pandas as pd

from wbr.config import DB_MODELO, DRIVE, fallas_activas

ESQUEMA = """
CREATE TABLE IF NOT EXISTS s_productividad (fecha TEXT, rater TEXT, tareas INT, horas REAL, PRIMARY KEY (fecha, rater));
CREATE TABLE IF NOT EXISTS s_roster (mes TEXT, rater TEXT, nombre TEXT, equipo TEXT, estado TEXT, fecha_ingreso TEXT, PRIMARY KEY (mes, rater));
CREATE TABLE IF NOT EXISTS s_externo (semana_inicio TEXT, rater TEXT, horas_conectado REAL, adherencia_pct REAL, PRIMARY KEY (semana_inicio, rater));
CREATE TABLE IF NOT EXISTS s_respuestas (id_tarea TEXT PRIMARY KEY, fecha_creacion TEXT, fecha_completado TEXT, proyecto TEXT, flujo TEXT, etiqueta TEXT, rater TEXT, correcta INT);
CREATE TABLE IF NOT EXISTS s_lista_produccion (etiqueta TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS modelo_estado (id INT PRIMARY KEY, estado TEXT, inicio TEXT, fin TEXT, detalle TEXT);
CREATE TABLE IF NOT EXISTS ultima_carga (app TEXT PRIMARY KEY, max_fecha TEXT);
"""

COLUMNAS = {
    "productividad": ["fecha", "rater", "tareas", "horas"],
    "roster": ["mes", "rater", "nombre", "equipo", "estado", "fecha_ingreso"],
    "externo": ["semana_inicio", "rater", "horas_conectado", "adherencia_pct"],
    "respuestas": ["id_tarea", "fecha_creacion", "fecha_completado", "proyecto", "flujo", "etiqueta", "rater", "correcta"],
    "lista_produccion": ["etiqueta"],
}


def conectar():
    con = sqlite3.connect(DB_MODELO, timeout=30)
    con.executescript(ESQUEMA)
    return con


def _leer(archivo):
    if archivo.suffix == ".xlsx":
        return pd.read_excel(archivo)
    return pd.read_csv(archivo)


def insertar(con, app, df):
    cols = COLUMNAS[app]
    faltan = [c for c in cols if c not in df.columns]
    if faltan:
        raise ValueError(f"El archivo de {app} no tiene las columnas {faltan}")
    df = df[cols]
    if app == "lista_produccion":
        con.execute("DELETE FROM s_lista_produccion")  # la lista se reemplaza completa
    marcas = ",".join("?" * len(cols))
    con.executemany(f"INSERT OR REPLACE INTO s_{app} ({','.join(cols)}) VALUES ({marcas})",
                    df.astype(object).where(df.notna(), None).values.tolist())
    return len(df)


def cargar(app: str) -> dict:
    """Carga a modelo.db los archivos pendientes de la carpeta de carga de `app`."""
    carpeta = DRIVE / "carga" / app
    archivos = sorted(p for p in carpeta.iterdir() if p.is_file())
    con = conectar()
    total = 0
    nombres = []
    try:
        max_fecha = None
        for a in archivos:
            df = _leer(a)
            total += insertar(con, app, df)
            nombres.append(a.name)
            if app == "respuestas" and len(df):
                m = str(df["fecha_completado"].max())
                max_fecha = max(max_fecha or m, m)
            shutil.move(str(a), carpeta / "cargados" / a.name)
        if max_fecha:  # último día de la carga más reciente (lo usa la falla build_incompleto)
            con.execute("INSERT OR REPLACE INTO ultima_carga VALUES ('respuestas', ?)", (max_fecha,))
        con.commit()
    finally:
        con.close()
    return {"app": app, "archivos": nombres, "filas": total}


def construir() -> dict:
    fallas = fallas_activas()
    con = conectar()
    inicio = datetime.now().isoformat(timespec="seconds")
    con.execute("INSERT OR REPLACE INTO modelo_estado VALUES (1, 'construyendo', ?, NULL, NULL)", (inicio,))
    con.commit()
    try:
        if "build_falla" in fallas:
            raise RuntimeError("Error de memoria al construir la tabla m_metricas_rater")
        corte = ""
        if "build_incompleto" in fallas:
            # el modelo omite el último día de la carga más reciente
            corte = "WHERE fecha_completado <> COALESCE((SELECT max_fecha FROM ultima_carga WHERE app='respuestas'), '')"
        con.executescript(f"""
            DROP TABLE IF EXISTS m_metricas_rater;
            CREATE TABLE m_metricas_rater AS
              SELECT fecha_completado AS fecha, rater, flujo, COUNT(*) AS tareas, SUM(correcta) AS correctas
              FROM s_respuestas {corte} GROUP BY 1, 2, 3;
            DROP TABLE IF EXISTS m_calidad_detalle;
            CREATE TABLE m_calidad_detalle AS
              SELECT fecha_completado, fecha_creacion, rater, etiqueta, id_tarea AS pregunta_id, correcta, flujo
              FROM s_respuestas {corte};
            DROP TABLE IF EXISTS m_etiquetas;
            CREATE TABLE m_etiquetas AS
              SELECT fecha_completado AS fecha, etiqueta, flujo, COUNT(*) AS tareas, SUM(correcta) AS correctas
              FROM s_respuestas {corte} GROUP BY 1, 2, 3;
            DROP TABLE IF EXISTS m_externo;
            CREATE TABLE m_externo AS SELECT * FROM s_externo;
            DROP TABLE IF EXISTS m_roster;
            CREATE TABLE m_roster AS SELECT * FROM s_roster;
            DROP TABLE IF EXISTS m_lista_produccion;
            CREATE TABLE m_lista_produccion AS SELECT * FROM s_lista_produccion;
        """)
        fin = datetime.now().isoformat(timespec="seconds")
        con.execute("UPDATE modelo_estado SET estado='terminado', fin=? WHERE id=1", (fin,))
        con.commit()
        return {"estado": "terminado", "inicio": inicio, "fin": fin}
    except Exception as e:  # noqa: BLE001 - se reporta el error tal cual al agente
        fin = datetime.now().isoformat(timespec="seconds")
        con.execute("UPDATE modelo_estado SET estado='error', fin=?, detalle=? WHERE id=1", (fin, str(e)))
        con.commit()
        return {"estado": "error", "detalle": str(e)}
    finally:
        con.close()


def estado_modelo() -> dict:
    con = conectar()
    fila = con.execute("SELECT estado, inicio, fin, detalle FROM modelo_estado WHERE id=1").fetchone()
    con.close()
    if not fila:
        return {"estado": "sin_construir"}
    return dict(zip(["estado", "inicio", "fin", "detalle"], fila))
