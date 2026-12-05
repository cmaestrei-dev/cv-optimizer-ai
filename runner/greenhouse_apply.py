"""Postular en Greenhouse (job-boards.greenhouse.io) sin cuenta, con el CV de la vacante (pedido del dueño, 2026-11-28).

Estudiado el 2026-11-28 en una oferta de Clara, sin enviar:
- El formulario está en la página de la oferta (`form#application-form`): nombre, apellido, correo, país (lista con
  búsqueda), teléfono, el CV (`#resume`, un campo de archivo oculto tras «Attach») y las preguntas de la empresa, cada
  una en un campo `question_<id>`.
- La API pública (`boards-api.greenhouse.io/v1/boards/<cuenta>/jobs/<id>?questions=true`) dice de cada pregunta el
  tipo (`input_text`, `textarea`, `multi_value_single_select`, `multi_value_multi_select`, `input_file`), si es
  obligatoria y sus opciones. Si la oferta cerró, responde 404.
- Las listas son de react-select: se abre el campo, se escribe la opción y se elige en `.select__option`.
- Usa reCAPTCHA Enterprise invisible: el bot no lo toca ni se oculta. Si aparece un reto, o el portal pide un código
  enviado al correo, la postulación pasa a la persona.
- Las preguntas opcionales se dejan vacías, salvo LinkedIn, GitHub y sitio web, que salen del perfil.
"""

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from runner.answers import bank_answer, bot_check, negative, normalize, pick_option
from runner.linkedin import ApplyResult, Question
from runner.teamtailor_apply import _split_name

Answerer = Callable[[list[Question]], dict[str, str]]
API = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job}?questions=true"
FORM = "#application-form"
_URL = re.compile(r"greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)/jobs/(\d+)")
SYSTEM = {"first_name", "last_name", "email", "phone", "resume", "resume_text"}
CHALLENGE = "iframe[src*='recaptcha'][src*='bframe'], iframe[src*='hcaptcha'], iframe[src*='turnstile']"
# El reCAPTCHA invisible deja su marco de reto oculto en la página desde el principio: solo cuenta si se ve.
_VISIBLE_CHALLENGE = """sel => [...document.querySelectorAll(sel)].some(f => { const r = f.getBoundingClientRect();
    return r.width > 50 && r.height > 50 && f.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}); })"""


def challenge(page) -> bool:
    """¿Hay un reto (captcha) a la vista? El bot nunca lo resuelve: la postulación pasa a la persona."""
    return bool(page.evaluate(_VISIBLE_CHALLENGE, CHALLENGE))
DONE = re.compile(r"thank you for (applying|your application|your interest)|application (has been )?(submitted|received)|"
                  r"gracias por (postularte|tu postulaci|aplicar)|hemos recibido tu", re.I)
CODE = re.compile(r"security code|verification code|c[oó]digo de (seguridad|verificaci)", re.I)
LOCATION = "#candidate-location"  # «Location (City)»: buscador de lugares que solo acepta una sugerencia elegida
# Preguntas que salen del perfil, no de la IA.
_LINKEDIN = re.compile(r"linked\s*in", re.I)
_GITHUB = re.compile(r"git\s*hub", re.I)
_WEBSITE = re.compile(r"website|portfolio|portafolio|sitio web|personal site", re.I)
_CITY = re.compile(r"^(location|city|ubicaci[oó]n|ciudad)\b|where are you (based|located)|d[oó]nde vives", re.I)
# La empresa pide respuestas escritas por la persona, sin IA (Canonical, 2026-11-28): el bot no la postula.
OWN_WORDS = re.compile(r"own words|propias palabras|use of (ai|artificial intelligence)|ai[- ]generated|chatgpt|"
                       r"sin (usar )?(la )?(ia|inteligencia artificial)|plagiari", re.I)
BY_HAND = ("Esta empresa pide respuestas escritas por ti, sin IA (lo dice su formulario): postúlate tú con el CV "
           "adjunto.")
BY_HAND_BOT = ("Esta empresa pregunta si postulas con un programa automático o pide confirmar que eres humano: el bot no "
               "responde eso. Postúlate tú con el CV adjunto.")


