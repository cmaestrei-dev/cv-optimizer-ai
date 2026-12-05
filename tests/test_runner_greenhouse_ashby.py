"""Postular en Greenhouse y Ashby (pedido del dueño, 2026-11-28) contra imitaciones de sus formularios reales (Clara y
Addi): listas react-select, CV en un campo oculto, ubicación con sugerencias, radios en `fieldset`, la casilla opcional
de «otras vacantes» y el reCAPTCHA invisible que deja su marco oculto. Sin red: Playwright intercepta todo."""

import json
import re

import pytest

from runner import ashby_apply as ashby
from runner import greenhouse_apply as gh

playwright = pytest.importorskip("playwright.sync_api")

CONTACT = {"full_name": "Camilo Andres Maestre", "email": "camilo@example.com", "phone": "+57 300 000 0000",
           "city": "Cartagena de Indias, Bolívar, Colombia", "linkedin_url": "https://www.linkedin.com/in/camilo",
           "github_url": "https://github.com/camilo"}
COVER = "Me motiva construir pagos confiables; integré Wompi con webhooks firmados."


@pytest.fixture(scope="module")
def chromium():
    with playwright.sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True)
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Sin Chromium para Playwright: {e}")
        yield b
        b.close()


@pytest.fixture
def cv(tmp_path):
    path = tmp_path / "Camilo_Maestre_SDET_Acme.pdf"
    path.write_bytes(b"%PDF-1.4 prueba")
    return path


def open_page(chromium, host: str, handler):
    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.abort())  # nada sale a la red
    page.route(re.compile(rf"https://{re.escape(host)}/.*"), handler)
    return page


# --- Greenhouse ---

GH_URL = "https://job-boards.greenhouse.io/acme/jobs/123"
GH_API = {"questions": [
    {"label": "First Name", "required": True, "fields": [{"name": "first_name", "type": "input_text"}]},
    {"label": "Email", "required": True, "fields": [{"name": "email", "type": "input_text"}]},
    {"label": "Resume/CV", "required": True, "fields": [{"name": "resume", "type": "input_file"}]},
    {"label": "LinkedIn Profile", "required": True, "fields": [{"name": "question_1", "type": "input_text"}]},
    {"label": "English Level", "required": True, "fields": [{"name": "question_2", "type": "multi_value_single_select",
                                                             "values": [{"label": "Basic", "value": 1},
                                                                        {"label": "Intermediate", "value": 2}]}]},
    {"label": "Why do you want to join Acme?", "required": True, "fields": [{"name": "question_3", "type": "textarea"}]},
    {"label": "Website", "required": False, "fields": [{"name": "question_4", "type": "input_text"}]},
    {"label": "Pronouns", "required": False, "fields": [{"name": "question_5", "type": "input_text"}]},
]}


def _select(field_id: str, label: str) -> str:
    return (f'<div class="select__control"><label for="{field_id}">{label}*</label>'
            f'<input id="{field_id}" class="select__input" aria-required="true"></div>')


