"""Postular en Workday en lote (pedido del dueño, 2026-11-28) contra una imitación con lo observado en Unisys: listas de
botón, «¿Cómo nos ha conocido?» de dos niveles, fechas por teclado, el estudio que el autocompletado lee mal y «Enviar»
en la revisión. Sin red: Playwright sirve la imitación."""

import json
import re
from pathlib import Path

import pytest

from runner import workday_apply as wd

playwright = pytest.importorskip("playwright.sync_api")

PAGE = (Path(__file__).parent / "fixtures" / "workday.html").read_text(encoding="utf-8")
OFFER = "https://acme.wd1.myworkdayjobs.com/es/Acme/job/Bogota/Agente-de-soporte_REQ1?sesion=1"
PROFILE = {
    "experiences": [
        {"role": "Desarrollador Fullstack", "company": "El Arte de Nicolás", "period_text": "mayo de 2026 - Presente",
         "country": "Colombia", "achievements": [{"text": "Pagos: integré la pasarela Wompi con webhooks firmados."},
                                                 {"text": "Desarrollé el panel de administración con React."}]},
        {"role": "Analista Ciberseguridad Jr", "company": "Equimat", "period_text": "enero de 2026 - abril de 2026",
         "country": "Colombia", "achievements": [{"text": "Contuve una intrusión."}]},
    ],
    "education": [
        {"title": "Ingeniería de Sistemas", "institution": "Universidad de Cartagena", "period_text": "2022 – 2027"},
        {"title": "Programación Con Ruby", "institution": "Código Facilito", "period_text": "2025"},  # curso: no va
        {"title": "Aspectos básicos de la asistencia técnica", "institution": "Google", "period_text": "2024"},  # tampoco
        {"title": "Técnico Profesional en Desarrollo de Software", "institution": "Universidad Autónoma de Bucaramanga",
         "period_text": "2021 - 2022"},
    ],
}
PERSON = wd.Person("Camilo Andres", "Maestre", "Iglesias", "Cr 83B, barrio Los Alpes", "Cartagena", "+57 300 000 0000",
                   "https://www.linkedin.com/in/camilo", "https://github.com/camilo", "A2", postal="130010", region="Bolívar")
APPLIED = ('<header><button id="accountSettingsButton">camilo@example.com</button></header><div data-automation-id="jobPostingPage">'
           "<h2>Agente de soporte</h2><p>Solicitó este puesto el 28 de noviembre de 2026. Consulta de solicitud</p></div>")
BANK = {"legally eligible to work": "Sí", "previously worked for our company": "No", "gender|genero": "Masculino (Male, hombre)"}


@pytest.fixture(scope="module")
def chromium():
    with playwright.sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True)
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Sin Chromium para Playwright: {e}")
        yield b
        b.close()


class FakeWorkday:
    def __init__(self):
        self.posts = []

    def handle(self, route, request):
        if request.method == "POST":
            self.posts.append(json.loads(request.post_data))
            return route.fulfill(status=200, body="{}")
        if self.posts and "/job/" in request.url:  # la oferta ya enviada, como la muestra Workday
            return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=APPLIED)
        return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PAGE)


def run(chromium, tmp_path, *, submit=True, bank=None, offer=OFFER, shot=None):
    fake = FakeWorkday()
    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.abort())
    page.route(re.compile(r"https://acme\.wd1\.myworkdayjobs\.com/.*"), fake.handle)
    cv = tmp_path / "Camilo_Maestre_Agente_de_soporte_Acme.pdf"
    cv.write_bytes(b"%PDF-1.4 prueba")
    try:
        result = wd.apply(page, offer, cv, lambda qs: {}, submit=submit, profile=PROFILE, person=PERSON,
                          overrides=BANK if bank is None else bank, source=["careers", "sitio web"], shot=shot)
    finally:
        page.close()
    return result, fake