def human_only(labels: list[str]) -> str:
    """Por qué esta postulación la tiene que enviar la persona (pide respuestas sin IA, o trae un control contra
    bots), o «» si el bot puede."""
    if any(bot_check(label) for label in labels):
        return BY_HAND_BOT
    if any(OWN_WORDS.search(label) for label in labels):
        return BY_HAND
    return ""
WHY = re.compile(r"\bwhy\b|por qu[eé]|excite|motiva|interest", re.I)


@dataclass
class Field:
    name: str  # id del campo en la página («question_123»)
    label: str
    kind: str  # input_text | textarea | multi_value_single_select | multi_value_multi_select | input_file
    required: bool
    options: list[str] = field(default_factory=list)


def parse_url(url: str) -> tuple[str, str] | None:
    match = _URL.search(url)
    return (match.group(1), match.group(2)) if match else None


def form_fields(data: dict) -> list[Field]:
    """Las preguntas de la empresa según la API (sin las del sistema: nombre, correo, teléfono, CV)."""
    out = []
    for q in data.get("questions") or []:
        fields = q.get("fields") or []
        if not fields or fields[0].get("name") in SYSTEM:
            continue
        first = fields[0]
        label = " ".join(str(q.get("label") or "").split())
        out.append(Field(first["name"], label, first.get("type", ""), bool(q.get("required")),
                         [str(v.get("label", "")).strip() for v in first.get("values") or []]))
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def resolve(url: str, *, timeout: int = 10) -> str:
    """El enlace corto de Greenhouse (grnh.se/…) a la oferta a la que lleva; cualquier otro enlace, tal cual. Solo lee
    la redirección (un HEAD a grnh.se): no abre la oferta ni sigue a otros sitios."""
    if urllib.parse.urlparse(url).hostname != "grnh.se":
        return url
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
    try:
        urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)
    except urllib.error.HTTPError as e:
        location = e.headers.get("Location", "")
        return location if location.startswith("https://") else url
    except OSError:
        return url
    return url