GH_PAGE = f"""<html><body><h1>SDET</h1><form id="application-form">
  <label for="first_name">First Name*</label><input id="first_name" aria-required="true">
  <label for="last_name">Last Name*</label><input id="last_name" aria-required="true">
  <label for="email">Email*</label><input id="email" aria-required="true">
  {_select("country", "Country")}
  <label for="phone">Phone*</label><input id="phone" type="tel" aria-required="true">
  {_select("candidate-location", "Location (City)")}
  <div><button type="button">Attach</button><input type="file" id="resume" class="visually-hidden"><span id="resume-name"></span></div>
  <label for="question_1">LinkedIn Profile*</label><input id="question_1" aria-required="true">
  {_select("question_2", "English Level")}
  <label for="question_3">Why do you want to join Acme?*</label><textarea id="question_3" aria-required="true"></textarea>
  <label for="question_4">Website</label><input id="question_4">
  <label for="question_5">Pronouns</label><input id="question_5">
  <iframe title="recaptcha challenge" src="https://www.google.com/recaptcha/enterprise/bframe?k=x" style="visibility:hidden;width:400px;height:580px"></iframe>
  <button type="button" onclick="send()">Submit application</button>
</form>
<script>
  const OPTIONS = {{country: ['Colombia', 'Chile'], question_2: ['Basic', 'Intermediate'],
                   'candidate-location': ['Cartago, Valle del Cauca, Colombia', 'Cartagena, Murcia, España',
                                          'Cartagena, Bolívar, Colombia']}};
  // Como el buscador de lugares de Google: sugiere por la primera palabra, no por el texto exacto.
  const fits = (id, o, v) => id === 'candidate-location' ? o.toLowerCase().includes(v.toLowerCase().split(/[ ,]/)[0])
                                                         : o.toLowerCase().startsWith(v.toLowerCase());
  for (const id in OPTIONS) {{
    const box = document.getElementById(id), ctl = box.closest('.select__control');
    box.addEventListener('input', () => {{
      ctl.querySelectorAll('.select__option').forEach(o => o.remove());
      OPTIONS[id].filter(o => fits(id, o, box.value)).forEach(o => {{
        const d = document.createElement('div'); d.className = 'select__option'; d.textContent = o;
        d.onclick = () => {{ let s = ctl.querySelector('.select__single-value');
          if (!s) {{ s = document.createElement('div'); s.className = 'select__single-value'; ctl.appendChild(s); }}
          s.textContent = o; box.value = ''; ctl.querySelectorAll('.select__option').forEach(x => x.remove()); }};
        ctl.appendChild(d); }}); }}); }}
  document.getElementById('resume').onchange = e => document.getElementById('resume-name').textContent = e.target.files[0].name;
  async function send() {{
    const data = {{}};
    for (const e of document.querySelectorAll('#application-form input, #application-form textarea'))
      if (e.id && e.type !== 'file' && !e.classList.contains('select__input')) data[e.id] = e.value;
    for (const c of document.querySelectorAll('.select__control'))
      data[c.querySelector('input').id] = (c.querySelector('.select__single-value') || {{}}).textContent || '';
    data.resume = document.getElementById('resume').files[0].name;
    await fetch('/submit', {{method: 'POST', body: JSON.stringify(data)}});
    document.body.innerHTML = '<h1>Thank you for applying!</h1>';
  }}
</script></body></html>"""


class FakeGreenhouse:
    def __init__(self, page_html: str = GH_PAGE):
        self.page_html, self.posts = page_html, []

    def handle(self, route, request):
        if request.method == "POST":
            self.posts.append(json.loads(request.post_data))
            return route.fulfill(status=200, body="{}")
        return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=self.page_html)


def gh_answerer(questions):
    return {q.label: "A2" for q in questions if q.label == "English Level"}  # el «¿por qué?» no: va la carta


def test_greenhouse_fills_and_sends_with_this_vacancys_cv(chromium, cv):
    fake = FakeGreenhouse()
    page = open_page(chromium, "job-boards.greenhouse.io", fake.handle)
    result = gh.apply(page, GH_URL, cv, gh_answerer, submit=True, contact=CONTACT, overrides={},
                      cover=lambda: COVER, fetcher=lambda board, job: GH_API)
    assert result.status == "enviada", result
    (sent,) = fake.posts
    assert (sent["first_name"], sent["last_name"], sent["email"]) == ("Camilo", "Andres Maestre", "camilo@example.com")
    assert (sent["country"], sent["phone"], sent["resume"]) == ("Colombia", "+57 300 000 0000", cv.name)
    assert (sent["question_1"], sent["question_2"], sent["question_3"]) == (CONTACT["linkedin_url"], "Basic", COVER)
    assert sent["question_4"] == CONTACT["github_url"] and sent["question_5"] == ""  # lo opcional que no es del perfil, vacío
    assert sent["candidate-location"] == "Cartagena, Bolívar, Colombia"  # la sugerencia de su ciudad y su país


def test_greenhouse_does_not_send_without_the_city(chromium, cv):
    # «Location (City)» (Sezzle, 2026-12-05) no viene en la API y solo guarda una sugerencia elegida: sin ella no se envía.
    fake = FakeGreenhouse(GH_PAGE.replace("'Cartagena, Bolívar, Colombia'", "'Barranquilla, Atlántico, Colombia'")
                                 .replace("'Cartagena, Murcia, España',", ""))
    page = open_page(chromium, "job-boards.greenhouse.io", fake.handle)
    result = gh.apply(page, GH_URL, cv, gh_answerer, submit=True, contact=CONTACT, overrides={}, cover=lambda: COVER,
                      fetcher=lambda board, job: GH_API)
    assert result.status == "error" and "Location (City)" in result.detail and fake.posts == []