def test_fills_every_step_from_the_profile_and_sends(chromium, tmp_path):
    # Lote del 2026-11-30: en Accenture el aviso «Comience su solicitud» tardó y el bot no encontró el formulario; en DXC
    # «¿Cómo nos ha conocido?» quedó vacío porque el bot vio «Colombia (+57)» del teléfono como si fuera su respuesta.
    result, fake = run(chromium, tmp_path, offer=OFFER + "&aviso=lento")
    assert result.status == "enviada", result
    (sent,) = fake.posts
    f = sent["fields"]
    assert (f["name--legalName--firstName"], f["name--legalName--secondaryLastName"]) == ("Camilo Andres", "Iglesias")
    assert (f["address--addressLine1"], f["phoneNumber--phoneNumber"]) == ("Cr 83B, barrio Los Alpes", "3000000000")
    assert sent["source"] == "Acme Careers Site" and sent["phoneType"] == "Mobile"
    # Accenture: código postal obligatorio, departamento y «¿Ha trabajado alguna vez para…?» → «No»
    assert (f["address--postalCode"], sent["region"], sent["previousWorker"]) == ("130010", "Bolívar", "No")
    # la experiencia sale del perfil (el autocompletado no la trae); el estudio mal leído se sobrescribe (sin los cursos)
    assert len(sent["work"]) == 2 and len(sent["edu"]) == 2
    assert [f[f"education-{n}--schoolName"] for n in sent["edu"]] == ["Universidad de Cartagena", "Universidad Autónoma de Bucaramanga"]
    first = sent["work"][0]
    assert f[f"workExperience-{first}--jobTitle"] == "Desarrollador Fullstack" and f[f"workExperience-{first}--currentlyWorkHere"] is True
    assert sent["dates"][f"workExperience-{first}--startDate"] == {"Month": "05", "Year": "2026"}
    assert f[f"workExperience-{first}--roleDescription"].startswith("Integré la pasarela Wompi")  # sin la etiqueta «Pagos:»
    second = sent["work"][1]
    assert sent["dates"][f"workExperience-{second}--endDate"] == {"Month": "04", "Year": "2026"}
    degrees = [f[f"education-{n}--degree"] for n in sent["edu"]]
    assert degrees == ["Bachelor's", "Associate Level Degree"]
    assert sent["dates"][f"education-{sent['edu'][0]}--lastYearAttended"] == {"Year": "2027"}
    assert sent["lang"] == {"read": "Low", "speak": "Low"}  # inglés A2
    assert sent["q"] == {"1": "Yes", "2": "No"} and sent["gender"] == "Male"
    assert f["termsAndConditions--acceptTermsAndAgreements"] is True and sent["resume"].endswith("Acme.pdf")


def test_dry_run_stops_at_review_and_missing_answers_never_send(chromium, tmp_path):
    dry, fake = run(chromium, tmp_path, submit=False, shot=tmp_path / "capturas" / "revision.png")
    assert dry.status == "revisada" and fake.posts == []
    assert (tmp_path / "capturas" / "revision.png").stat().st_size > 0  # lo que se habría enviado
    missing, fake = run(chromium, tmp_path, bank={})
    assert missing.status == "saltada" and fake.posts == []
    assert any("legally eligible" in q for q in missing.unanswered)


def test_names_and_login_page():
    assert wd.split_legal_name("Camilo Andres Maestre Iglesias") == ("Camilo Andres", "Maestre", "Iglesias")
    assert wd.split_legal_name("Ana Gómez") == ("Ana", "Gómez", "")
    from runner import watch

    assert watch.workday_login("https://unisys.wd5.myworkdayjobs.com/External") == "https://unisys.wd5.myworkdayjobs.com/es/External/login"
    assert watch.workday_login("https://accenture.wd103.myworkdayjobs.com/en-US/AccentureCareers") == (
        "https://accenture.wd103.myworkdayjobs.com/es/AccentureCareers/login")



def test_without_a_company_site_option_the_source_is_not_in_the_list(chromium, tmp_path):
    # Accenture (2026-11-30): «¿Cómo nos ha conocido?» no tiene «sitio de la empresa»; lo cierto es «Otros → No incluido
    # en la lista» (la vacante salió de su portal de empleos).
    result, fake = run(chromium, tmp_path, offer=OFFER + "&fuente=otros")
    assert result.status == "enviada", result
    assert fake.posts[0]["source"] == "No incluido en la lista"


