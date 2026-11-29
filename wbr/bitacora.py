"""Bitácora de ejecución y estado del sistema (sistema.db).

Cada herramienta, llamada al LLM, veredicto, rechazo, escalamiento y consulta queda
registrada con: corrida, agente, evento, herramienta, entrada, salida, estado y la hora
de inicio y fin (con su duración en milisegundos).
"""
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime

from wbr.config import DB_SISTEMA

ESQUEMA = """
CREATE TABLE IF NOT EXISTS corridas (
  id INTEGER PRIMARY KEY AUTOINCREMENT, fecha_ref TEXT, estado TEXT, fase TEXT,
  inicio TEXT, fin TEXT, contexto TEXT, nota TEXT);
CREATE TABLE IF NOT EXISTS bitacora (
  id INTEGER PRIMARY KEY AUTOINCREMENT, corrida_id INT, agente TEXT, evento TEXT, herramienta TEXT,
  entrada TEXT, salida TEXT, estado TEXT, inicio TEXT, fin TEXT, duracion_ms INT);
CREATE TABLE IF NOT EXISTS escalamientos (
  id INTEGER PRIMARY KEY AUTOINCREMENT, corrida_id INT, agente TEXT, tipo TEXT, motivo TEXT,
  detalle TEXT, estado TEXT, creado TEXT, resuelto TEXT, decision TEXT, nota TEXT);
CREATE TABLE IF NOT EXISTS conteos (tipo TEXT, corrida_id INT, fecha_ref TEXT, filas INT);
"""

MAX_TEXTO = 4000


def ahora() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def conectar():
    con = sqlite3.connect(DB_SISTEMA, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(ESQUEMA)
    return con


def _texto(x) -> str:
    if x is None:
        return ""
    t = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, default=str)
    return t if len(t) <= MAX_TEXTO else t[:MAX_TEXTO] + " …[truncado]"


def registrar(corrida_id, agente, evento, herramienta="", entrada=None, salida=None, estado="ok",
              inicio=None, fin=None, duracion_ms=0):
    con = conectar()
    inicio = inicio or ahora()
    con.execute("""INSERT INTO bitacora (corrida_id, agente, evento, herramienta, entrada, salida, estado, inicio, fin, duracion_ms)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (corrida_id, agente, evento, herramienta, _texto(entrada), _texto(salida), estado, inicio, fin or inicio, duracion_ms))
    con.commit()
    con.close()


@contextmanager
def paso(corrida_id, agente, evento, herramienta="", entrada=None):
    """Registra un paso con su hora de inicio, fin y duración. Uso:
        with paso(1, "ingesta", "herramienta", "descargar_tabla", {...}) as r:
            r["salida"] = ...
    """
    registro = {"salida": None, "estado": "ok"}
    inicio, t0 = ahora(), time.perf_counter()
    try:
        yield registro
    except Exception as e:
        registro["estado"] = registro.get("estado_error", "error")
        registro["salida"] = registro["salida"] or {"error": f"{type(e).__name__}: {e}"}
        raise
    finally:
        registrar(corrida_id, agente, evento, herramienta, entrada, registro["salida"], registro["estado"],
                  inicio, ahora(), int((time.perf_counter() - t0) * 1000))


# ---------------------------------------------------------------- corridas
def crear_corrida(fecha_ref, contexto, nota="") -> int:
    con = conectar()
    cur = con.execute("INSERT INTO corridas (fecha_ref, estado, fase, inicio, contexto, nota) VALUES (?,?,?,?,?,?)",
                      (fecha_ref, "en_curso", "", ahora(), json.dumps(contexto, default=str), nota))
    con.commit()
    cid = cur.lastrowid
    con.close()
    return cid


def leer_corrida(cid) -> dict:
    con = conectar()
    f = con.execute("SELECT * FROM corridas WHERE id=?", (cid,)).fetchone()
    con.close()
    d = dict(f)
    d["contexto"] = json.loads(d["contexto"])
    return d


def guardar_corrida(cid, **campos):
    if "contexto" in campos:
        campos["contexto"] = json.dumps(campos["contexto"], default=str)
    con = conectar()
    con.execute(f"UPDATE corridas SET {', '.join(f'{k}=?' for k in campos)} WHERE id=?", (*campos.values(), cid))
    con.commit()
    con.close()


# ---------------------------------------------------------------- escalamientos
def crear_escalamiento(cid, agente, tipo, motivo, detalle) -> int:
    con = conectar()
    cur = con.execute("""INSERT INTO escalamientos (corrida_id, agente, tipo, motivo, detalle, estado, creado)
                         VALUES (?,?,?,?,?,'pendiente',?)""", (cid, agente, tipo, motivo, _texto(detalle), ahora()))
    con.commit()
    eid = cur.lastrowid
    con.close()
    registrar(cid, agente, "escalamiento", tipo, {"motivo": motivo}, detalle, "pendiente")
    return eid


def resolver_escalamiento(eid, decision, nota="", quien="analista"):
    con = conectar()
    e = con.execute("SELECT * FROM escalamientos WHERE id=?", (eid,)).fetchone()
    con.execute("UPDATE escalamientos SET estado='resuelto', resuelto=?, decision=?, nota=? WHERE id=?",
                (ahora(), decision, nota, eid))
    con.commit()
    con.close()
    registrar(e["corrida_id"], quien, "decision_humana", e["tipo"], {"escalamiento": eid}, {"decision": decision, "nota": nota})
    return dict(e)


def escalamientos(cid=None, estado=None):
    con = conectar()
    sql, p = "SELECT * FROM escalamientos WHERE 1=1", []
    if cid is not None:
        sql += " AND corrida_id=?"; p.append(cid)
    if estado:
        sql += " AND estado=?"; p.append(estado)
    filas = [dict(r) for r in con.execute(sql + " ORDER BY id", p)]
    con.close()
    return filas


# ---------------------------------------------------------------- historial de conteos
def guardar_conteo(tipo, cid, fecha_ref, filas):
    con = conectar()
    con.execute("DELETE FROM conteos WHERE tipo=? AND corrida_id=?", (tipo, cid))
    con.execute("INSERT INTO conteos VALUES (?,?,?,?)", (tipo, cid, fecha_ref, filas))
    con.commit()
    con.close()


def historial_conteos(tipo, cid, n=4) -> list[int]:
    """Filas de las últimas `n` corridas terminadas anteriores, para comparar volúmenes."""
    con = conectar()
    filas = [r[0] for r in con.execute(
        """SELECT c.filas FROM conteos c JOIN corridas r ON r.id = c.corrida_id
           WHERE c.tipo=? AND c.corrida_id<>? AND r.estado='completada' ORDER BY c.fecha_ref DESC LIMIT ?""", (tipo, cid, n))]
    con.close()
    return filas


def leer_bitacora(cid=None):
    con = conectar()
    sql = "SELECT * FROM bitacora" + (" WHERE corrida_id=?" if cid else "") + " ORDER BY id"
    filas = [dict(r) for r in con.execute(sql, (cid,) if cid else ())]
    con.close()
    return filas