def test_greenhouse_does_not_take_the_offers_own_words_for_a_confirmation(chromium, cv):
    # Caso real (Sezzle, 2026-12-05): los pasos del proceso en la descripción dicen «Application submitted (you are here)»
    # y, al enviar, el formulario siguió a la vista pidiendo el código del correo. El bot lo dio por enviado.
    steps = "<h1>SDET</h1><ul><li>Application submitted (you are here)</li><li>Coding assessment</li></ul>"
    code = ("document.getElementById('application-form').insertAdjacentHTML('beforeend', "
            "'<p>A verification code was sent to your email. Enter the 8-character code</p><input maxlength=1>');")
    fake = FakeGreenhouse(GH_PAGE.replace("<h1>SDET</h1>", steps)
                                 .replace("document.body.innerHTML = '<h1>Thank you for applying!</h1>';", code))
    page = open_page(chromium, "job-boards.greenhouse.io", fake.handle)
    result = gh.apply(page, GH_URL, cv, gh_answerer, submit=True, contact=CONTACT, overrides={}, cover=lambda: COVER,
                      fetcher=lambda board, job: GH_API)
    assert result.status == "verificacion" and "código" in result.detail


def test_greenhouse_hands_over_a_form_that_needs_another_file(chromium, cv):
    # Caso real (Sezzle, 2026-12-05): la práctica exige el certificado de notas. El bot no lo tiene: la persona la envía
    # con el CV y las respuestas ya preparadas, sin que el bot abra el formulario.
    transcripts = {"label": "Please upload a copy of your unofficial university transcripts.", "required": True,
                   "fields": [{"name": "question_9", "type": "input_file"}]}
    fake = FakeGreenhouse()
    page = open_page(chromium, "job-boards.greenhouse.io", fake.handle)
    result = gh.apply(page, GH_URL, cv, gh_answerer, submit=True, contact=CONTACT, overrides={}, cover=lambda: COVER,
                      fetcher=lambda board, job: {"questions": GH_API["questions"] + [transcripts]})
    assert result.status == "saltada" and "transcripts" in result.follow_up and fake.posts == []
    assert result.answers["English Level"] == "Basic" and not result.unanswered  # no es una pregunta para el banco


def test_greenhouse_dry_run_missing_answers_and_closed_offers_never_send(chromium, cv):
    fake = FakeGreenhouse()
    page = open_page(chromium, "job-boards.greenhouse.io", fake.handle)
    dry = gh.apply(page, GH_URL, cv, gh_answerer, submit=False, contact=CONTACT, overrides={}, cover=lambda: COVER,
                   fetcher=lambda board, job: GH_API)
    assert dry.status == "revisada" and fake.posts == []
    missing = gh.apply(page, GH_URL, cv, lambda qs: {}, submit=True, contact=CONTACT, overrides={},
                       fetcher=lambda board, job: GH_API)
    assert missing.status == "saltada" and missing.unanswered == ["English Level", "Why do you want to join Acme?"]
    closed = gh.apply(page, GH_URL, cv, gh_answerer, submit=True, contact=CONTACT, overrides={}, fetcher=lambda b, j: None)
    assert closed.status == "saltada" and "ya no está publicada" in closed.detail and fake.posts == []


def test_greenhouse_stops_at_a_visible_captcha(chromium, cv):
    visible = GH_PAGE.replace("style=\"visibility:hidden;width:400px;height:580px\"", "style=\"width:400px;height:580px\"")
    fake = FakeGreenhouse(visible)
    page = open_page(chromium, "job-boards.greenhouse.io", fake.handle)
    result = gh.apply(page, GH_URL, cv, gh_answerer, submit=True, contact=CONTACT, overrides={}, cover=lambda: COVER,
                      fetcher=lambda board, job: GH_API)
    assert result.status == "verificacion" and fake.posts == []


def test_greenhouse_reads_the_api():
    assert gh.parse_url("https://job-boards.greenhouse.io/clara/jobs/5257408007") == ("clara", "5257408007")
    fields = gh.form_fields(GH_API)
    assert [f.name for f in fields] == ["question_1", "question_2", "question_3", "question_4", "question_5"]
    assert fields[1].options == ["Basic", "Intermediate"] and fields[1].required and not fields[3].required


