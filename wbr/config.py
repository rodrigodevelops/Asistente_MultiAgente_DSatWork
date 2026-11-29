"""Configuración y rutas del sistema.

Todas las rutas cuelgan de `estado_dir` (por defecto ./estado). Ahí viven:
  cliente.db   -> réplica de la plataforma del cliente
  empresa.db   -> réplica de la base SQL de la empresa (flujo C)
  modelo.db    -> réplica del modelo que construye la herramienta ETL y lee la herramienta BI
  sistema.db   -> bitácora, corridas y escalamientos del sistema multiagente
  drive/       -> réplica de Google Drive (carpetas de carga y respaldo)
  sheets/      -> réplica de los Google Sheets (libros .xlsx)
  descargas/   -> archivos descargados por el agente de Ingesta
  chat/        -> mensajes publicados (si no hay webhook de Slack)
"""
import json
import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def cargar_config() -> dict:
    ruta = Path(os.environ.get("WBR_CONFIG", RAIZ / "config.json"))
    with open(ruta, encoding="utf-8") as f:
        cfg = json.load(f)
    # Permite cambiar el directorio de estado sin tocar el archivo (útil en pruebas)
    cfg["estado_dir"] = os.environ.get("WBR_ESTADO", cfg["estado_dir"])
    # Permite forzar el proveedor de LLM sin editar el archivo (p. ej. WBR_LLM=simulado para las mediciones)
    cfg["llm"]["proveedor"] = os.environ.get("WBR_LLM", cfg["llm"]["proveedor"])
    return cfg


def cargar_env():
    """Lee claves de API desde el archivo .env de la raíz (KEY=valor por línea). No se sube a GitHub."""
    archivo = RAIZ / ".env"
    if archivo.exists():
        for linea in archivo.read_text(encoding="utf-8").splitlines():
            linea = linea.strip()
            if linea and not linea.startswith("#") and "=" in linea:
                k, v = linea.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


cargar_env()
CFG = cargar_config()
ESTADO = (RAIZ / CFG["estado_dir"]).resolve()


def ruta(*partes) -> Path:
    p = ESTADO.joinpath(*partes)
    return p


DB_CLIENTE = ruta("cliente.db")
DB_EMPRESA = ruta("empresa.db")
DB_MODELO = ruta("modelo.db")
DB_SISTEMA = ruta("sistema.db")
DRIVE = ruta("drive")
SHEETS = ruta("sheets")
DESCARGAS = ruta("descargas")
CHAT = ruta("chat")
INSUMOS_EXTERNOS = ruta("insumos_externos")   # archivos del sistema externo (los "envía otra persona")
ENTRADA_MANUAL = DRIVE / "entrada_manual"     # donde el analista sube el archivo externo
FALLAS = ruta("fallas.json")                  # fallas inyectadas activas (solo pruebas)

APPS_CARGA = ["productividad", "roster", "externo", "respuestas", "lista_produccion"]


def asegurar_carpetas():
    for p in [ESTADO, DRIVE, SHEETS, DESCARGAS, CHAT, INSUMOS_EXTERNOS, ENTRADA_MANUAL, DRIVE / "respaldo"]:
        p.mkdir(parents=True, exist_ok=True)
    for app in APPS_CARGA:
        (DRIVE / "carga" / app / "cargados").mkdir(parents=True, exist_ok=True)


def fallas_activas() -> set:
    try:
        return set(json.loads(FALLAS.read_text()).get("activas", []))
    except FileNotFoundError:
        return set()


def fijar_fallas(lista):
    FALLAS.write_text(json.dumps({"activas": list(lista)}))
