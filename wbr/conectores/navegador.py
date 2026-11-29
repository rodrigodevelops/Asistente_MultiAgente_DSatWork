"""Navegador automatizado (Playwright) para los sistemas sin API.

Opera el portal igual que una persona: inicia sesión, llena filtros, presiona
"Aplicar", descarga el CSV con "Exportar" y presiona los botones de las apps ETL.
En la adopción se cambian la URL y los selectores por los de los sistemas reales;
la sesión se reutiliza desde el perfil del navegador del analista y las
credenciales nunca pasan por el LLM.
"""
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from wbr.config import CFG


class ErrorSesion(Exception):
    pass


class Portal:
    def __init__(self):
        self.url = CFG["portal_url"]
        self._pw = self._browser = self.page = None

    def __enter__(self):
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=CFG.get("navegador_headless", True))
        ctx = self._browser.new_context(accept_downloads=True)
        self.page = ctx.new_page()
        self.page.set_default_timeout(30000)
        return self

    def __exit__(self, *a):
        try:
            self._browser.close()
        finally:
            self._pw.stop()

    def _ir(self, ruta):
        self.page.goto(self.url + ruta)
        if "/login" in self.page.url:
            self.iniciar_sesion(ruta)

    def iniciar_sesion(self, ruta="/"):
        if "/login" not in self.page.url:
            self.page.goto(self.url + "/login?next=" + ruta)
        self.page.fill("#usuario", CFG["portal_usuario"])
        self.page.fill("#clave", CFG["portal_clave"])
        self.page.click("#entrar")
        if self.page.locator("#error").count() and self.page.inner_text("#error").strip():
            raise ErrorSesion(self.page.inner_text("#error").strip())
        self.page.click("#autorizar")
        self.page.wait_for_load_state()
        return {"sesion": "activa"}

    def descargar(self, tabla: str, filtros: dict, destino: Path) -> dict:
        """Abre la tabla, aplica los filtros, exporta el CSV y lo guarda en `destino`."""
        self._ir(f"/{tabla}")
        if filtros:
            for campo, valor in filtros.items():
                el = self.page.locator(f"#{campo}")
                if el.evaluate("e => e.tagName") == "SELECT":
                    el.select_option(str(valor))
                else:
                    el.fill(str(valor))
            self.page.click("#aplicar")
            self.page.wait_for_load_state()
        with self.page.expect_download() as info:
            self.page.click("#exportar")
        destino.parent.mkdir(parents=True, exist_ok=True)
        info.value.save_as(destino)
        return {"archivo": str(destino), "bytes": destino.stat().st_size}

    def etl_cargar(self, app: str) -> str:
        self._ir("/etl")
        self.page.select_option("#app", app)
        self.page.click("#cargar")
        self.page.wait_for_load_state()
        texto = self.page.inner_text("#resultado")
        if texto.startswith("Error"):
            raise RuntimeError(texto)
        return texto

    def etl_construir(self, tiempo_max_s: int) -> dict:
        """Presiona "Construir modelo" y espera a que termine (no avanza antes)."""
        self._ir("/etl")
        self.page.click("#construir")
        self.page.wait_for_load_state()
        t0 = time.time()
        while time.time() - t0 < tiempo_max_s:
            self.page.goto(self.url + "/etl")  # GET: consultar el estado sin reenviar el formulario
            estado = self.page.inner_text("#estado").strip()
            if estado in ("terminado", "error"):
                return {"estado": estado, "detalle": self.page.inner_text("#detalle").strip(),
                        "espera_s": round(time.time() - t0, 1)}
            time.sleep(1)
        return {"estado": "tiempo_agotado", "espera_s": round(time.time() - t0, 1)}