# --- Ashby ---

ASHBY_URL = "https://jobs.ashbyhq.com/acme/6534a249-6193-479c-a60a-722a984311ef"


def _entry(title: str, inner: str, required: bool = True) -> str:
    cls = "ashby-application-form-question-title" + (" _required_f7cvd_91" if required else "")
    return f'<div class="ashby-application-form-field-entry"><label class="{cls}">{title}</label>{inner}</div>'


ASHBY_PAGE = f"""<html><body><h1>Frontend Engineer</h1><div id="form">
  {_entry("Name", '<input id="_systemfield_name" type="text">')}
  {_entry("Email", '<input id="_systemfield_email" type="email">')}
  {_entry("Phone", '<input id="uuid-phone" type="tel">')}
  {_entry("Location", '<input class="ashby-application-form-input-autocomplete"><div id="sug"></div>')}
  {_entry("Linkedin URL", '<input id="uuid-linkedin" type="text">')}
  {_entry("Resume", '<input id="_systemfield_resume" type="file"><span id="cv-name"></span>')}
  {_entry("What excites you about joining Acme?", '<textarea id="uuid-why"></textarea>')}
  <fieldset><label class="ashby-application-form-question-title _required_f7cvd_91">English level</label>
    <input type="radio" name="en" id="en-0" value="A1"><label for="en-0">A1 - Elementary</label>
    <input type="radio" name="en" id="en-1" value="A2"><label for="en-1">A2 - Pre Intermediate</label>
    <input type="radio" name="en" id="en-2" value="B1"><label for="en-2">B1 - Intermediate</label></fieldset>
  {_entry("Have you used an Acme product in the last six months?",
          '<input type="checkbox" style="display:none"><button type="button" onclick="used = this.textContent">Yes</button>'
          '<button type="button" onclick="used = this.textContent">No</button>')}
  <fieldset><p>Do you agree to allow Acme to contact you about job opportunities for up to 2 years?</p>
    <input type="checkbox" id="future" name="I agree"><label for="future">I agree</label></fieldset>
  <iframe src="https://www.google.com/recaptcha/api2/bframe?k=x" style="visibility:hidden;width:400px;height:580px"></iframe>
  <button type="button" onclick="send()">Submit Application</button>
</div>
<script>
  let used = null;  // como Kraken (2026-11-29): «Yes»/«No» en botones con una casilla escondida
  const loc = document.querySelector('.ashby-application-form-input-autocomplete');
  loc.addEventListener('input', () => {{
    const sug = document.getElementById('sug'); sug.innerHTML = '';
    for (const place of ['Cartagena, Murcia, Spain', 'Cartagena, Bolívar, Colombia'])
      if (loc.value && place.toLowerCase().startsWith(loc.value.toLowerCase())) {{
        const d = document.createElement('div'); d.setAttribute('role', 'option'); d.textContent = place;
        d.onclick = () => {{ loc.value = place; sug.innerHTML = ''; }}; sug.appendChild(d); }} }});
  document.getElementById('_systemfield_resume').onchange = e => {{
    document.getElementById('cv-name').textContent = e.target.files[0].name;
    // como Ashby: al leer el CV redibuja y agrega un bloque arriba, así que las posiciones cambian
    document.getElementById('form').insertAdjacentHTML('afterbegin',
      '<div class="ashby-application-form-field-entry"><label class="ashby-application-form-question-title">Autofill</label></div>');
  }};
  async function send() {{
    const data = {{name: document.getElementById('_systemfield_name').value, email: document.getElementById('_systemfield_email').value,
      phone: document.getElementById('uuid-phone').value, location: loc.value, linkedin: document.getElementById('uuid-linkedin').value,
      why: document.getElementById('uuid-why').value, english: (document.querySelector('input[name=en]:checked') || {{}}).value,
      future: document.getElementById('future').checked, cv: document.getElementById('_systemfield_resume').files[0].name, used}};
    await fetch('/submit', {{method: 'POST', body: JSON.stringify(data)}});
    document.body.innerHTML = '<div class="ashby-application-form-success-container">Thank you for applying</div>';
  }}
</script></body></html>"""


class FakeAshby(FakeGreenhouse):
    def __init__(self):
        super().__init__(ASHBY_PAGE)