def test_a_closed_offer_is_closed_even_without_the_account_in_the_header(chromium, tmp_path):
    # DXC (2026-11-30): en la página «no existe» no sale la cuenta, y el bot daba la sesión por cerrada.
    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.fulfill(
        status=200, content_type="text/html", body="<main><p>La página que busca no existe.</p></main>"))
    try:
        result = wd.apply(page, "https://acme.wd1.myworkdayjobs.com/es/Acme/job/X_REQ9", tmp_path / "cv.pdf", lambda qs: {},
                          submit=True, profile=PROFILE, person=PERSON, overrides=BANK, source=["careers"])
    finally:
        page.close()
    assert (result.status, result.detail) == ("saltada", wd.CLOSED)


def test_a_saved_draft_is_redone_from_my_information(chromium, tmp_path):
    # El ensayo del 2026-11-28 dejó un borrador en Unisys: la oferta muestra «Continuar con solicitud» (no «Solicitar»;
    # el quinto y sexto lote la dieron por cerrada) y Workday reanuda en un paso avanzado, con datos viejos. El bot vuelve
    # hasta «Mi información» y rehace todo antes de enviar.
    # Además, como Accenture (2026-11-30): el primer bloque de experiencia no se puede eliminar (se reutiliza: antes
    # quedaba repetido), el centro de estudios es un buscador y las titulaciones están en español.
    result, fake = run(chromium, tmp_path, offer=OFFER + "&borrador=1&escuela=lista")
    assert result.status == "enviada", result
    (sent,) = fake.posts
    f = sent["fields"]
    assert sent["work"] == [30, 31] and sent["source"] == "Acme Careers Site"
    assert (f["workExperience-30--companyName"], f["workExperience-30--currentlyWorkHere"]) == ("El Arte de Nicolás", True)
    assert (f["workExperience-31--companyName"], f["workExperience-31--currentlyWorkHere"]) == ("Equimat", False)
    assert sent["schools"] == ["Universidad de Cartagena", "Universidad Autónoma de Bucaramanga"]
    assert [f[f"education-{n}--degree"] for n in sent["edu"]] == [
        "Universitario/Licenciado/Estudios Superiores/Grado universitario", "Técnico universitario o Instituto técnico/ Diplomados"]
    assert sent["gender"] == "Male"  # el borrador decía «I donot wish to answer»; el banco manda
    # las preguntas tardan en dibujarse y el borrador traía «Yes» a «¿trabajaste antes para la empresa?»: el banco manda
    assert sent["q"]["2"] == "No"
    # las experiencias de ensayos anteriores se reutilizan (y la que sobra se borra) aunque el paso tarde en dibujarse:
    # no se suma otra copia
    assert 32 not in sent["work"]
    assert sent["fields"]["phoneNumber--phoneNumber"] == "3000000000"  # escrito con el teclado, también sobre el del borrador


def test_login_is_seen_as_workday_shows_it(chromium):
    # Primer lote real (2026-11-28): el dueño entró y el bot esperó 15 minutos; buscaba el botón de la cuenta por un
    # atributo que Workday no usa (es el id `accountSettingsButton`).
    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.abort())
    page.set_content('<header><button id="accountSettingsButton">camilo@example.com</button></header>')
    assert wd.logged_in(page)
    page.set_content('<header><button data-automation-id="utilityButtonSignIn">Conectar</button></header>')
    assert not wd.logged_in(page)
    page.close()
    # Tercer lote real: ya en «/userHome» la cabecera aún mostraba «Conectar». Esa página solo se abre tras entrar.
    from types import SimpleNamespace

    home = SimpleNamespace(url="https://unisys.wd5.myworkdayjobs.com/es/External/userHome", locator=lambda sel: SimpleNamespace(count=lambda: 0),
                           evaluate=lambda js: "https://unisys.wd5.myworkdayjobs.com/es/External/userHome")
    assert wd.logged_in(home)


