"""Línea de comandos del sistema (la usa el panel y sirve para pruebas).

  python -m wbr.cli nueva --fecha 2026-09-07          crea y ejecuta una corrida
  python -m wbr.cli avanzar --corrida 1               continúa una corrida
  python -m wbr.cli decidir --escalamiento 3 --decision continuar|reintentar|aprobar|rechazar|cancelar [--texto ...]
  python -m wbr.cli consulta --corrida 1 --agente validacion --texto "¿qué encontraste?"
"""
import argparse
import json
from datetime import date

from wbr import orquestador


def main():
    p = argparse.ArgumentParser()
    s = p.add_subparsers(dest="cmd", required=True)
    n = s.add_parser("nueva"); n.add_argument("--fecha", required=True); n.add_argument("--nota", default="")
    a = s.add_parser("avanzar"); a.add_argument("--corrida", type=int, required=True)
    d = s.add_parser("decidir"); d.add_argument("--escalamiento", type=int, required=True); d.add_argument("--decision", required=True)
    d.add_argument("--texto", default=""); d.add_argument("--nota", default="")
    q = s.add_parser("consulta"); q.add_argument("--corrida", type=int, required=True); q.add_argument("--agente", required=True)
    q.add_argument("--texto", required=True)
    s.add_parser("probar_llm")
    args = p.parse_args()

    if args.cmd == "nueva":
        cid = orquestador.nueva_corrida(date.fromisoformat(args.fecha), args.nota)
        r = {"corrida": cid, **orquestador.avanzar(cid)}
    elif args.cmd == "avanzar":
        r = orquestador.avanzar(args.corrida)
    elif args.cmd == "decidir":
        r = orquestador.decidir(args.escalamiento, args.decision, args.nota, args.texto)
    elif args.cmd == "probar_llm":
        r = probar_llm()
    else:
        c = orquestador.Corrida(args.corrida)
        r = getattr(c, args.agente).responder_consulta(args.texto)
    print(json.dumps(r, ensure_ascii=False))


def probar_llm():
    """Verifica la conexión con el proveedor configurado y, en Gemini, sugiere modelos si el configurado no existe."""
    import os
    from wbr.llm import LLM, LLMNoDisponible, listar_modelos_gemini
    llm = LLM()
    r = {"proveedor": llm.proveedor, "modelo": llm.modelo}
    if llm.proveedor == "gemini":
        r["clave_encontrada"] = bool(os.environ.get("GEMINI_API_KEY"))
    try:
        x = llm.generar("responder_consulta", {"datos": ["conectado"]}, "prueba", "probar la conexión",
                        "Responde solo con la palabra: conectado")
        r.update(estado="ok", respuesta=x["texto"][:80], tokens=x["tokens_entrada"] + x["tokens_salida"])
    except LLMNoDisponible as e:
        r.update(estado="error", error=str(e))
        if llm.proveedor == "gemini" and r.get("clave_encontrada"):
            try:
                r["modelos_disponibles"] = [m for m in listar_modelos_gemini() if "flash" in m][:15]
                r["sugerencia"] = "Ponga uno de estos modelos en config.json -> llm.modelo"
            except Exception as e2:  # noqa: BLE001
                r["error_listando_modelos"] = str(e2)[:200]
    return r


if __name__ == "__main__":
    main()