def ashby_answerer(questions):
    answers = {"English level": "A2", "Have you used an Acme product in the last six months?": "No"}
    return {q.label: answers[q.label] for q in questions if q.label in answers}


def test_ashby_fills_and_sends_leaving_the_future_contact_box_alone(chromium, cv):
    fake = FakeAshby()
    page = open_page(chromium, "jobs.ashbyhq.com", fake.handle)
    result = ashby.apply(page, ASHBY_URL, cv, ashby_answerer, submit=True, contact=CONTACT, overrides={}, cover=lambda: COVER)
    assert result.status == "enviada", result
    (sent,) = fake.posts
    assert (sent["name"], sent["email"], sent["phone"]) == (CONTACT["full_name"], CONTACT["email"], CONTACT["phone"])
    assert sent["location"] == "Cartagena, Bolívar, Colombia"  # la de Colombia, no la de España
    assert (sent["linkedin"], sent["why"], sent["english"], sent["cv"]) == (CONTACT["linkedin_url"], COVER, "A2", cv.name)
    assert sent["future"] is False  # «otras vacantes por 2 años»: opcional, no se marca
    assert sent["used"] == "No"  # el botón, no la casilla escondida (antes: «list index out of range»)


def test_ashby_dry_run_and_missing_answers_never_send(chromium, cv):
    fake = FakeAshby()
    page = open_page(chromium, "jobs.ashbyhq.com", fake.handle)
    dry = ashby.apply(page, ASHBY_URL, cv, ashby_answerer, submit=False, contact=CONTACT, overrides={}, cover=lambda: COVER)
    assert dry.status == "revisada" and fake.posts == []
    missing = ashby.apply(page, ASHBY_URL, cv, lambda qs: {}, submit=True, contact=CONTACT, overrides={})
    assert missing.status == "saltada" and missing.unanswered == [
        "What excites you about joining Acme?", "English level", "Have you used an Acme product in the last six months?"]
    assert fake.posts == []
    assert ashby.application_url(ASHBY_URL) == ASHBY_URL + "/application"


def test_greenhouse_security_code_goes_to_the_person_with_the_answers_ready(chromium, cv):
    # Caso real (Clara, 2026-11-28): tras enviar, Greenhouse pidió un código del correo (su filtro antispam). El bot no lo
    # lee: la vacante pasa a la persona con el CV y las respuestas que ya preparó, para copiarlas.
    from runner import telegram

    code_page = GH_PAGE.replace("document.body.innerHTML = '<h1>Thank you for applying!</h1>';",
                                "document.body.innerHTML = '<p>Enter the 8-character security code sent to your email</p><input id=code>';")
    fake = FakeGreenhouse(code_page)
    page = open_page(chromium, "job-boards.greenhouse.io", fake.handle)
    result = gh.apply(page, GH_URL, cv, gh_answerer, submit=True, contact=CONTACT, overrides={}, cover=lambda: COVER,
                      fetcher=lambda board, job: GH_API)
    assert result.status == "verificacion" and "código" in result.detail
    assert result.answers["Why do you want to join Acme?"] == COVER and result.answers["English Level"] == "Basic"
    message = telegram.manual_message({"titulo": "SDET", "empresa": "Acme", "url": GH_URL, "nota": result.detail,
                                       "respuestas": "\n\n".join(f"• {q}\n{a}" for q, a in result.answers.items())})
    assert "Respuestas listas para copiar" in message and COVER in message


def test_linkedin_reads_where_apply_leads_without_opening_it(chromium):
    from runner import linkedin

    page = chromium.new_page()
    page.route("**/*", lambda route, request: route.abort())
    page.set_content("""<a href="https://www.linkedin.com/company/acme">Acme</a>
      <a aria-label="Solicitar en el sitio web de la empresa"
         href="https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fjob-boards%2Egreenhouse%2Eio%2Fcanonical%2Fjobs%2F4647417%3Fgh_src%3D1&urlhash=x">Solicitar</a>""")
    assert linkedin.external_target(page) == "https://job-boards.greenhouse.io/canonical/jobs/4647417?gh_src=1"
    page.set_content('<a href="/service-marketplace/create-project/">Solicitar evaluación</a>')
    assert linkedin.external_target(page) == ""
    page.close()