def test_a_live_session_skips_the_login_and_an_expired_one_waits(chromium):
    # Cuarto lote real: el dueño llegó a «/userHome» en el último minuto. Si la sesión del navegador del bot sigue viva,
    # la página del candidato abre sin pedir nada; si no, Workday manda al inicio de sesión y el bot espera allí.
    def serve(alive):
        def handle(route, request):
            if "/userHome" in request.url and not alive:
                return route.fulfill(status=200, content_type="text/html",
                                     body="<script>location.replace(location.href.replace('/userHome', '/login'))</script>")
            return route.fulfill(status=200, content_type="text/html", body="<header></header>")
        return handle

    login = "https://acme.wd1.myworkdayjobs.com/es/Acme/login"
    for alive in (True, False):
        page = chromium.new_page()
        page.route("**/*", serve(alive))
        assert wd.wait_login(page, login, minutes=0) is alive
        assert ("/login" in page.url) is not alive
        page.close()


def test_waits_for_the_offer_before_calling_it_closed(chromium):
    # Quinto lote real (2026-11-28): con la sesión abierta, la cabecera cargó antes que la oferta y el bot buscó
    # «Postular» a los 5 s: dio por cerrada una oferta que la API pública mostraba abierta.
    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.abort())
    late = ("<header><button id='accountSettingsButton'>c@example.com</button></header><main></main><script>"
            "setTimeout(() => document.querySelector('main').innerHTML = '<div data-automation-id=\"jobPostingPage\">"
            "<a data-automation-id=\"adventureButton\">Postular</a></div>', 7000)</script>")
    page.set_content(late)
    assert wd._offer_state(page) == "abierta"
    page.set_content("<div data-automation-id='jobPostingPage'><p>Not available on weekends.</p>"
                     "<a data-automation-id='adventureButton'>Postular</a></div>")
    assert wd._offer_state(page) == "abierta"  # «not available» en la descripción no la cierra
    page.set_content("<div data-automation-id='jobPostingPage'><h2>Agente</h2></div>")
    assert wd._offer_state(page, grace=1) == "cerrada"
    page.set_content("<main><p>La página que busca no existe.</p></main>")
    assert wd._offer_state(page) == "cerrada"
    page.set_content("<header></header><main></main>")
    assert wd._offer_state(page, timeout=2) == ""
    page.close()


def test_a_course_is_never_a_degree_and_bank_answers_replace_a_draft():
    # Sexto lote real: «Aspectos básicos de la asistencia técnica» (un curso de Google) salía como título técnico.
    degree = lambda t: any(p.search(wd.normalize(t)) for p, _ in wd._YEAR_DEGREES)  # noqa: E731
    assert not degree("Aspectos básicos de la asistencia técnica")
    assert degree("Técnico Profesional en Desarrollo de Software") and degree("Técnica en Enfermería")
    assert degree("Título de tecnólogo en gestión") and degree("Ingeniería de Sistemas")
    assert wd._degree_options("Técnica en Enfermería")[0] == "associate"
    # Un borrador con otra respuesta en una lista que el banco sabe responder se corrige; sin respuesta del banco, se deja.
    bank = {"gender|genero": "Masculino (Male, hombre)"}
    field = {"tag": "BUTTON", "label": "Please select your gender", "value": "I donot wish to answer"}
    assert wd._stale(field, bank)
    assert not wd._stale({**field, "value": "Male"}, bank)
    assert not wd._stale({**field, "label": "Ethnicity"}, bank)


def test_a_review_without_the_phone_is_never_sent(chromium):
    # Con `fill`, Workday mostraba el número en «Mi información» y la revisión decía «Sin respuesta» (2026-11-29).
    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.abort())
    page.set_content('<div data-automation-id="applyFlowPage"><h3>Teléfono</h3><p>Sin respuesta</p></div>')
    assert wd._review_problems(page, wait=1) == ["Teléfono"]
    page.set_content('<div data-automation-id="applyFlowPage"><h3>Teléfono</h3><p>+573000000000 (Mobile)</p></div>')
    assert wd._review_problems(page, wait=1) == []
    page.close()


