import asyncio
import os
import tempfile

from astrbot.api import logger
from playwright.async_api import async_playwright


class PlaywrightRenderer:
    def __init__(self):
        self._playwright = None
        self._browser = None
        self._lock = asyncio.Lock()

    async def _ensure_browser(self):
        if self._browser is not None:
            return
        async with self._lock:
            if self._browser is not None:
                return
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-setuid-sandbox"],
            )
            logger.info("AHU card renderer started")

    async def render_html(self, html: str, width: int = 760) -> str:
        await self._ensure_browser()
        context = await self._browser.new_context(
            viewport={"width": width, "height": 1},
            device_scale_factor=2,
        )
        page = await context.new_page()
        tmp_path = None
        try:
            await page.set_content(html, wait_until="networkidle")
            height = await page.evaluate(
                """() => {
                    const body = document.body;
                    const html = document.documentElement;
                    return Math.max(
                        body.scrollHeight, body.offsetHeight,
                        html.clientHeight, html.scrollHeight, html.offsetHeight
                    );
                }"""
            )
            await page.set_viewport_size({"width": width, "height": int(height)})
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = tmp.name
            await page.screenshot(path=tmp_path, full_page=True)
            return tmp_path
        except Exception:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise
        finally:
            await page.close()
            await context.close()

    async def cleanup(self):
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None


renderer = PlaywrightRenderer()

