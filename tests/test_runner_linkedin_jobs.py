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
    monkeypatch.setattr(discover, "discover", blocked)
    monkeypatch.setattr(linkedin_jobs, "discover_with_session", lambda q: calls.append(q.keywords) or ["tarjeta"])
    with pytest.raises(discover.BlockedError):  # sin «sesion = true», la pausa de siempre
        linkedin_jobs.Source.discover(Search("desarrollador", "Colombia", 1, True, "linkedin", False))
    assert linkedin_jobs.Source.discover(Search("desarrollador", "Colombia", 1, True, "linkedin", True)) == ["tarjeta"]
    assert calls == ["desarrollador"]
    monkeypatch.setattr(discover, "discover", lambda q: ["pública"])  # si la pública responde, no se abre el navegador
    assert linkedin_jobs.Source.discover(Search("desarrollador", "Colombia", 1, True, "linkedin", True)) == ["pública"]
    assert calls == ["desarrollador"]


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
