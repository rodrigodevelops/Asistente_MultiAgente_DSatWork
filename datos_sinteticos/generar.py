"""Genera el mundo sintético del proyecto (ningún dato real del cliente).

Crea, con la misma estructura que el proceso real:
  - cliente.db: productividad diaria, roster mensual y detalle de respuestas (flujos A y B)
  - empresa.db: tabla del flujo C (en el trabajo se obtiene con una consulta SQL)
  - insumos_externos/: un archivo semanal del "sistema externo" (lo envía otra persona)
  - el modelo y los Sheets cargados con la historia previa a la primera corrida

Uso:  python -m datos_sinteticos.generar           (reinicia todo el estado)
"""
import shutil
import sqlite3
from datetime import date, timedelta

import numpy as np
import pandas as pd
from faker import Faker

from replica import etl
from wbr import config
from wbr.conectores.hojas import PESTANAS, hojas
from wbr.fechas import dias, sello

INICIO = date(2026, 6, 7)        # domingo
FIN = date(2026, 11, 28)         # sábado
CORTE = date(2026, 8, 30)        # inicio de la semana de la primera corrida (lunes 7 de septiembre)
PRIMERA_CORRIDA = date(2026, 9, 7)
N_RATERS = 40
SEMILLA = 2026


def generar():
    rng = np.random.default_rng(SEMILLA)
    fake = Faker("es_MX")
    Faker.seed(SEMILLA)

    if config.ESTADO.exists():
        shutil.rmtree(config.ESTADO)
    config.asegurar_carpetas()

    raters = [f"rater_{i:03d}@ejemplo.com" for i in range(1, N_RATERS + 1)]
    # Accuracy base de cada rater: media 86 %, casi todos entre 79 % y 92 %. Ningún rater es perfecto: en la vida real
    # un 100 % semanal es muy raro, así que el techo es 92 % y el volumen por rater es realista (~35 a 55 tareas por semana).
    habilidad = dict(zip(raters, np.clip(rng.normal(0.86, 0.035, N_RATERS), 0.74, 0.92)))
    equipos = dict(zip(raters, rng.choice(["Equipo Norte", "Equipo Sur", "Equipo Centro"], N_RATERS)))

    todos_dias = dias(INICIO, FIN)
    # Etiquetas: 50 normales y 8 de la categoría excluida, que aparecen en distintas semanas
    etiquetas = []
    for i in range(1, 59):
        excluida = i > 50
        nombre = f"{'EXC_' if excluida else ''}etiqueta_{i:03d}"
        intro = INICIO + timedelta(days=int(rng.integers(0, len(todos_dias) - 10))) if i > 20 else INICIO
        etiquetas.append({"etiqueta": nombre, "intro": intro, "dificultad": float(rng.normal(0, 0.04)),
                          "excluida": excluida})
    cat = pd.DataFrame(etiquetas)

    filas_resp, filas_prod, filas_c = [], [], []
    n_tarea = 0
    for d in todos_dias:
        factor = 0.5 if d.weekday() >= 5 else 1.0
        disponibles = cat[cat["intro"] <= d]
        forma = {r: rng.normal(0, 0.03) for r in raters}  # variación diaria de cada rater (días buenos y malos)
        for flujo, media in (("FA", 360), ("FB", 240), ("FC", 240)):
            n = int(rng.poisson(media * factor))
            r_idx = rng.integers(0, N_RATERS, n)
            e_idx = rng.integers(0, len(disponibles), n)
            for ri, ei in zip(r_idx, e_idx):
                rater = raters[ri]
                et = disponibles.iloc[ei]
                p = float(np.clip(habilidad[rater] + forma[rater] - et["dificultad"] - (0.03 if flujo == "FB" else 0), 0.4, 0.95))
                correcta = int(rng.random() < p)
                creada = d - timedelta(days=int(rng.integers(0, 20)))
                n_tarea += 1
                if flujo == "FC":
                    filas_c.append((d.isoformat(), creada.isoformat(), rater, et["etiqueta"], f"P{n_tarea:07d}", correcta))
                else:
                    proyecto = rng.choice(config.CFG["reglas"]["proyectos"], p=[0.4, 0.3, 0.2, 0.1])
                    filas_resp.append((f"T{n_tarea:07d}", creada.isoformat(), d.isoformat(), str(proyecto), flujo,
                                       et["etiqueta"], rater, correcta))
        for rater in raters:
            if rng.random() < (0.35 if d.weekday() >= 5 else 0.9):
                filas_prod.append((d.isoformat(), rater, int(rng.integers(15, 60)), round(float(rng.uniform(4, 8)), 2)))

    respuestas = pd.DataFrame(filas_resp, columns=etl.COLUMNAS["respuestas"])
    productividad = pd.DataFrame(filas_prod, columns=etl.COLUMNAS["productividad"])
    flujo_c = pd.DataFrame(filas_c, columns=["fecha_completado", "fecha_creacion", "rater", "etiqueta", "pregunta_id", "correcta"])

    meses = sorted({d.strftime("%Y-%m") for d in todos_dias})
    nombres = {r: fake.name() for r in raters}
    ingreso = {r: (INICIO - timedelta(days=int(rng.integers(30, 600)))).isoformat() for r in raters}
    roster = pd.DataFrame([(m, r, nombres[r], equipos[r], "Activo" if rng.random() > 0.03 else "Licencia", ingreso[r])
                           for m in meses for r in raters], columns=etl.COLUMNAS["roster"])

    # Base de la plataforma del cliente
    con = sqlite3.connect(config.DB_CLIENTE)
    respuestas.to_sql("respuestas", con, index=False)
    productividad.to_sql("productividad", con, index=False)
    roster.to_sql("roster", con, index=False)
    con.execute("CREATE INDEX i1 ON respuestas(proyecto, fecha_completado)")
    con.commit(); con.close()

    # Base SQL de la empresa (flujo C)
    con = sqlite3.connect(config.DB_EMPRESA)
    flujo_c.to_sql("vista_flujo_c", con, index=False)
    con.execute("CREATE INDEX i1 ON vista_flujo_c(fecha_completado)")
    con.commit(); con.close()

    # Archivos semanales del sistema externo
    externo_hist = []
    semana = INICIO
    while semana <= FIN - timedelta(days=6):
        df = pd.DataFrame({"semana_inicio": semana.isoformat(), "rater": raters,
                           "horas_conectado": np.round(rng.uniform(25, 42, N_RATERS), 1),
                           "adherencia_pct": np.round(rng.uniform(85, 100, N_RATERS), 1)})
        if semana < CORTE:
            externo_hist.append(df)
        else:
            df.to_excel(config.INSUMOS_EXTERNOS / f"sistema_externo_{sello(semana)}.xlsx", index=False)
        semana += timedelta(days=7)

    # Modelo con toda la historia ya cargada, como si las semanas anteriores se hubieran procesado.
    # Así cualquier lunes del rango funciona como primera corrida (la ventana de 4 semanas siempre está completa);
    # cada corrida vuelve a cargar su propia semana.
    lista_inicial = cat[(~cat["excluida"]) & (cat["intro"] < CORTE)][["etiqueta"]]
    m = etl.conectar()
    etl.insertar(m, "respuestas", respuestas)
    etl.insertar(m, "productividad", productividad)
    etl.insertar(m, "roster", roster)
    externo_todo = [pd.read_excel(p) for p in sorted(config.INSUMOS_EXTERNOS.glob("*.xlsx"))]
    etl.insertar(m, "externo", pd.concat(externo_hist + externo_todo))
    etl.insertar(m, "lista_produccion", lista_inicial)
    m.commit(); m.close()
    etl.construir()

    # Sheets con su estructura y la historia del reporte diario
    h = hojas()
    for (libro, pestana), columnas in PESTANAS.items():
        h.crear_pestana(libro, pestana, columnas)
    h.reemplazar_datos("lista_produccion", "lista", lista_inicial.reset_index(drop=True))
    hist = respuestas[respuestas["fecha_completado"] < CORTE.isoformat()].copy()
    hist["flujo"] = hist["flujo"].map(config.CFG["reglas"]["codigos_flujo"])
    rep = hist.groupby(["fecha_completado", "flujo"], as_index=False)["correcta"].agg(tareas="count", correctas="sum")
    rep["accuracy"] = (100 * rep["correctas"] / rep["tareas"]).round(2)
    rep = rep.rename(columns={"fecha_completado": "fecha"})[PESTANAS[("reporte_diario", "reporte")]]
    h.reemplazar_datos("reporte_diario", "reporte", rep)

    config.fijar_fallas([])
    print(f"Datos sintéticos listos en {config.ESTADO}")
    print(f"  respuestas: {len(respuestas):,} | flujo C: {len(flujo_c):,} | productividad: {len(productividad):,}")
    print(f"  etiquetas: {len(cat)} ({int(cat['excluida'].sum())} de la categoría excluida)")


if __name__ == "__main__":
    generar()
