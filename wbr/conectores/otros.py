"""Conectores simples: base SQL (solo lectura), Drive (carpetas) y chat del equipo."""
import os
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

from wbr.config import CFG, CHAT, DB_EMPRESA, DRIVE, ENTRADA_MANUAL


# ---------------------------------------------------------------- base SQL (réplica del flujo C)
def consultar_sql(sql: str, params: tuple) -> pd.DataFrame:
    """Solo se permiten consultas SELECT, y la conexión se abre en modo lectura."""
    if not re.match(r"^\s*SELECT\b", sql, re.IGNORECASE) or ";" in sql.strip().rstrip(";"):
        raise PermissionError("Solo se permiten consultas SELECT de una sola sentencia")
    con = sqlite3.connect(f"file:{DB_EMPRESA}?mode=ro", uri=True)
    try:
        return pd.read_sql_query(sql, con, params=params)
    finally:
        con.close()


# ---------------------------------------------------------------- Drive (réplica con carpetas)
def subir_a_drive(origen: Path, app: str, nombre: str) -> str:
    destino = DRIVE / "carga" / app / nombre
    shutil.copy(origen, destino)
    return str(destino)


def buscar_archivo_externo(desde_sello: str):
    """Busca el archivo del sistema externo que el analista sube al panel."""
    for p in sorted(ENTRADA_MANUAL.glob(f"sistema_externo_{desde_sello}*.xlsx")):
        return p
    return None


def respaldar(archivos: list, carpeta: str) -> str:
    destino = DRIVE / "respaldo" / carpeta
    destino.mkdir(parents=True, exist_ok=True)
    for a in archivos:
        if a and Path(a).exists():
            shutil.copy(a, destino / Path(a).name)
    return str(destino)


# ---------------------------------------------------------------- chat del equipo
def publicar_mensaje(texto: str) -> dict:
    if CFG["chat"]["backend"] == "slack":
        url = os.environ[CFG["chat"]["slack_webhook_env"]]
        r = requests.post(url, json={"text": texto}, timeout=20)
        r.raise_for_status()
        return {"canal": "slack", "estado": r.status_code}
    CHAT.mkdir(parents=True, exist_ok=True)
    with open(CHAT / "mensajes.md", "a", encoding="utf-8") as f:
        f.write(f"\n---\n**{datetime.now():%Y-%m-%d %H:%M}**\n\n{texto}\n")
    return {"canal": "archivo", "ruta": str(CHAT / "mensajes.md")}
