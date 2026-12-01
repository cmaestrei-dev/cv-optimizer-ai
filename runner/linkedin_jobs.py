"""Búsqueda de empleos de LinkedIn con la sesión del bot (decisión del dueño, 2026-12-01: «sí, pocas al día»).

La búsqueda pública (`discover`) responde 429 desde la conexión del dueño desde el 2026-11-18. Con `sesion = true` en
una `[[busqueda]]` de LinkedIn, y solo si la pública frena, el bot abre su propio navegador (la sesión que la persona
inició ahí) y lee la primera página de resultados con «Solicitud sencilla». Nada de clics: solo lee las tarjetas, cuyo
id va en `componentkey="job-card-component-ref-<id>"`. El texto de cada oferta sale después de su página pública. Ante
una verificación de LinkedIn se detiene (la búsqueda queda en pausa y la cuenta no se toca).
"""

import time
from urllib.parse import quote, urlencode

from runner import discover as public  # «discover» es también el nombre del método de Source
from runner.config import Search
from runner.discover import BlockedError, Card

SEARCH_URL = "https://www.linkedin.com/jobs/search/?"
CARD_PREFIX = "job-card-component-ref-"
MAX_CARDS = 25  # la primera página

_CARDS_JS = """prefix => { const seen = new Map();
    for (const e of document.querySelectorAll('[componentkey^="' + prefix + '"]')) {
        const id = e.getAttribute('componentkey').slice(prefix.length);
        if (!/^\\d{8,}$/.test(id) || seen.has(id)) continue;
        seen.set(id, (e.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean));
    }
    return [...seen.entries()]; }"""


def search_url(search: Search) -> str:
    where = {"geoId": search.geo_id} if search.geo_id else {"location": search.place.strip()}
    params = {"keywords": search.keywords, **where, "f_TPR": f"r{search.days * 86400}", "sortBy": "DD"}
    if search.easy_apply:
        params["f_AL"] = "true"
    return SEARCH_URL + urlencode(params, quote_via=quote)


def card_from(job_id: str, lines: list[str]) -> Card:
    """Cargo, empresa y lugar de una tarjeta. La tarjeta repite el cargo (para lectores de pantalla) y lo antecede de
    «Seleccionado,» si es la abierta; lo demás (insignias, «hace 2 días», «Solicitud sencilla») no se usa."""
    rows = [line.removeprefix("Seleccionado,").strip() for line in lines]
    rows = [r.replace("(Empleo verificado)", "").replace("(empleo verificado)", "").strip() for r in rows]
    unique: list[str] = []
    for row in rows:
        if row and row not in unique:
            unique.append(row)
    title = unique[0] if unique else ""
    company = unique[1] if len(unique) > 1 else ""
    place = unique[2] if len(unique) > 2 else ""
    return Card(job_id, title, company, place, None)


def read_cards(page) -> list[Card]:
    return [card_from(job_id, lines) for job_id, lines in page.evaluate(_CARDS_JS, CARD_PREFIX)][:MAX_CARDS]


def search(page, query: Search, *, wait: float = 8) -> list[Card]:
    from runner.linkedin_posts import challenged

    page.goto(search_url(query), wait_until="domcontentloaded")
    time.sleep(wait)
    if challenged(page):
        raise BlockedError("LinkedIn pidió iniciar sesión o una verificación en la búsqueda de empleos")
    return read_cards(page)


def discover_with_session(query: Search) -> list[Card]:
    """La primera página de resultados, con el navegador del bot (una apertura por búsqueda)."""
    from playwright.sync_api import sync_playwright

    from runner import browser

    with sync_playwright() as p:
        context = browser.open_context(p)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(60_000)
            return search(page, query)
        finally:
            context.close()


class Source:
    """El portal «linkedin» del bot: la búsqueda pública y, si frena y la búsqueda lo permite, la de la sesión."""

    @staticmethod
    def discover(query: Search) -> list[Card]:
        try:
            return public.discover(query)
        except BlockedError:
            if not query.session:
                raise
            return discover_with_session(query)

    @staticmethod
    def posting_text(card: Card) -> str:
        return public.posting_text(card)
