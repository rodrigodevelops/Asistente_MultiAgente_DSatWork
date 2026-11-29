"""Conector de hojas de cálculo.

Backend `local` (por defecto): cada "Google Sheet" se replica como un libro .xlsx en
estado/sheets/. La fila 1 de cada pestaña es el encabezado fijo y los datos van desde
A2, igual que en el SOP ("borrar desde la fila 2 y pegar en A2 sin encabezado").

Backend `google`: misma interfaz sobre Google Sheets con gspread y una cuenta de
servicio. Se deja preparado para la adopción; la demo usa el backend local.
"""
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook

from wbr.config import CFG, SHEETS, fallas_activas

LIBROS = {
    "datos_crudos": "Datos crudos.xlsx",
    "reporte_diario": "Reporte diario.xlsx",
    "metricas_calidad": "Metricas de calidad.xlsx",
    "lista_produccion": "Lista de produccion.xlsx",
}


class HojasLocal:
    def _ruta(self, libro) -> Path:
        return SHEETS / LIBROS[libro]

    def _abrir(self, libro):
        p = self._ruta(libro)
        if p.exists():
            return load_workbook(p)
        wb = Workbook()
        wb.remove(wb.active)
        return wb

    def crear_pestana(self, libro, pestana, columnas):
        wb = self._abrir(libro)
        if pestana in wb.sheetnames:
            del wb[pestana]
        ws = wb.create_sheet(pestana)
        ws.append(list(columnas))
        wb.save(self._ruta(libro))

    def encabezado(self, libro, pestana):
        wb = self._abrir(libro)
        ws = wb[pestana]
        return [c.value for c in ws[1] if c.value is not None]

    def leer(self, libro, pestana) -> pd.DataFrame:
        return pd.read_excel(self._ruta(libro), sheet_name=pestana)

    def reemplazar_datos(self, libro, pestana, df: pd.DataFrame) -> int:
        """Borra desde la fila 2 y pega `df` en A2 sin encabezado."""
        wb = self._abrir(libro)
        ws = wb[pestana]
        enc = [c.value for c in ws[1] if c.value is not None]
        if enc and list(df.columns) != enc:
            raise ValueError(f"Las columnas {list(df.columns)} no coinciden con el encabezado de '{pestana}': {enc}")
        if ws.max_row > 1:
            ws.delete_rows(2, ws.max_row - 1)
        if pestana == "flujo_a_raw" and "diferencia_sheets" in fallas_activas():
            df = df.iloc[: int(len(df) * 0.95)]  # simula un pegado incompleto (se queda fuera el final del rango)
        for fila in df.itertuples(index=False):
            ws.append([None if pd.isna(v) else (v.item() if hasattr(v, "item") else v) for v in fila])
        wb.save(self._ruta(libro))
        return len(df)

    def agregar_filas(self, libro, pestana, df: pd.DataFrame) -> int:
        wb = self._abrir(libro)
        ws = wb[pestana]
        for fila in df.itertuples(index=False):
            ws.append([None if pd.isna(v) else (v.item() if hasattr(v, "item") else v) for v in fila])
        wb.save(self._ruta(libro))
        return len(df)

    def exportar_csv(self, libro, pestana, destino: Path) -> Path:
        self.leer(libro, pestana).to_csv(destino, index=False)
        return destino


class HojasGoogle:  # pragma: no cover - requiere credenciales de Google
    """Misma interfaz sobre Google Sheets. Config: hojas.ids = {libro: id_del_sheet}, hojas.credenciales."""

    def __init__(self):
        import gspread
        self.gc = gspread.service_account(filename=CFG["hojas"]["credenciales"])
        self.ids = CFG["hojas"]["ids"]

    def _ws(self, libro, pestana):
        return self.gc.open_by_key(self.ids[libro]).worksheet(pestana)

    def encabezado(self, libro, pestana):
        return self._ws(libro, pestana).row_values(1)

    def leer(self, libro, pestana):
        return pd.DataFrame(self._ws(libro, pestana).get_all_records())

    def reemplazar_datos(self, libro, pestana, df):
        ws = self._ws(libro, pestana)
        enc = ws.row_values(1)
        if enc and list(df.columns) != enc:
            raise ValueError(f"Las columnas no coinciden con el encabezado de '{pestana}'")
        ws.batch_clear([f"A2:{chr(64 + len(enc))}{ws.row_count}"])
        ws.update("A2", df.astype(object).where(df.notna(), "").values.tolist())
        return len(df)

    def agregar_filas(self, libro, pestana, df):
        self._ws(libro, pestana).append_rows(df.astype(object).where(df.notna(), "").values.tolist())
        return len(df)

    def exportar_csv(self, libro, pestana, destino):
        self.leer(libro, pestana).to_csv(destino, index=False)
        return destino


def hojas():
    return HojasGoogle() if CFG["hojas"]["backend"] == "google" else HojasLocal()


# Encabezados de cada pestaña (definidos una vez; Publicación no puede cambiarlos)
PESTANAS = {
    ("datos_crudos", "ext_flujos"): ["fecha", "rater", "flujo", "tareas", "correctas", "accuracy"],
    ("datos_crudos", "ext_externo"): ["semana_inicio", "rater", "horas_conectado", "adherencia_pct"],
    ("datos_crudos", "ext_roster"): ["mes", "rater", "nombre", "equipo", "estado"],
    ("reporte_diario", "reporte"): ["fecha", "flujo", "tareas", "correctas", "accuracy"],
    # los tres flujos tienen la misma estructura: una fila por tarea respondida
    ("metricas_calidad", "flujo_a_raw"): ["fecha_completado", "fecha_creacion", "rater", "etiqueta", "pregunta_id", "correcta"],
    ("metricas_calidad", "flujo_b_raw"): ["fecha_completado", "fecha_creacion", "rater", "etiqueta", "pregunta_id", "correcta"],
    ("metricas_calidad", "flujo_c_raw"): ["fecha_completado", "fecha_creacion", "rater", "etiqueta", "pregunta_id", "correcta"],
    ("metricas_calidad", "etiquetas_raw"): ["semana_inicio", "etiqueta", "flujo", "tareas", "correctas", "accuracy"],
    ("metricas_calidad", "resumen"): ["semana", "flujo", "tareas", "correctas", "accuracy", "accuracy_semana_previa",
                                      "variacion_pp", "raters", "mejores_etiquetas", "peores_etiquetas"],
    ("lista_produccion", "lista"): ["etiqueta"],
}
