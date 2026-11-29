"""Cálculo de fechas del proceso (código propio, sin IA).

Regla del SOP: la "semana anterior" va de domingo a sábado. Si la corrida es el
lunes 29, la semana es del domingo 21 al sábado 27. La ventana de cuatro semanas
termina ese mismo sábado y empieza 27 días antes (un domingo).
"""
from datetime import date, timedelta


def semana_anterior(ref: date) -> tuple[date, date]:
    """Semana completa (domingo a sábado) inmediatamente anterior a `ref`."""
    dias_desde_sabado = (ref.weekday() - 5) % 7  # weekday(): lunes=0 ... sábado=5
    if dias_desde_sabado == 0:
        dias_desde_sabado = 7  # si hoy es sábado, la semana de hoy no está completa
    hasta = ref - timedelta(days=dias_desde_sabado)
    return hasta - timedelta(days=6), hasta


def cuatro_semanas(ref: date) -> tuple[date, date]:
    desde, hasta = semana_anterior(ref)
    return hasta - timedelta(days=27), hasta


def sello(d: date) -> str:
    """Formato de fecha usado en los nombres de archivo del SOP: AAAAMMDD."""
    return d.strftime("%Y%m%d")


def dias(desde: date, hasta: date) -> list[date]:
    return [desde + timedelta(days=i) for i in range((hasta - desde).days + 1)]