def fetch(board: str, job: str, *, timeout: int = 20) -> dict | None:
    """La oferta con sus preguntas, o None si ya no está publicada (404)."""
    request = urllib.request.Request(API.format(board=board, job=job), headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def from_profile(f: Field, contact: dict) -> str:
    """Lo que el perfil responde sin IA: enlaces y ciudad."""
    if _LINKEDIN.search(f.label):
        return contact.get("linkedin_url") or ""
    if _GITHUB.search(f.label):
        return contact.get("github_url") or ""
    if _WEBSITE.search(f.label):
        return contact.get("github_url") or contact.get("linkedin_url") or ""
    if _CITY.search(f.label) and f.kind in ("input_text", "textarea"):
        return contact.get("city") or ""
    return ""


def _select(page, field_id: str, option: str) -> bool:
    """Elige `option` en una lista react-select (escribiendo para filtrar)."""
    box = page.locator(f"[id='{field_id}']")
    if not box.count():
        return False
    box.scroll_into_view_if_needed()
    box.click()
    box.fill(option[:30])
    time.sleep(0.8)
    options = page.locator(".select__option")
    for i in range(options.count()):
        if options.nth(i).inner_text().strip().lower() == option.strip().lower():
            options.nth(i).click()
            time.sleep(0.4)
            return True
    page.keyboard.press("Escape")
    return False


def _chosen(page, field_id: str) -> str:
    """El valor que muestra una lista react-select ya elegida."""
    return page.evaluate("""id => { const box = document.getElementById(id);
        const control = box && box.closest('.select__control, .select-shell, .select');
        const shown = control && control.querySelector('.select__single-value, .select__multi-value__label');
        return shown ? shown.innerText.trim() : ''; }""", field_id)


def _country(contact: dict) -> str:
    return (contact.get("city") or "").split(",")[-1].strip() or "Colombia"


def _location(page, contact: dict) -> bool:
    """«Location (City)» (Sezzle, 2026-12-05): no está entre las preguntas de la API y es un buscador de lugares que
    solo guarda una sugerencia elegida. Se escribe la ciudad del perfil y se elige la sugerencia que la nombra (con su
    país, si el perfil lo dice). True si quedó elegida o si el formulario no la pide."""
    box = page.locator(f"{FORM} {LOCATION}")
    if not box.count() or _chosen(page, LOCATION[1:]):
        return True
    parts = [p.strip() for p in (contact.get("city") or "").split(",") if p.strip()]
    if not parts:
        return False
    word, country = normalize(parts[0]).split()[0], normalize(parts[-1]) if len(parts) > 1 else ""
    box.scroll_into_view_if_needed()
    box.click()
    box.fill(parts[0])
    for _ in range(12):
        time.sleep(0.8)
        texts = [normalize(t) for t in page.locator(".select__option").all_inner_texts()]
        named = [i for i, t in enumerate(texts) if word in t]
        best = [i for i in named if country in texts[i]] or named
        if best:
            page.locator(".select__option").nth(best[0]).click()
            time.sleep(0.5)
            return bool(_chosen(page, LOCATION[1:]))
    page.keyboard.press("Escape")
    return False


def _sent(page) -> bool:
    """¿Lo confirmó Greenhouse? Su página de confirmación, o el agradecimiento ya sin el formulario. La descripción de
    la oferta puede decir lo mismo mientras el formulario pide un código (Sezzle, 2026-12-05: «Application submitted
    (you are here)» en los pasos del proceso), así que con el formulario a la vista no hay confirmación."""
    if "/confirmation" in page.url:
        return True
    return not page.locator(f"{FORM}:visible").count() and bool(DONE.search(page.inner_text("body")))


def apply(page, offer_url: str, cv_pdf: Path, answerer: Answerer, *, submit: bool, contact: dict,
          overrides: dict[str, str], cover: Callable[[], str] | None = None,
          fetcher: Callable[[str, str], dict | None] = fetch) -> ApplyResult:
    """Postula a una oferta de Greenhouse con el CV de la vacante. `contact`: full_name, email, phone, city y enlaces."""
    ids = parse_url(offer_url)
    if not ids:
        return ApplyResult("error", "No reconozco la dirección de la oferta de Greenhouse")
    data = fetcher(*ids)
    if data is None:
        return ApplyResult("saltada", "La oferta ya no está publicada")
    fields = form_fields(data)
    if reason := human_only([f.label for f in fields]):
        return ApplyResult("saltada", "Esta postulación la envías tú (lo pide el formulario)", follow_up=reason)

    # Primero las respuestas (sin tocar la página): si falta alguna obligatoria, no se llena nada.
    answers: dict[str, str] = {}
    missing = []
    for f in fields:
        value = from_profile(f, contact) or bank_answer(f.label, overrides) or ""
        if not value and f.required and f.kind != "input_file":
            kind = "radio" if f.options else ("textarea" if f.kind == "textarea" else "text")
            value = (answerer([Question(kind, f.label, True, "", f.options, [f.name])]).get(f.label) or "").strip()
            if not value and f.kind == "textarea" and WHY.search(f.label) and cover:
                value = cover().strip()  # «¿Por qué quieres trabajar aquí?»: el mensaje al reclutador, verificado
        if f.options and value:
            option = pick_option(value, f.options)
            value = option if option and not (negative(option) and not value.lower().startswith("no")) else ""
        if value:
            answers[f.name] = value
        elif f.required and f.kind != "input_file":  # un archivo no es una pregunta para el banco (ver abajo)
            missing.append(f.label)
    if missing:
        return ApplyResult("saltada", "Preguntas de la empresa sin respuesta en tu banco ni en tu perfil", unanswered=missing)
    prepared = {f.label: answers[f.name] for f in fields if f.name in answers}
    # Un archivo obligatorio aparte del CV (Sezzle, 2026-12-05: el certificado de notas): el bot no lo tiene ni lo
    # inventa, y sin él Greenhouse no recibe el formulario. La persona la envía con el CV y las respuestas listas.
    if files := [f.label for f in fields if f.required and f.kind == "input_file"]:
        return ApplyResult("saltada", "El formulario pide un archivo que el bot no tiene: " + "; ".join(files),
                           follow_up=f"Pide un archivo que el bot no tiene ({'; '.join(files)}): postúlate tú con el CV "
                                     "adjunto y ese archivo.", answers=prepared)

    page.goto(offer_url.split("#")[0], wait_until="domcontentloaded")
    time.sleep(4)
    if not page.locator(FORM).count():
        return ApplyResult("saltada", "La oferta no tiene formulario de postulación en Greenhouse (¿en otro sitio?)")
    if challenge(page):
        return ApplyResult("verificacion", "El portal pidió una verificación (captcha): postúlate tú")

    first, last = _split_name(contact.get("full_name", ""))
    for selector, value in (("#first_name", first), ("#last_name", last), ("#email", contact.get("email", "")),
                            ("#phone", contact.get("phone", ""))):
        box = page.locator(f"{FORM} {selector}")
        if box.count() and value and not box.input_value().strip():
            box.fill(value)
    if page.locator(f"{FORM} #country").count() and not _chosen(page, "country"):
        _select(page, "country", _country(contact))
    city_required = page.locator(f"{FORM} {LOCATION}[aria-required=true]").count() > 0
    if not _location(page, contact) and city_required:
        return ApplyResult("error", "No pude elegir tu ciudad en «Location (City)»")

    upload = page.locator(f"{FORM} input[type=file]#resume")
    if not upload.count():
        return ApplyResult("error", "No encontré dónde subir el CV en el formulario")
    upload.set_input_files(str(cv_pdf))
    for _ in range(10):
        time.sleep(1)
        if cv_pdf.name in page.inner_text(FORM):
            break
    else:
        return ApplyResult("saltada", "No quedó adjunto el CV de esta vacante (no se envía con otro)")

    for f in fields:
        value = answers.get(f.name)
        if not value:
            continue
        if f.kind in ("multi_value_single_select", "multi_value_multi_select"):
            if not _select(page, f.name, value) and f.required:
                return ApplyResult("saltada", "No pude elegir una opción del formulario", unanswered=[f.label])
        elif f.kind in ("input_text", "textarea"):
            box = page.locator(f"{FORM} [id='{f.name}']")
            if box.count():
                box.scroll_into_view_if_needed()
                box.fill(value[:4000])
            elif f.required:
                return ApplyResult("error", f"No encontré en la página la pregunta «{f.label[:60]}»")

    # Lo obligatorio que siguió vacío. Las listas guardan lo elegido fuera de su campo de búsqueda: se miran aparte.
    empty = page.evaluate("""() => [...document.querySelectorAll('#application-form [aria-required=true], #application-form [required]')]
        .filter(e => e.type !== 'file' && e.type !== 'hidden' && e.id && !e.classList.contains('select__input')
                     && !String(e.value || '').trim())
        .map(e => { const l = document.querySelector('label[for="' + e.id + '"]');
                    return l ? l.innerText.replace(/\\*/g, '').trim() : e.id; })""")
    selects = [("country", "Country")] if page.locator(f"{FORM} #country").count() else []
    selects += [(LOCATION[1:], "Location (City)")] if city_required else []
    selects += [(f.name, f.label) for f in fields if f.required and f.kind.startswith("multi_value")]
    empty += [label for name, label in selects if not _chosen(page, name)]
    if empty:
        return ApplyResult("saltada", "El formulario no está completo (no se envía)", unanswered=empty[:6])
    if not submit:
        return ApplyResult("revisada", "Modo prueba: formulario lleno y no se envió", answers=prepared)

    page.get_by_role("button", name=re.compile(r"submit application|enviar", re.I)).first.click()
    for _ in range(30):
        time.sleep(1)
        if challenge(page):
            return ApplyResult("verificacion", "Al enviar, Greenhouse pidió una verificación (captcha): postúlate tú con el CV "
                                               "adjunto y las respuestas de abajo", answers=prepared)
        if _sent(page):
            return ApplyResult("enviada", "Confirmada por Greenhouse", answers=prepared)
        if CODE.search(page.inner_text("body")):  # su filtro antispam: el bot no lee ese código (sería eludir la detección de bots)
            return ApplyResult("verificacion", "Greenhouse pide verificar tu correo con un código (su filtro antispam): "
                                               "abre la oferta, llénala con el CV adjunto y las respuestas de abajo, y "
                                               "escribe el código que te llegue", answers=prepared)
    errors = [t.strip() for t in page.locator(f"{FORM} .helper-text--error:visible, {FORM} [role=alert]:visible").all_inner_texts()
              if t.strip()]
    return ApplyResult("error", "Greenhouse no confirmó el envío" + (": " + "; ".join(errors)[:300] if errors else ": revísalo tú"))
