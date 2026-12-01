"""Postular en Ashby (jobs.ashbyhq.com) sin cuenta, con el CV de la vacante (pedido del dueño, 2026-11-28).

Estudiado el 2026-11-28 en una oferta de Addi, sin enviar:
- El formulario está en `<oferta>/application`. Cada pregunta va en `.ashby-application-form-field-entry`, con su
  título en `.ashby-application-form-question-title`; es obligatoria si la clase del título incluye `_required`.
- Campos del sistema: nombre (`_systemfield_name`), correo (`_systemfield_email`) y CV (`_systemfield_resume`, un
  campo de archivo). Los de la empresa llevan un id propio: teléfono (tel), ubicación (con sugerencias), LinkedIn,
  textos, opciones (radios o casillas) y «Yes/No» (botones).
- El tratamiento de datos se acepta al pulsar «Submit Application» (lo dice el formulario). Una casilla «I agree» sin
  título puede ser el permiso para contactarte por otras vacantes: opcional, queda sin marcar (como en Teamtailor).
  Solo se marca un consentimiento que no hable de futuras oportunidades.
- Usa reCAPTCHA invisible: el bot no lo toca ni se oculta. Si aparece un reto, o Ashby marca el envío como posible
  spam, la postulación pasa a la persona.
- Las preguntas opcionales se dejan vacías, salvo LinkedIn, GitHub y sitio web, que salen del perfil.
"""

import re
import time
from collections.abc import Callable
from pathlib import Path

from runner.answers import bank_answer, negative, pick_option
from runner.greenhouse_apply import DONE, WHY, Field, challenge, from_profile, human_only
from runner.linkedin import ApplyResult, Question

Answerer = Callable[[list[Question]], dict[str, str]]
_JOB = re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", re.I)
SPAM = re.compile(r"flagged as (possible )?spam|could not be submitted|no se pudo enviar", re.I)
_CONSENT = re.compile(r"i agree|acepto|consent|privacy|privacidad|tratamiento de datos", re.I)
_FUTURE = re.compile(r"futur|other (job )?opportunit|job opportunities|otras (vacantes|oportunidades)|oportunidades", re.I)

# Las preguntas van en `.ashby-application-form-field-entry` y las de opciones (radios, casillas) en `fieldset`. A cada
# bloque se le pone `data-bot-entry` para ubicarlo después (Ashby redibuja el formulario al leer el CV).
_ENTRIES = """() => { const all = [...document.querySelectorAll('.ashby-application-form-field-entry, fieldset')];
  return all.filter(e => !all.some(o => o !== e && o.contains(e))).map((e, i) => {
  e.dataset.botEntry = String(i);
  const t = e.querySelector('.ashby-application-form-question-title, legend');
  const title = t ? t.innerText.replace(/\\*/g, '').replace(/\\s+/g, ' ').trim() : '';
  const inputs = [...e.querySelectorAll('input, textarea')];
  const radios = inputs.filter(x => x.type === 'radio'), boxes = inputs.filter(x => x.type === 'checkbox');
  const text = inputs.find(x => ['text', 'email', 'tel', 'url', 'number'].includes(x.type) || x.tagName === 'TEXTAREA');
  const file = inputs.find(x => x.type === 'file');
  const yesno = [...e.querySelectorAll('button')].filter(b => /^(yes|no|s[ií])$/i.test(b.innerText.trim()));
  const label = x => { const l = x.id && document.querySelector('label[for="' + CSS.escape(x.id) + '"]');
                       return ((l ? l.innerText : '') || x.value || x.name || '').trim(); };
  return {index: i, title, required: !!(t && /_required/.test(t.className)), text: e.innerText.replace(/\\s+/g, ' ').slice(0, 300),
          // «Yes»/«No» van en botones con una casilla escondida al lado: son de sí o no, no de casillas (Kraken, 2026-11-29)
          kind: file ? 'file' : radios.length ? 'radio' : yesno.length ? 'yesno' : boxes.length ? 'checkbox'
                : text ? (text.tagName === 'TEXTAREA' ? 'textarea' : text.type) : 'other',
          id: (file || text || radios[0] || boxes[0] || {}).id || '',
          autocomplete: !!(text && /autoc/i.test(text.className)),
          options: yesno.length ? yesno.map(b => b.innerText.trim()) : (radios.length ? radios : boxes).map(label),
          ids: (radios.length ? radios : boxes).map(x => x.id),
          filled: !!(text && text.value.trim()) || radios.some(r => r.checked) || boxes.some(b => b.checked)};
}); }"""


