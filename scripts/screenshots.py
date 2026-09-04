"""Capture UI screenshots with Playwright for design review.

Usage: py -3.14 scripts/screenshots.py [--base http://127.0.0.1:8765] [--out shots]
Assumes the API is running with at least one catalyst run and one watchlist item.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]


async def shoot(base: str, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        for scheme in ("dark", "light"):
            for label, width, height in (("desktop", 1280, 860), ("mobile", 390, 844)):
                ctx = await browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme, device_scale_factor=1)
                page = await ctx.new_page()
                tag = f"{scheme}-{label}"

                await page.goto(f"{base}/#/catalysts", wait_until="networkidle")
                await page.wait_for_timeout(800)
                await page.screenshot(path=str(out / f"catalysts-{tag}.png"), full_page=True)

                await page.goto(f"{base}/#/watchlist", wait_until="networkidle")
                await page.wait_for_timeout(1200)
                await page.screenshot(path=str(out / f"watchlist-{tag}.png"), full_page=True)
                rows = page.locator("table.table tr.click")
                if await rows.count():
                    await rows.first.click()
                    await page.wait_for_timeout(500)
                    await page.screenshot(path=str(out / f"drawer-{tag}.png"), full_page=False)
                    await page.keyboard.press("Escape")
                    link = page.locator("a[href^='#/research/']").first
                    href = await link.get_attribute("href")
                    await page.goto(f"{base}/{href}", wait_until="networkidle")
                    await page.wait_for_timeout(1500)
                    await page.screenshot(path=str(out / f"research-{tag}.png"), full_page=True)
                await ctx.close()
        await browser.close()
    print(f"saved to {out}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--out", default=str(ROOT / "shots"))
    args = parser.parse_args()
    asyncio.run(shoot(args.base.rstrip("/"), Path(args.out)))


if __name__ == "__main__":
    main()