def test_a_linkedin_job_that_leads_to_ashby_or_greenhouse_is_applied_there(monkeypatch, tmp_path):
    from runner import __main__ as cli
    from runner.linkedin import ApplyResult

    class Api:
        def get(self, path):
            return {"contact": CONTACT}

        def post(self, path, body=None):
            return {"text": COVER}

    v = {"app": 7, "cv": str(tmp_path / "cv.pdf"), "url": "https://www.linkedin.com/jobs/view/1/"}
    externa = lambda target: ApplyResult("externa", "Sin «Solicitud sencilla»", target=target)  # noqa: E731
    monkeypatch.setattr(ashby, "apply", lambda page, url, cv, answerer, **k: ApplyResult("enviada", "Confirmada por Ashby"))
    sent = cli._apply_outside(None, externa(ASHBY_URL), v, api=Api(), answerer=lambda qs: {}, submit=True)
    assert sent.status == "enviada" and sent.target == ASHBY_URL
    code = ApplyResult("verificacion", "Greenhouse pide verificar tu correo con un código", answers={"Why?": COVER})
    monkeypatch.setattr(gh, "apply", lambda page, url, cv, answerer, **k: code)
    handed = cli._apply_outside(None, externa(GH_URL), v, api=Api(), answerer=lambda qs: {}, submit=True)
    assert handed.status == "externa" and GH_URL in handed.follow_up and handed.answers == {"Why?": COVER}  # no pausa LinkedIn
    other = cli._apply_outside(None, externa("https://careers.acme.com/jobs/9"), v, api=Api(), answerer=lambda qs: {}, submit=True)
    assert other.status == "externa" and "https://careers.acme.com/jobs/9" in other.follow_up


def test_a_form_that_forbids_ai_answers_goes_to_the_person(chromium, cv):
    # Caso real (Canonical, 2026-11-28): «I agree to use only my own words… the use of AI…». El bot escribe con IA: no
    # puede aceptar eso. La vacante pasa a la persona con el CV, sin tocar la página.
    own = {"questions": [*GH_API["questions"], {"label": "During this application process I agree to use only my own words. "
                                                         "I understand that plagiarism, the use of AI is not permitted",
                                                "required": True, "fields": [{"name": "question_9", "type": "multi_value_single_select",
                                                                              "values": [{"label": "Yes"}, {"label": "No"}]}]}]}
    page = open_page(chromium, "job-boards.greenhouse.io", FakeGreenhouse().handle)
    result = gh.apply(page, GH_URL, cv, gh_answerer, submit=True, contact=CONTACT, overrides={}, fetcher=lambda b, j: own)
    assert result.status == "saltada" and "sin IA" in result.follow_up and page.url == "about:blank"
    assert not gh.OWN_WORDS.search("To keep interviews seamless we use an AI Notetaker to record them")  # el de Addi, no
    # Zone & Co (2026-11-28): preguntas contra bots. Responderlas sería mentir o burlar el control.
    assert "programa automático" in gh.human_only(["Are you applying via an automated script or spoofing?"])
    assert gh.human_only(["To confirm you are a human applicant, please select the THIRD option from the list below."])
    assert gh.human_only(["Why do you want to join Acme?", "English Level"]) == ""


def test_greenhouse_short_links_are_resolved_without_opening_the_offer(monkeypatch):
    import urllib.error
    from email.message import Message

    def opener(*handlers):
        class Opener:
            def open(self, request, timeout):
                assert request.get_method() == "HEAD" and request.full_url == "https://grnh.se/abc"
                headers = Message()
                headers["Location"] = "https://job-boards.greenhouse.io/zone/jobs/55?gh_src=abc"
                raise urllib.error.HTTPError(request.full_url, 301, "Moved", headers, None)
        return Opener()

    monkeypatch.setattr(gh.urllib.request, "build_opener", opener)
    assert gh.resolve("https://grnh.se/abc") == "https://job-boards.greenhouse.io/zone/jobs/55?gh_src=abc"
    assert gh.resolve("https://careers.acme.com/jobs/9") == "https://careers.acme.com/jobs/9"  # otros, tal cual


def test_linkedin_knows_every_way_it_says_closed():
    from runner import linkedin

    for text in ("Ya no se aceptan solicitudes", "No se aceptan solicitudes en estos momentos", "No longer accepting applications"):
        assert linkedin.CLOSED.search(text), text
    assert not linkedin.CLOSED.search("Evaluando solicitudes de forma activa")