def application_url(offer_url: str) -> str | None:
    match = _JOB.search(offer_url)
    return f"https://jobs.ashbyhq.com/{match.group(1)}/{match.group(2)}/application" if match else None


def _system(entry: dict, contact: dict) -> str:
    """Nombre, correo y teléfono del perfil."""
    if entry["id"] == "_systemfield_name":
        return contact.get("full_name") or ""
    if entry["id"] == "_systemfield_email" or entry["kind"] == "email":
        return contact.get("email") or ""
    if entry["kind"] == "tel" or re.search(r"phone|tel[eé]fono|celular", entry["title"], re.I):
        return contact.get("phone") or ""
    return ""


def _location(page, block, city: str) -> bool:
    """La ubicación con sugerencias: se escribe la ciudad y se elige la sugerencia de ese país."""
    name, _, rest = city.partition(",")
    country = rest.split(",")[-1].strip().lower()
    word = (name.split() or [""])[0]  # «Cartagena de Indias» aparece como «Cartagena, Bolívar, Colombia»
    if not word:
        return False
    box = block.locator("input:not([type]), input[type=text]").first
    box.scroll_into_view_if_needed()
    box.click()
    box.fill("")
    box.type(word, delay=60)
    time.sleep(2.5)
    options = page.locator("[role=option]:visible")
    for i in range(options.count()):
        text = options.nth(i).inner_text().lower()
        if word.lower() in text and (not country or country in text):
            options.nth(i).click()
            time.sleep(0.6)
            return True
    return False


