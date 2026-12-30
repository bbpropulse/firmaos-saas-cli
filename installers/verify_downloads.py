"""Check the public installation guide without signing in or executing a download."""

import sys

from package import OUTPUT
from package import main as build_installers
from playwright.sync_api import expect, sync_playwright

PORTAL = "https://app.firmaos.com.br/cli"
RELEASES = "https://github.com/bbpropulse/firmaos-saas-cli/releases/download"
FILES = {
    "Windows": "instalar-windows.cmd",
    "macOS": "instalar-macos.command",
    "Linux": "instalar-linux.sh",
}


def verify(name: str):
    build_installers()
    with sync_playwright() as playwright:
        browser = getattr(playwright, name).launch()
        try:
            page = browser.new_page(accept_downloads=True, locale="pt-BR")
            response = page.goto(PORTAL)
            if not response or not response.ok or page.url != PORTAL:
                raise RuntimeError("Guia público indisponível.")
            button = page.get_by_role("link", name="Baixar para", exact=False)
            for system, filename in FILES.items():
                page.locator(".picker label").filter(has_text=system).click()
                expect(button).to_have_text(f"Baixar para {system}")
                expect(button).to_have_attribute("href", f"{RELEASES}/v1.5.0/{filename}")
                with page.expect_download() as event:
                    button.click()
                download = event.value
                if download.suggested_filename != filename:
                    raise RuntimeError(f"Nome inesperado para {system}")
                if download.path().read_bytes() != (OUTPUT / filename).read_bytes():
                    raise RuntimeError(f"O conteúdo de {filename} diverge do repositório")
                print(f"{name} · {system} · {filename} conferido")
            expect(page.locator('link[rel="canonical"]')).to_have_attribute("href", PORTAL)
        finally:
            browser.close()


if __name__ == "__main__":
    verify(sys.argv[1])