def test_without_a_known_notice_the_offer_confirms_the_send(chromium, tmp_path):
    # Primer envío real (Unisys, 2026-11-29): tras «Enviar» no salió un aviso conocido; la oferta sí decía «Solicitó
    # este puesto el …» y el bot la dio por error (había que registrarla a mano). Una oferta así tampoco es «cerrada».
    result, fake = run(chromium, tmp_path, offer=OFFER + "&silencio=1")
    assert result.status == "enviada" and "Solicitó" in result.detail and len(fake.posts) == 1
    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.abort())
    page.set_content(APPLIED)
    assert wd._offer_state(page) == "postulada"
    page.close()


def _site(name, portal="workday"):
    from types import SimpleNamespace

    return SimpleNamespace(name=name, portal=portal, apply=True, login_url=f"https://{name.lower()}.wd1.myworkdayjobs.com/es/X/login",
                           answers={}, signature="")


def test_batch_takes_several_workday_companies_or_all_of_them(monkeypatch):
    # Pedido del dueño (2026-11-30): Accenture, DXC y Kyndryl en una sola sentada, una pestaña por empresa.
    from runner import __main__ as cli
    from runner import config as cfg
    from runner import watch

    sites = [_site("Accenture"), _site("DXC"), _site("Kyndryl"), _site("Bancolombia", "successfactors")]
    monkeypatch.setattr(watch, "load_sites", lambda: sites)
    monkeypatch.setattr(cfg, "load", lambda: cfg.Config(api="http://127.0.0.1:9", token="t", mode="auto"))
    calls = []
    monkeypatch.setattr(cli, "_lote_workday", lambda api, conf, chosen, **kw: calls.append(([s.name for s in chosen], kw)) or 0)
    assert cli.main(["lote", "accenture", "dxc", "--prueba"]) == 0
    assert cli.main(["lote", "workday"]) == 0
    assert calls == [(["Accenture", "DXC"], {"submit": False, "limit": 0}), (["Accenture", "DXC", "Kyndryl"], {"submit": True, "limit": 0})]
    assert cli.main(["lote", "accenture", "bancolombia"]) == 2  # varias a la vez, solo de Workday
    assert cli.main(["lote", "accenture", "nadie"]) == 2


def test_each_company_is_applied_as_soon_as_its_tab_has_a_session(monkeypatch, tmp_path):
    import contextlib
    from types import SimpleNamespace

    import playwright.sync_api

    from runner import __main__ as cli
    from runner import browser
    from runner import config as cfg

    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    class Tab(SimpleNamespace):
        def set_default_timeout(self, ms):
            pass

    first = Tab(site="")
    context = SimpleNamespace(pages=[first], new_page=lambda: Tab(site=""), close=lambda: None)
    monkeypatch.setattr(browser, "open_context", lambda p: context)
    opened = []

    def open_login(tab, url):
        tab.site = url.split("//")[1].split(".")[0]
        opened.append(tab.site)
        return False

    polls = {"accenture": 6, "dxc": 2, "kyndryl": 10 ** 9}  # DXC entra primero; en Kyndryl nunca entra

    def logged_in(tab):
        polls[tab.site] -= 1
        return polls[tab.site] <= 0

    monkeypatch.setattr(wd, "open_login", open_login)
    monkeypatch.setattr(wd, "logged_in", logged_in)
    monkeypatch.setattr(cli, "_batch_ready", lambda api, state, site, limit=0: [(f"{site.name}:REQ1", {"cargo": f"Cargo {site.name}"})])
    applied = []
    monkeypatch.setattr(cli, "_batch_apply", lambda api, conf, state, site, tab, ready, submit:
                        applied.append((site.name, tab.site, submit)) or [(ready[0][1]["cargo"], "revisada")])
    conf = cfg.Config(api="http://127.0.0.1:9", token="t")
    assert cli._lote_workday(None, conf, [_site("Accenture"), _site("DXC"), _site("Kyndryl")], submit=False, minutes=0.05) == 0
    assert opened == ["accenture", "dxc", "kyndryl"]  # una pestaña por empresa, la primera es la que ya estaba
    assert applied == [("DXC", "dxc", False), ("Accenture", "accenture", False)]  # en el orden en que entró
