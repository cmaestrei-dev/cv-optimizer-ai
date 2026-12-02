"""Búsqueda de empleos de LinkedIn con la sesión del bot (decisión del dueño, 2026-12-01: «sí, pocas al día»).

La búsqueda pública (`discover`) responde 429 desde la conexión del dueño desde el 2026-11-18. Con `sesion = true` en
una `[[busqueda]]` de LinkedIn, y solo si la pública frena, el bot abre su propio navegador (la sesión que la persona
inició ahí) y lee la primera página de resultados con «Solicitud sencilla». Nada de clics: solo lee las tarjetas, cuyo
id va en `componentkey="job-card-component-ref-<id>"`. El texto de cada oferta sale después de su página pública. Ante
una verificación de LinkedIn se detiene (la búsqueda queda en pausa y la cuenta no se toca).
"""

import time
from collections.abc import Callable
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


MAX_TEXTS = 8  # ofertas que se abren por búsqueda (las que pasan los filtros); las demás esperan a otra vuelta

# La descripción en la página de la oferta con sesión: lo que sigue a «Acerca del empleo» (o «About the job»).
_DESCRIPTION_JS = """() => {
    const heads = [...document.querySelectorAll('h1, h2, h3, h4, span, div')].filter(e => e.children.length === 0
        && /^(Acerca del empleo|About the job)$/i.test((e.innerText || '').trim()));
    for (const h of heads) {
        let box = h.parentElement;
        for (let i = 0; box && i < 4 && (box.innerText || '').trim().length < 200; i++) box = box.parentElement;
        const text = (box && box.innerText || '').replace(/^\\s*(Acerca del empleo|About the job)\\s*/i, '').trim();
        if (text.length >= 200) return text;
    }
    return '';
}"""


def read_description(page, job_id: str, *, wait: float = 4) -> str:
    """El texto de una oferta, abierto con la sesión del bot (la página pública también responde 429; 2026-12-01)."""
    from runner.linkedin_posts import challenged

    page.goto(f"https://www.linkedin.com/jobs/view/{job_id}/", wait_until="domcontentloaded")
    time.sleep(wait)
    if challenged(page):
        raise BlockedError("LinkedIn pidió iniciar sesión o una verificación al abrir una oferta")
    more = page.get_by_role("button", name=re_more()).first
    if more.count():  # «… más»: el texto completo
        try:
            more.click(timeout=3000)
            time.sleep(0.8)
        except Exception:  # noqa: BLE001 — sin el «más» queda el texto visible
            pass
    return page.evaluate(_DESCRIPTION_JS) or ""


def read_offer(page, job_id: str) -> tuple[Card | None, str]:
    """Cargo, empresa y texto de una oferta con la sesión del bot. El título de la página es «Cargo | Empresa | LinkedIn»
    (para las enlazadas en publicaciones, cuya página pública también responde 429)."""
    text = read_description(page, job_id)
    parts = [x.strip() for x in (page.title() or "").split("|")]
    if not text or len(parts) < 2:
        return None, text
    return Card(job_id, parts[0], parts[1] if parts[1] != "LinkedIn" else "", "", None), text


def re_more():
    import re

    return re.compile(r"^(… ?más|ver más|mostrar más|… ?more|see more|show more)$", re.I)


def discover_with_session(query: Search, keep: Callable[[Card], bool] = lambda card: True,
                          max_texts: int = MAX_TEXTS) -> tuple[list[Card], dict[str, str]]:
    """La primera página de resultados con el navegador del bot y, de las que pasan `keep` (los filtros del bot), el
    texto de hasta `max_texts`. Devuelve las tarjetas (las que no pasan, para que el bot las marque; las que pasan,
    solo si se leyó su texto) y los textos por id."""
    from playwright.sync_api import sync_playwright

    from runner import browser

    texts: dict[str, str] = {}
    kept: list[Card] = []
    with sync_playwright() as p:
        context = browser.open_context(p)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(60_000)
            for card in search(page, query):
                if not keep(card):
                    kept.append(card)
                    continue
                if len(texts) >= max_texts:
                    continue  # otra vuelta: no se marca como vista
                public.pause(2, 4)
                if text := read_description(page, card.job_id):
                    texts[card.job_id] = text
                    kept.append(card)
        finally:
            context.close()
    return kept, texts


class Source:
    """El portal «linkedin» del bot: la búsqueda pública y, si frena y la búsqueda lo permite, la de la sesión, que
    también lee el texto de las ofertas que pasan los filtros (`keep`)."""

    def __init__(self, keep: Callable[[Card], bool] = lambda card: True, max_texts: int = MAX_TEXTS):
        self.keep, self.max_texts, self.texts = keep, max_texts, {}

    def discover(self, query: Search) -> list[Card]:
        try:
            return public.discover(query)
        except BlockedError:
            if not query.session:
                raise
            cards, texts = discover_with_session(query, self.keep, self.max_texts)
            self.texts.update(texts)
            return cards

    def posting_text(self, card: Card) -> str:
        if card.job_id in self.texts:
            return self.texts[card.job_id]
        return public.posting_text(card)