def apply(page, offer_url: str, cv_pdf: Path, answerer: Answerer, *, submit: bool, contact: dict,
          overrides: dict[str, str], cover: Callable[[], str] | None = None) -> ApplyResult:
    """Postula a una oferta de Ashby con el CV de la vacante. `contact`: full_name, email, phone, city y enlaces."""
    url = application_url(offer_url)
    if not url:
        return ApplyResult("error", "No reconozco la dirección de la oferta de Ashby")
    response = page.goto(url, wait_until="domcontentloaded")
    time.sleep(5)
    if response is not None and response.status in (404, 410):
        return ApplyResult("saltada", "La oferta ya no está publicada")
    entries = page.evaluate(_ENTRIES)
    if not entries:
        return ApplyResult("saltada", "La oferta no tiene formulario de postulación (¿cerrada?)")
    if challenge(page):
        return ApplyResult("verificacion", "El portal pidió una verificación (captcha): postúlate tú")
    if reason := human_only([" ".join([e["title"], *e["options"]]) for e in entries]):  # títulos y opciones, no avisos
        return ApplyResult("saltada", "Esta postulación la envías tú (lo pide el formulario)", follow_up=reason)

    # Primero las respuestas (sin tocar la página): si falta alguna obligatoria, no se llena nada.
    plan: list[tuple[dict, str]] = []
    missing = []
    for e in entries:
        if e["kind"] == "file" or e["filled"]:
            continue
        if not e["title"] and e["kind"] == "checkbox":  # «I agree» sin título: ¿datos u otras vacantes?
            if all(_CONSENT.search(o) for o in e["options"]) and not _FUTURE.search(e["text"]):
                plan.append((e, e["options"][0]))
            continue
        f = Field(e["id"], e["title"], "textarea" if e["kind"] == "textarea" else "input_text", e["required"], e["options"])
        value = _system(e, contact) or from_profile(f, contact) or bank_answer(e["title"], overrides) or ""
        if e["autocomplete"]:
            value = contact.get("city") or ""
        if not value and e["required"]:
            kind = "radio" if e["options"] else ("textarea" if e["kind"] == "textarea" else "text")
            value = (answerer([Question(kind, e["title"], True, "", e["options"], [e["id"]])]).get(e["title"]) or "").strip()
            if not value and e["kind"] == "textarea" and WHY.search(e["title"]) and cover:
                value = cover().strip()  # «¿Qué te emociona de unirte?»: el mensaje al reclutador, verificado
        if e["options"] and value:
            option = pick_option(value, e["options"])
            value = option if option and not (negative(option) and not value.lower().startswith("no")) else ""
        if value:
            plan.append((e, value))
        elif e["required"]:
            missing.append(e["title"])
    if missing:
        return ApplyResult("saltada", "Preguntas de la empresa sin respuesta en tu banco ni en tu perfil", unanswered=missing)
    prepared = {e["title"]: value for e, value in plan if e["title"] and not _system(e, contact)}

    resume = page.locator("input[type=file]#_systemfield_resume")
    if not resume.count():
        return ApplyResult("error", "No encontré dónde subir el CV en el formulario")
    resume.set_input_files(str(cv_pdf))
    for _ in range(15):
        time.sleep(1)
        if cv_pdf.name in page.inner_text("body"):
            break
    else:
        return ApplyResult("saltada", "No quedó adjunto el CV de esta vacante (no se envía con otro)")

    # Al subir el CV, Ashby lo lee y redibuja el formulario: cada pregunta se vuelve a ubicar por su título y tipo.
    now = {(x["title"], x["kind"]): x for x in page.evaluate(_ENTRIES)}
    for planned, value in plan:
        e = now.get((planned["title"], planned["kind"]))
        if e is None:
            if planned["required"]:
                return ApplyResult("error", f"La pregunta «{planned['title'][:60]}» desapareció del formulario")
            continue
        block = page.locator(f"[data-bot-entry='{e['index']}']")
        if e["autocomplete"]:
            if not _location(page, block, value) and e["required"]:
                return ApplyResult("saltada", "No pude elegir tu ciudad en el campo de ubicación del formulario")
        elif e["kind"] == "yesno":
            block.get_by_role("button", name=value, exact=True).first.click()
        elif e["kind"] in ("radio", "checkbox"):
            at = e["options"].index(value) if value in e["options"] else -1
            if not 0 <= at < len(e["ids"]) or not e["ids"][at]:  # nunca un error de índice a mitad del formulario
                return ApplyResult("error", f"No pude elegir «{value}» en «{e['title'][:60]}»")
            page.evaluate("id => document.getElementById(id).click()", e["ids"][at])
        else:
            box = page.locator(f"[id='{e['id']}']") if e["id"] else block.locator("input, textarea").first
            box.scroll_into_view_if_needed()
            box.fill(value[:4000])
        time.sleep(0.3)

    planned_consent = {planned["title"] for planned, _ in plan if not planned["title"]}
    empty = [e["title"] or "Consentimiento de datos" for e in page.evaluate(_ENTRIES)
             if (e["required"] or (not e["title"] and e["title"] in planned_consent)) and not e["filled"]
             and e["kind"] not in ("file", "yesno")]
    if empty:
        return ApplyResult("saltada", "El formulario no está completo (no se envía)", unanswered=empty[:6])
    if not submit:
        return ApplyResult("revisada", "Modo prueba: formulario lleno y no se envió", answers=prepared)

    page.get_by_role("button", name=re.compile(r"submit application|enviar", re.I)).first.click()
    for _ in range(30):
        time.sleep(1)
        if challenge(page):
            return ApplyResult("verificacion", "Al enviar, Ashby pidió una verificación (captcha): postúlate tú con el CV "
                                               "adjunto y las respuestas de abajo", answers=prepared)
        text = page.inner_text("body")
        if page.locator(".ashby-application-form-success-container").count() or DONE.search(text):
            return ApplyResult("enviada", "Confirmada por Ashby", answers=prepared)
        if SPAM.search(text):
            return ApplyResult("verificacion", "Ashby no aceptó el envío del bot (posible spam): postúlate tú con el CV "
                                               "adjunto y las respuestas de abajo", answers=prepared)
    return ApplyResult("error", "Ashby no confirmó el envío: revísalo tú")
