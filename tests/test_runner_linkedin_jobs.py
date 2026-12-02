"""Búsqueda de empleos de LinkedIn con la sesión del bot (2026-12-01): la pública frena (429) desde la conexión del
dueño; con `sesion = true` el bot lee la primera página de su búsqueda con sesión, sin clics (sin red)."""

import pytest

from runner import config as cfg
from runner import discover, linkedin_jobs
from runner.config import Search

playwright = pytest.importorskip("playwright.sync_api")

# Como la búsqueda real (2026-12-01): cada tarjeta lleva el id en `componentkey`, repite el cargo y la abierta empieza
# por «Seleccionado,».
RESULTS = """<html><body><ul>
<li><div componentkey="job-card-component-ref-4487941663"><p>Seleccionado, Junior Software Engineer (empleo verificado)</p>
<p>Junior Software Engineer</p><p>Sezzle</p><p>Bogotá (En remoto)</p><p>hace 7 horas · Solicitud sencilla</p></div>
<div componentkey="job-card-component-ref-4487941663"><p>Junior Software Engineer</p></div></li>
<li><div componentkey="job-card-component-ref-4494629954"><p>Junior React Developer - Remote Work</p>
<p>Junior React Developer - Remote Work</p><p>INDI Staffing Services</p><p>Colombia (En remoto)</p></div></li>
<li><div componentkey="job-card-component-ref-promo"><p>Anuncio</p></div></li>
</ul></body></html>"""


@pytest.fixture(scope="module")
def chromium():
    with playwright.sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True)
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Sin Chromium para Playwright: {e}")
        yield b
        b.close()


def test_the_cards_give_id_title_company_and_place(chromium):
    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.abort())
    page.set_content(RESULTS)
    try:
        cards = linkedin_jobs.read_cards(page)
    finally:
        page.close()
    assert [(c.job_id, c.title, c.company, c.place) for c in cards] == [
        ("4487941663", "Junior Software Engineer", "Sezzle", "Bogotá (En remoto)"),
        ("4494629954", "Junior React Developer - Remote Work", "INDI Staffing Services", "Colombia (En remoto)")]
    assert cards[0].url.endswith("/jobs/view/4487941663")


def test_the_search_url_uses_the_country_easy_apply_and_the_last_day():
    url = linkedin_jobs.search_url(Search("desarrollador junior", "Colombia", 1, True, "linkedin", True))
    assert "keywords=desarrollador%20junior" in url and "geoId=100876405" in url
    assert "f_AL=true" in url and "f_TPR=r86400" in url and "sortBy=DD" in url


def test_the_session_search_runs_only_when_the_public_one_is_blocked_and_allowed(monkeypatch):
    def blocked(query):
        raise discover.BlockedError("LinkedIn frenó las peticiones (HTTP 429).")

    calls = []
    card = discover.Card("4487941663", "Junior Software Engineer", "Sezzle", "Bogotá", None)
    monkeypatch.setattr(discover, "discover", blocked)
    monkeypatch.setattr(linkedin_jobs, "discover_with_session",
                        lambda q, keep, max_texts: calls.append(q.keywords) or ([card], {card.job_id: "Texto de la oferta"}))
    with pytest.raises(discover.BlockedError):  # sin «sesion = true», la pausa de siempre
        linkedin_jobs.Source().discover(Search("desarrollador", "Colombia", 1, True, "linkedin", False))
    source = linkedin_jobs.Source()
    assert source.discover(Search("desarrollador", "Colombia", 1, True, "linkedin", True)) == [card]
    assert calls == ["desarrollador"]
    # el texto ya leído con la sesión no va a la página pública (que también responde 429, 2026-12-01)
    monkeypatch.setattr(discover, "posting_text", lambda c: (_ for _ in ()).throw(AssertionError("pública")))
    assert source.posting_text(card) == "Texto de la oferta"
    monkeypatch.setattr(discover, "discover", lambda q: ["pública"])  # si la pública responde, no se abre el navegador
    assert linkedin_jobs.Source().discover(Search("desarrollador", "Colombia", 1, True, "linkedin", True)) == ["pública"]
    assert calls == ["desarrollador"]


def test_only_offers_that_pass_the_filters_are_opened_and_at_most_a_few(monkeypatch):
    import contextlib
    from types import SimpleNamespace

    import playwright.sync_api

    from runner import browser

    cards = [discover.Card(str(4400000000 + n), f"Cargo {n}", "Acme", "Bogotá", None) for n in range(6)]
    page = SimpleNamespace(set_default_timeout=lambda ms: None)
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(browser, "open_context", lambda p: SimpleNamespace(pages=[page], close=lambda: None))
    monkeypatch.setattr(linkedin_jobs, "search", lambda pg, q: cards)
    monkeypatch.setattr(discover, "pause", lambda low=0, high=0: None)
    opened = []
    monkeypatch.setattr(linkedin_jobs, "read_description", lambda pg, job_id: opened.append(job_id) or f"texto {job_id}")
    keep = lambda c: c.title != "Cargo 1"  # noqa: E731 — «Cargo 1» no pasa los filtros (p. ej. «senior»)
    kept, texts = linkedin_jobs.discover_with_session(Search("x", "Colombia", 1, True, "linkedin", True), keep, max_texts=3)
    assert opened == ["4400000000", "4400000002", "4400000003"]  # la excluida no se abre; solo 3
    assert [c.title for c in kept] == ["Cargo 0", "Cargo 1", "Cargo 2", "Cargo 3"]  # 4 y 5 esperan a otra vuelta
    assert set(texts) == set(opened)


def test_the_description_follows_about_the_job(chromium):
    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.abort())
    body = "Buscamos desarrollador junior con React y Node. " * 8
    page.set_content(f"<main><h1>Junior Developer</h1><section><h2>Acerca del empleo</h2><div><p>{body}</p></div></section>"
                     "<section><h2>Personas con las que puedes hablar</h2></section></main>")
    try:
        assert page.evaluate(linkedin_jobs._DESCRIPTION_JS).startswith("Buscamos desarrollador junior con React")
    finally:
        page.close()


def test_sesion_is_read_only_for_linkedin_searches(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "TOKEN_FILE", tmp_path / "token")
    (tmp_path / "token").write_text("cvb_prueba", encoding="utf-8")
    path = tmp_path / "config.toml"
    path.write_text('api = "https://x.run.app/api"\n'
                    '[[busqueda]]\nportal = "linkedin"\npalabras = "desarrollador junior"\nlugar = "Colombia"\nsesion = true\n'
                    '[[busqueda]]\nportal = "computrabajo"\npalabras = "soporte"\nlugar = "Colombia"\ndias = 7\nsesion = true\n',
                    encoding="utf-8")
    linkedin, computrabajo = cfg.load(path).searches
    assert linkedin.session and not computrabajo.session
