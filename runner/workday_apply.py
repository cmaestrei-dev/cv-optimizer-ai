"""Postular en Workday (Accenture, DXC, Kyndryl, Unisys…) en lote, con la cuenta que la persona abre en la ventana del
bot (como Bancolombia). Pedido del dueño, 2026-11-28.

Estudiado el 2026-11-28 en Unisys con la sesión del dueño, sin enviar (ver la memoria «workday-study»):
- Cada empresa es una cuenta aparte. La persona entra con correo y contraseña (si la creó con Google, primero le pone
  contraseña con «¿Ha olvidado su contraseña?»). El bot nunca entra con Google ni guarda la contraseña.
- La oferta tiene «Solicitar» (`adventureButton`) y luego: autocompletar con el currículum, postularse a mano o usar la
  última solicitud. El autocompletado lee mal el CV (no trae la experiencia y mezcla estudios): el bot sube el CV de la
  vacante y llena «Mi experiencia» con el perfil de la app.
- Pasos (`progressBarActiveStep`): Mi información, Mi experiencia, Preguntas de solicitud, Revelación de información
  voluntaria (a veces Autoidentificación) y Revisión. «Guardar y continuar» (`pageFooterNextButton`) guarda un borrador;
  en Revisión ese mismo botón dice «Enviar».
- Los campos tienen ids estables (`name--legalName--firstName`, `address--addressLine1`, `phoneNumber--phoneType`,
  `workExperience-N--jobTitle`, `education-N--degree`, `language-N--…`, `primaryQuestionnaire--…`). Las listas son
  botones que abren `li[role=option]`; «¿Cómo nos ha conocido?» es una lista de dos niveles (`promptOption`).
- Las fechas se escriben con el teclado tras pulsar su parte visible (`…-dateSectionMonth-display`).
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from core.profile.periods import parse_period
from runner.answers import bank_answer, bot_check, normalize, pick_option
from runner.greenhouse_apply import human_only
from runner.linkedin import ApplyResult, Question

Answerer = Callable[[list[Question]], dict[str, str]]
NEXT = "[data-automation-id=pageFooterNextButton]"
FLOW = "[data-automation-id=applyFlowPage]"
DONE = re.compile(r"(application|solicitud) (was |has been |ha sido )?(submitted|enviada|recibida)|congratulations|"
                  r"felicitaciones|gracias por (postularte|tu solicitud|enviar)|thank you for applying", re.I)
# Lo que muestra Workday en lugar de la oferta cuando ya no existe (solo se mira si no hay oferta en la página).
GONE = re.compile(r"no existe|doesn.t exist|does not exist|no longer|ya no (est[aá]|se encuentra) disponible|not available", re.I)
# «Solicitar», o «Continuar con solicitud» si hay un borrador (el ensayo del estudio dejó uno en Unisys).
START = "[data-automation-id=adventureButton], [data-automation-id=continueButton]"
# La oferta ya enviada dice «Solicitó este puesto el 28 de noviembre de 2026» (Unisys, primer envío real, 2026-11-29).
CLOSED = "La oferta ya no recibe postulaciones (cerrada)"
_START_OPTIONS = ", ".join(f"[data-automation-id={o}]" for o in ("useMyLastApplication", "autofillWithResume", "applyManually"))
ALREADY = re.compile(r"already applied|ya (te has postulado|has enviado|se ha postulado|ha solicitado)|you've applied|"
                     r"solicit[oó] este puesto|you applied for this", re.I)
DECLINE = ("not wish", "decline", "prefer not", "prefiero no", "no deseo", "no quiero", "don't wish", "do not wish")
# Accenture (2026-11-30): «Técnico universitario o Instituto técnico/ Diplomados» antes que «Educación técnica (colegio
# técnico)», y «Universitario/Licenciado/…/Grado universitario» para una carrera (no «Técnico universitario»).
_TECHNICAL = ("associate", "tecnico universitario", "instituto tecnico", "tecnologo", "tecnol", "technical", "tecnico")
_BACHELOR = ("bachelor", "grado universitario", "licenciad", "pregrado", "universitari", "profesional", "grado")
_AVOID = {_TECHNICAL: ("colegio", "secundaria", "high school", "bachiller"), _BACHELOR: ("tecnic", "technical", "colegio")}
_YEAR_DEGREES = (  # del título del perfil a las opciones de Workday (en el orden en que se prueban)
    (re.compile(r"maestr|mag[ií]ster|master|mba"), ("master", "maestr", "magister")),
    (re.compile(r"doctor"), ("doctor",)),
    (re.compile(r"especializ"), ("especializ", "postgrad", "master")),
    # «Técnico Profesional en…» es técnico, no pregrado: va antes que «profesional en»
    (re.compile(r"^(t[eé]cnic|tecn[oó]log)|associate"), _TECHNICAL),
    (re.compile(r"ingenier|licenciat|profesional en|pregrado|universitari|bachelor|administrador|contador|abogad"), _BACHELOR),
    # «Técnico en…» en cualquier parte del título, pero no «técnica» suelta: «Aspectos básicos de la asistencia técnica»
    # (un curso de Google) entraba como título técnico (sexto lote real, 2026-11-29)
    (re.compile(r"\b(t[eé]cnic[oa]|tecn[oó]log[oa]) (profesional |laboral )?en\b"), _TECHNICAL),
    (re.compile(r"bachiller"), ("high school", "bachiller", "secundaria")),
)
_COURSE = re.compile(r"\b(curso|course|certificad|certificate|bootcamp|diplomado|career path)", re.I)
_LEVELS = {"a1": "low", "a2": "low", "b1": "moderate", "b2": "moderate", "c1": "high", "c2": "high"}

_FIELDS = """() => [...document.querySelectorAll('[data-automation-id=applyFlowPage] input, [data-automation-id=applyFlowPage] textarea,'
  + ' [data-automation-id=applyFlowPage] button[id]')]
  .filter(e => e.id && (e.offsetParent || e.getClientRects().length) && e.type !== 'file' && e.type !== 'hidden')
  .map(e => { const lab = document.querySelector('label[for="' + CSS.escape(e.id) + '"]');
    const legend = e.closest('fieldset') && e.closest('fieldset').querySelector('legend');
    const head = (lab || legend || {}).innerText || e.getAttribute('aria-label') || '';
    return {id: e.id, tag: e.tagName, type: e.type || '', label: head.replace(/\\*/g, '').replace(/\\s+/g, ' ').trim(),
            required: e.getAttribute('aria-required') === 'true' || /\\*/.test(head),
            value: e.tagName === 'BUTTON' ? e.innerText.trim() : (['checkbox', 'radio'].includes(e.type) ? (e.checked ? 'on' : '') : e.value)}; })"""


@dataclass
class Person:
    """Lo que Workday pide de la persona: nombre legal partido, dirección, teléfono, enlaces, idioma inglés."""
    first: str
    last: str
    second_last: str
    address: str
    city: str
    phone: str
    linkedin: str
    github: str
    english: str  # nivel del marco europeo («A2») o vacío
    postal: str = ""  # código postal (Accenture lo exige, 2026-11-30)
    region: str = ""  # departamento («Bolívar»)


def split_legal_name(full: str) -> tuple[str, str, str]:
    """«Camilo Andres Maestre Iglesias» → («Camilo Andres», «Maestre», «Iglesias»): los dos últimos son los apellidos."""
    words = full.split()
    if len(words) >= 4:
        return " ".join(words[:-2]), words[-2], words[-1]
    if len(words) == 3:
        return words[0], words[1], words[2]
    return (words[0], words[1], "") if len(words) == 2 else (full, "", "")


def _href(page) -> str:
    """La dirección que tiene la página ahora mismo (la de Playwright puede ir atrasada en una navegación interna)."""
    try:
        return page.evaluate("() => location.href")
    except Exception:  # noqa: BLE001 — en plena navegación: la que sepa Playwright
        return page.url


def logged_in(page) -> bool:
    """Con sesión: la página del candidato o el botón de la cuenta (en Unisys es el id `accountSettingsButton`, no un
    `data-automation-id`; el primer lote real no lo veía, 2026-11-28)."""
    href = _href(page)
    if "/login" in href:
        return False
    # «/userHome» (la página del candidato) solo se abre tras entrar; la cabecera tarda en cambiar «Conectar» por la
    # cuenta (el tercer lote real se rindió ya dentro, con «Conectar» aún visible).
    return "/userHome" in href or bool(page.locator(
        "#accountSettingsButton, [data-automation-id=accountSettingsButton], [data-automation-id=utilityButtonAccountSettings]").count())


def open_login(page, url: str) -> bool:
    """Abre la página del candidato si la sesión sigue viva (el navegador del bot la conserva un rato) o, si no, el inicio
    de sesión. True si ya hay sesión."""
    page.goto(url.replace("/login", "/userHome"), wait_until="domcontentloaded")
    time.sleep(4)
    if logged_in(page):
        return True
    if "/login" not in _href(page):
        page.goto(url, wait_until="domcontentloaded")
    return False


def wait_login(page, url: str, *, minutes: int = 15, poll: float = 3) -> bool:
    """Abre el inicio de sesión y espera a que la persona entre en la ventana del bot. Cada minuto dice en qué página
    está (en la pestaña que vigila) para saber, si no detecta la sesión, qué ve."""
    if open_login(page, url):
        return True
    deadline = time.monotonic() + minutes * 60
    last_note = time.monotonic()
    while time.monotonic() < deadline:
        if logged_in(page):
            return True
        if time.monotonic() - last_note >= 60:
            last_note = time.monotonic()
            pages = len(page.context.pages)
            print(f"    (esperando en {_href(page).split('?')[0][-60:]}" + (f"; hay {pages} pestañas: entra en la primera" if pages > 1 else "")
                  + ")", flush=True)
        time.sleep(poll)
    if logged_in(page):  # entró justo al final (el cuarto lote real llegó a «/userHome» en el último minuto)
        return True
    signin = page.locator("[data-automation-id=utilityButtonSignIn]").count()
    print(f"    Al rendirme estaba en {_href(page).split('?')[0][-70:]}; «Conectar» visible: {'sí' if signin else 'no'}.", flush=True)
    return False


def _step(page) -> str:
    text = page.locator("[data-automation-id=progressBarActiveStep]").first.inner_text() if \
        page.locator("[data-automation-id=progressBarActiveStep]").count() else ""
    return normalize(text.split("\n")[-1])


def _errors(page) -> list[str]:
    """Lo que Workday dice que falta (en algunas empresas solo como alerta: «Error-¿Cómo nos ha conocido? El campo…»)."""
    found = [t.strip() for t in page.locator("[data-automation-id=errorMessage]").all_inner_texts() if t.strip()]
    return found or [re.sub(r"\s+", " ", t).strip()[:200] for t in page.locator(f"{FLOW} [role=alert]").all_inner_texts()
                     if t.strip().startswith("Error")]


def _next(page, wait: float = 6) -> list[str]:
    """«Guardar y continuar». Devuelve los errores que muestre Workday (vacío si avanzó)."""
    before = _step(page)
    page.locator(NEXT).first.click()
    for _ in range(int(wait * 2)):
        time.sleep(0.5)
        if _step(page) != before:
            time.sleep(2)  # Workday carga después lo guardado del paso y pisaría lo que se llene antes
            return []
    return _errors(page) or ["Workday no pasó al paso siguiente"]


def _options(page) -> list[str]:
    return [t.strip() for t in page.locator("li[role=option]:visible").all_inner_texts()]


def _open_suggestions(page) -> int:
    """Sugerencias de un buscador abiertas (sin contar lo ya elegido: «Colombia (+57)», la universidad…)."""
    return page.evaluate("""() => [...document.querySelectorAll('[data-automation-id=promptOption]')].filter(e => e.offsetParent
        && !e.closest('[data-automation-id=selectedItemList], [data-automation-id=selectedItem]')).length""")


def _close_popups(page) -> None:
    """Cierra las sugerencias de un buscador que hayan quedado abiertas (Escape)."""
    for _ in range(3):
        if not _open_suggestions(page):
            return
        page.keyboard.press("Escape")
        time.sleep(0.6)


def _choose(page, field_id: str, answer: str, *, prefer: tuple[str, ...] = (), avoid: tuple[str, ...] = ()) -> bool:
    """Una lista (botón → `li[role=option]`): la opción que corresponde a `answer`, o la primera que contenga algo de
    `prefer` (en ese orden) y nada de `avoid`. True si quedó elegida."""
    box = page.locator(f"[id='{field_id}']")
    if not box.count():
        return False
    for _attempt in range(3):  # en Accenture la lista anterior aún se cerraba y el clic caía en ella (2026-11-30)
        _close_popups(page)
        box.scroll_into_view_if_needed()
        box.click()
        time.sleep(1.2)
        options = [o for o in _options(page) if o and not normalize(o).startswith(("seleccione", "select"))]
        if not options:  # la lista no se abrió: el clic solo cerró otra que seguía abierta (Accenture, tras el buscador)
            page.keyboard.press("Escape")
            time.sleep(0.8)
            continue
        choice = pick_option(answer, options) if answer else None
        if not choice and prefer:
            allowed = [o for o in options if not any(a in normalize(o) for a in avoid)]
            choice = next((o for p in prefer for o in allowed if p in normalize(o)), None)
        if not choice:
            page.keyboard.press("Escape")
            return False
        exact = re.compile(rf"^\s*{re.escape(choice)}\s*$")  # texto completo: «Male» está dentro de «Female»
        page.locator("li[role=option]:visible").filter(has_text=exact).first.click()
        time.sleep(0.8)
        if normalize(box.inner_text()) == normalize(choice):
            return True
        page.keyboard.press("Escape")
        time.sleep(0.8)
    return False


def _prompt(page, field_id: str, wanted: list[str]) -> bool:
    """«¿Cómo nos ha conocido?»: una lista de varios niveles. En cada nivel se elige la primera opción que contenga una de
    `wanted` (p. ej. «careers», «sitio web»); si no hay, la que diga «otro». True si quedó algo elegido."""
    box = page.locator(f"[id='{field_id}']")
    if not box.count():
        return False
    box.click()
    time.sleep(1.2)
    for _level in range(3):
        options = [o.strip() for o in page.locator("[data-automation-id=promptOption]:visible").all_inner_texts() if o.strip()]
        # sin una opción como «sitio de la empresa» (Accenture: «Otros» → «No incluido en la lista», 2026-11-30), la que
        # dice que no está en la lista
        choice = next((o for w in wanted for o in options if w in normalize(o)), None) or \
            next((o for o in options if normalize(o).startswith(("other", "otro", "otra"))), None) or \
            next((o for o in options if re.search(r"no incluid|not listed|not in the list|none of", normalize(o))), None)
        if not choice:
            break
        page.locator("[data-automation-id=promptOption]:visible").filter(
            has_text=re.compile(rf"^\s*{re.escape(choice)}\s*$")).first.click()
        time.sleep(1.2)
        if not page.locator("[data-automation-id=promptOption]:visible").count():
            break
    page.keyboard.press("Escape")
    return _prompt_selected(page, field_id)


def _date(page, prefix: str, month: int | None, year: int | None) -> None:
    """Escribe mes y año (o solo el año) con el teclado tras pulsar la parte visible del campo."""
    part = "Month" if month and page.locator(f"[id='{prefix}-dateSectionMonth-display']").count() else "Year"
    target = page.locator(f"[id='{prefix}-dateSection{part}-display']")
    if not target.count() or not year:
        return
    target.click()
    for key in (f"{month:02d}{year}" if part == "Month" else str(year)):
        page.keyboard.press(key)
        time.sleep(0.12)


def _same(a: str, b: str) -> bool:
    """Igual sin contar el formato: Workday muestra «305 3438734» para «3053438734»."""
    return re.sub(r"\W", "", a).lower() == re.sub(r"\W", "", b).lower()


def _fill(page, field_id: str, value: str) -> None:
    box = page.locator(f"[id='{field_id}']")
    if not box.count() or not value or _same(box.input_value(), value):
        return  # reescribir el teléfono ya formateado lo dejaba sin respuesta en la revisión (lote real, 2026-11-29)
    box.fill(value)
    if not _same(box.input_value(), value):  # un bloque recién añadido puede redibujarse y perder lo escrito
        time.sleep(1)
        box.fill(value)


def _delete_block(page, field_id: str) -> bool:
    """Pulsa «Eliminar» del bloque que contiene ese campo, solo si el botón es de ese bloque: en Accenture el primer
    bloque de experiencia no tiene «Eliminar» y, subiendo, se pulsaba el de otro (2026-11-30)."""
    return bool(page.evaluate("""id => { const start = document.getElementById(id); if (!start) return false;
        const prefix = id.split('--')[0], kind = prefix.replace(/-\\d+$/, '');
        let block = start;
        while (block && !(block.querySelectorAll && [...block.querySelectorAll('button')]
            .some(b => /^(eliminar|delete|remove)/i.test(b.innerText.trim())))) block = block.parentElement;
        if (!block) return false;
        const others = new Set([...block.querySelectorAll('[id^="' + kind + '-"]')].map(e => e.id.split('--')[0]));
        if (others.size > 1) return false;
        const b = [...block.querySelectorAll('button')].find(b => /^(eliminar|delete|remove)/i.test(b.innerText.trim()));
        if (b) b.click(); return !!b; }""", field_id))


def _block_order(block: str) -> int:
    return int(re.search(r"(\d+)$", block).group(1)) if re.search(r"(\d+)$", block) else 0


def _fit_blocks(page, kind: str, headings: tuple[str, ...], count: int) -> list[str]:
    """Deja `count` bloques de la sección (experiencia, estudios): reutiliza los que hay (los de un borrador o del
    autocompletado se sobrescriben), borra los que sobran desde el final y añade los que faltan."""
    for _ in range(60):
        blocks = sorted(_blocks(page, kind), key=_block_order)
        if len(blocks) <= count:
            break
        last = page.locator(f"[id^='{blocks[-1]}--']")
        if not last.count() or not _delete_block(page, last.first.get_attribute("id")):
            break
        for _ in range(10):
            time.sleep(0.4)
            if len(_blocks(page, kind)) < len(blocks):
                break
    blocks = sorted(_blocks(page, kind), key=_block_order)[:count]
    while len(blocks) < count and (block := _add_block(page, kind, headings)):
        blocks.append(block)
    return blocks


def _school(page, block: str, name: str) -> bool:
    """El centro de estudios: un texto (`--schoolName`) o, en Accenture, un buscador (`--school`) donde se escribe y se
    elige la institución tal cual (sin tildes ni mayúsculas)."""
    if page.locator(f"[id='{block}--schoolName']").count():
        _fill(page, f"{block}--schoolName", name)
        return True
    box = page.locator(f"[id='{block}--school']")
    if not box.count() or not name:
        return False
    if _prompt_selected(page, f"{block}--school") and normalize(name) in normalize(
            page.locator(f"[id='{block}--school']").locator("xpath=ancestor::*[starts-with(@data-automation-id,'formField-')][1]").inner_text()):
        return True
    box.click()
    box.fill("")
    box.press_sequentially(name, delay=40)
    page.keyboard.press("Enter")
    time.sleep(2.5)
    options = [o.strip() for o in page.locator("[data-automation-id=promptOption]:visible").all_inner_texts() if o.strip()]
    choice = next((o for o in options if normalize(o) == normalize(name)), None)
    if not choice:
        page.keyboard.press("Escape")
        return False
    page.locator("[data-automation-id=promptOption]:visible").filter(has_text=re.compile(rf"^\s*{re.escape(choice)}\s*$")).first.click()
    time.sleep(1)
    _close_popups(page)
    return _prompt_selected(page, f"{block}--school")




def _wait_stable(page, seconds: float = 20) -> None:
    """Espera a que el paso deje de dibujarse: Workday lo carga por partes y el bot llenaba antes de que existiera el
    teléfono (la revisión decía «Sin respuesta», 2026-11-29)."""
    deadline = time.monotonic() + seconds
    last, stable = -1, 0
    while time.monotonic() < deadline and stable < 2:
        count = page.locator(f"{FLOW} [id]").count()
        stable = stable + 1 if count == last else 0
        last = count
        time.sleep(1)


def _wait_sections(page, seconds: float = 25) -> None:
    """Espera a que «Mi experiencia» termine de dibujarse: con un borrador de muchos bloques tarda, y el bot no veía
    qué borrar y sumaba otra copia de la experiencia en cada ensayo (llegaron a 14, lote real del 2026-11-29)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not page.locator("[data-automation-id=add-button]").count():
        time.sleep(0.5)
    _wait_stable(page, max(deadline - time.monotonic(), 1))




def _blocks(page, kind: str) -> set[str]:
    """Los bloques de una sección (p. ej. «workExperience-48») por el prefijo de sus campos."""
    return set(page.evaluate("k => [...new Set([...document.querySelectorAll('[id^=\"' + k + '-\"]')].map(e => e.id.split('--')[0]))]",
                             kind))


def _add_block(page, kind: str, headings: tuple[str, ...]) -> str:
    """Pulsa «Añadir» en la sección (por su título) y devuelve el prefijo del bloque nuevo, o «»."""
    known = _blocks(page, kind)
    for heading in headings:
        clicked = page.evaluate("""p => { const heads = [...document.querySelectorAll('h2, h3, h4, legend, [role=heading]')];
            const h = heads.find(x => x.innerText.trim().toLowerCase().startsWith(p.toLowerCase()));
            let s = h; while (s && !(s.querySelector && s.querySelector('[data-automation-id=add-button]'))) s = s.parentElement;
            const b = s && s.querySelector('[data-automation-id=add-button]'); if (b) b.click(); return !!b; }""", heading)
        if not clicked:
            continue
        for _ in range(12):  # el bloque nuevo puede tardar en aparecer
            time.sleep(0.5)
            fresh = sorted(_blocks(page, kind) - known)
            if fresh:
                time.sleep(0.5)
                return fresh[-1]
        return ""
    return ""


def _prompt_selected(page, field_id: str) -> bool:
    """Si la lista ya tiene algo elegido, mirando solo dentro de su campo (`formField-…`): en DXC la lista de «¿Cómo nos
    ha conocido?» aún no existía y, subiendo, se encontraba «Colombia (+57)» del teléfono (lote del 2026-11-30)."""
    return bool(page.evaluate("""id => { const field = document.getElementById(id); if (!field) return false;
        let e = field.closest('[data-automation-id^="formField-"]');
        if (!e) { e = field; while (e && !(e.querySelector && e.querySelector('[data-automation-id=selectedItemList]'))) e = e.parentElement; }
        return !!(e && e.querySelector('[data-automation-id=selectedItem]')); }""", field_id))


def _experience_text(exp: dict) -> str:
    achievements = [a["text"] if isinstance(a, dict) else str(a) for a in exp.get("achievements") or []]
    clean = [re.sub(r"^[A-ZÁÉÍÓÚÑ][\wáéíóúñü ()/-]{1,30}:\s+", "", t).rstrip(".") for t in achievements[:4]]
    return ". ".join(c[:1].upper() + c[1:] for c in clean if c)[:1800]


def _degree_options(title: str) -> tuple[str, ...]:
    t = normalize(title)
    for pattern, wanted in _YEAR_DEGREES:
        if pattern.search(t):
            return wanted
    return ("certificate", "certificado", "other", "otro")


def _degree_avoid(title: str) -> tuple[str, ...]:
    return _AVOID.get(_degree_options(title), ())


def _my_information(page, person: Person, source: list[str]) -> list[str]:
    missing = []
    for _ in range(80):  # el teléfono es lo último que aparece (en Accenture, a veces más de 15 s)
        if page.locator("[id='phoneNumber--phoneNumber']").count():
            break
        time.sleep(0.5)
    _wait_stable(page)
    fields = {f["id"]: f for f in page.evaluate(_FIELDS)}
    if ("source--source" in fields and not _prompt_selected(page, "source--source")
            and not _prompt(page, "source--source", source)):
        missing.append(fields["source--source"]["label"] or "¿Cómo nos ha conocido?")
    for fid, value in (("name--legalName--firstName", person.first), ("name--legalName--lastName", person.last),
                       ("name--legalName--secondaryLastName", person.second_last),
                       ("address--addressLine1", person.address), ("address--city", person.city),
                       ("address--postalCode", person.postal)):
        if fid in fields:
            _fill(page, fid, value)
    region = fields.get("address--countryRegion")
    if region and person.region and normalize(region["value"]).startswith(("seleccione", "select")):
        _choose(page, "address--countryRegion", person.region)
    phone = page.locator("[id='phoneNumber--phoneNumber']")
    if not phone.count():
        missing.append("Número de teléfono (no apareció)")
    elif person.phone:
        # Workday guarda el teléfono solo si se escribe con el teclado y se sale del campo: con `fill` el campo lo mostraba
        # y la revisión decía «Sin respuesta» (ensayos en Unisys, 2026-11-29)
        phone.click()
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        phone.press_sequentially(re.sub(r"\D", "", person.phone)[-10:], delay=60)
        page.keyboard.press("Tab")
        time.sleep(0.5)
    unset = normalize(fields.get("phoneNumber--phoneType", {}).get("value", "x")).startswith(("seleccione", "select"))
    if unset and not _choose(page, "phoneNumber--phoneType", "", prefer=("mobile", "movil", "celular", "cell")):
        missing.append("Tipo de dispositivo telefónico")
    # «¿Ha trabajado antes para la empresa?» (radios, en algunas): «No» (cada una es una empresa donde no trabajó).
    page.evaluate("""() => { for (const fs of document.querySelectorAll('[data-automation-id=applyFlowPage] fieldset, [data-automation-id=applyFlowPage] [role=radiogroup]')) {
        const legend = (fs.querySelector('legend') || {}).innerText || fs.getAttribute('aria-label') || '';
        // «¿Ha trabajado alguna vez para Accenture o alguna de sus filiales?» (2026-11-30)
        if (!/previous|anteriormente|antes para|worked for|trabajado (antes|anteriormente|alguna vez)/i.test(legend)
            && !fs.querySelector('[id*="PreviousWorker" i]') && !/PreviousWorker/i.test(fs.id)) continue;
        const radios = [...fs.querySelectorAll('input[type=radio]')];
        if (radios.some(r => r.checked)) continue;
        const no = radios.find(r => /^no$/i.test(((document.querySelector('label[for="' + CSS.escape(r.id) + '"]') || {}).innerText || '').trim()));
        if (no) no.click(); } }""")
    return missing


def _my_experience(page, profile: dict, person: Person, cv_pdf: Path) -> list[str]:
    missing = []
    _wait_sections(page)
    experiences = profile.get("experiences") or []
    blocks = _fit_blocks(page, "workExperience", ("Experiencia profesional", "Work Experience", "Experiencia laboral"),
                         len(experiences))
    if len(blocks) < len(experiences):
        missing.append("Experiencia profesional")
    for block, exp in zip(blocks, experiences, strict=False):
        period = parse_period(exp.get("period_text") or "")
        _fill(page, f"{block}--jobTitle", exp.get("role", ""))
        _fill(page, f"{block}--companyName", exp.get("company", ""))
        _fill(page, f"{block}--location", exp.get("country") or "Colombia")
        current = page.locator(f"[id='{block}--currentlyWorkHere']")
        if current.count() and current.is_checked() != bool(period.is_current):  # un bloque reutilizado puede traerla
            current.click()
            time.sleep(0.5)
        _date(page, f"{block}--startDate", period.start_month or 1, period.start_year)
        if not period.is_current:
            _date(page, f"{block}--endDate", period.end_month or 12, period.end_year or period.start_year)
        _fill(page, f"{block}--roleDescription", _experience_text(exp))
    degrees = [d for d in profile.get("education") or [] if not _COURSE.search(d.get("title", ""))
               and any(pattern.search(normalize(d.get("title", ""))) for pattern, _ in _YEAR_DEGREES)][:3]  # títulos, no cursos
    blocks = _fit_blocks(page, "education", ("Estudios", "Education", "Educación"), len(degrees))
    if len(blocks) < len(degrees):
        missing.append("Estudios")
    for block, edu in zip(blocks, degrees, strict=False):
        period = parse_period(edu.get("period_text") or "")
        if not _school(page, block, edu.get("institution") or edu.get("title", "")):
            missing.append(f"Centro de estudios de {edu.get('title', '')}")
        title = edu.get("title", "")
        if page.locator(f"[id='{block}--degree']").count() and not _choose(
                page, f"{block}--degree", "", prefer=_degree_options(title), avoid=_degree_avoid(title)):
            missing.append(f"Titulación de {title}")
        _date(page, f"{block}--firstYearAttended", None, period.start_year)
        _date(page, f"{block}--lastYearAttended", None, period.end_year or period.start_year)
    _languages(page, person)
    _resume(page, cv_pdf)  # LinkedIn y GitHub los trae el autocompletado del CV (verificado en Unisys)
    return missing


def _languages(page, person: Person) -> None:
    """Español nativo (alto) e inglés con el nivel del banco. Solo ajusta los idiomas que ya están."""
    for block in sorted(_blocks(page, "language")):
        name = normalize(page.locator(f"[id='{block}--language']").inner_text()) if \
            page.locator(f"[id='{block}--language']").count() else ""
        if name.startswith(("spanish", "espanol")):
            level, native = "high", True
        elif name.startswith(("english", "ingles")):
            level, native = _LEVELS.get(normalize(person.english)[:2], "low"), False
        else:
            continue
        box = page.locator(f"[id='{block}--native']")
        if box.count() and box.is_checked() != native:
            box.click()
        for button in page.locator(f"button[id^='{block}--']").all():
            bid = button.get_attribute("id") or ""
            if bid.endswith("--language"):
                continue
            _choose(page, bid, "", prefer=(level,))


def _resume(page, cv_pdf: Path) -> None:
    """El CV adjunto en «Mi experiencia» debe ser el de esta vacante (al usar la última solicitud queda el anterior)."""
    if cv_pdf.name in page.inner_text(FLOW):
        return
    for _ in range(3):
        delete = page.locator("[data-automation-id=delete-file]:visible")
        if not delete.count():
            break
        delete.first.click()
        time.sleep(0.8)
    upload = page.locator(f"{FLOW} input[type=file]")
    if upload.count():
        upload.last.set_input_files(str(cv_pdf))
        time.sleep(4)


def _stale(field: dict, overrides: dict[str, str]) -> bool:
    """Una lista ya elegida (p. ej. en un borrador) que no dice lo que responde el banco: el ensayo del estudio dejó
    «I do not wish to answer» en el género y el dueño eligió «Masculino» (2026-11-29)."""
    answer = bank_answer(field["label"], overrides)
    return field["tag"] == "BUTTON" and bool(answer) and pick_option(answer, [field["value"]]) is None


def _wait_fields(page, seconds: float = 20) -> None:
    """Espera a que el paso muestre sus campos y deje de cambiar: en un borrador de Accenture, las preguntas se leyeron
    antes de dibujarse (ninguna), el bot avanzó y quedó la respuesta vieja del borrador, un «Sí» falso (2026-11-30)."""
    for _ in range(int(seconds * 2)):
        if page.evaluate(_FIELDS):
            break
        time.sleep(0.5)
    _wait_stable(page)


def _questions(page, answerer: Answerer, overrides: dict[str, str]) -> tuple[list[str], str]:
    """Preguntas de la empresa. Devuelve las que quedaron sin respuesta y, si el formulario es solo para humanos, el
    motivo (entonces no se responde nada)."""
    _wait_fields(page)
    fields = [f for f in page.evaluate(_FIELDS) if f["label"] and not f["id"].startswith(("country--", "language"))]
    if reason := human_only([f["label"] for f in fields]):
        return [], reason
    missing = []
    for f in fields:
        empty = f["tag"] != "BUTTON" and not f["value"] or f["tag"] == "BUTTON" and normalize(f["value"]).startswith(("seleccione", "select"))
        if bot_check(f["label"]) or not empty and not _stale(f, overrides):
            continue
        is_list = f["tag"] == "BUTTON"
        answer = bank_answer(f["label"], overrides)
        if answer is None:
            question = Question("radio" if is_list else ("textarea" if f["tag"] == "TEXTAREA" else "text"), f["label"],
                                f["required"], "", [], [f["id"]])
            answer = (answerer([question]).get(f["label"]) or "").strip()
        if not answer:
            if f["required"]:
                missing.append(f["label"])
            continue
        if is_list:
            if not _choose(page, f["id"], answer) and f["required"]:
                missing.append(f["label"])
        elif f["type"] == "checkbox":
            if normalize(answer).startswith(("si", "yes", "acepto")):
                page.locator(f"[id='{f['id']}']").check()
        else:
            _fill(page, f["id"], answer[:2000])
    return missing, ""


def _disclosures(page, overrides: dict[str, str]) -> list[str]:
    """Datos voluntarios: lo que diga el banco (género) o «prefiero no responder»; los términos obligatorios se aceptan."""
    missing = []
    _wait_fields(page)
    for f in page.evaluate(_FIELDS):
        if f["type"] == "checkbox" and re.search(r"terms|t[eé]rminos|consent|acepto|agree", f["label"], re.I):
            if not f["value"]:
                page.locator(f"[id='{f['id']}']").check()
            continue
        if f["tag"] != "BUTTON" or not normalize(f["value"]).startswith(("seleccione", "select")) and not _stale(f, overrides):
            continue
        answer = bank_answer(f["label"], overrides) or ""
        if not _choose(page, f["id"], answer, prefer=DECLINE) and f["required"]:
            missing.append(f["label"])
    for f in page.evaluate(_FIELDS):  # en un lote real la casilla se marcó y Workday la desmarcó al cargar el borrador
        if f["type"] == "checkbox" and re.search(r"terms|t[eé]rminos|consent|acepto|agree", f["label"], re.I) and not f["value"]:
            page.locator(f"[id='{f['id']}']").check()
    return missing


def _review_problems(page, wait: float = 15) -> list[str]:
    """Lo que la revisión muestra vacío y debe ir (el teléfono se perdía sin que ningún paso lo dijera)."""
    text = ""
    for _ in range(int(wait)):  # la revisión tarda en cargar
        text = page.locator(FLOW).inner_text() if page.locator(FLOW).count() else ""
        if re.search(r"Tel[eé]fono|Phone", text):
            break
        time.sleep(1)
    return ["Teléfono"] if re.search(r"(Tel[eé]fono|Phone)\s*\n\s*(Sin respuesta|No response)", text) else []


def _offer_state(page, timeout: float = 40, grace: float = 15) -> str:
    """Espera a que Workday dibuje la oferta: la cabecera con la cuenta aparece antes que «Postular» (el quinto lote real
    buscó el botón a los 5 s y dio por cerrada una oferta abierta, 2026-11-28). «abierta», «postulada», «cerrada» o
    «» si no cargó."""
    deadline = time.monotonic() + timeout
    posting_since = None
    while time.monotonic() < deadline:
        body = page.inner_text("body")
        if ALREADY.search(body):
            return "postulada"
        if page.locator(START).count():
            return "abierta"
        if page.locator("[data-automation-id=jobPostingPage]").count():
            posting_since = posting_since or time.monotonic()
            # la oferta está y el botón no llegó; con una conexión lenta (el celular como módem) tardó más de 5 s y una
            # oferta abierta se dio por cerrada (Accenture, 2026-11-30)
            if time.monotonic() - posting_since >= grace:
                return "cerrada"
        elif GONE.search(body):
            return "cerrada"
        time.sleep(1)
    return ""


def apply(page, offer_url: str, cv_pdf: Path, answerer: Answerer, *, submit: bool, profile: dict, person: Person,
          overrides: dict[str, str], source: list[str], shot: Path | None = None) -> ApplyResult:
    """Postula a una oferta de Workday con el CV de la vacante, con la sesión abierta por la persona."""
    page.goto(offer_url, wait_until="domcontentloaded")
    offer = _offer_state(page)
    if not offer:
        return ApplyResult("error", "La oferta de Workday no cargó")
    if offer == "cerrada":  # antes que la sesión: la página «no existe» no muestra la cuenta (DXC, 2026-11-30)
        return ApplyResult("saltada", CLOSED)
    if not logged_in(page):
        return ApplyResult("sin_sesion", "La sesión de Workday se cerró")
    if offer == "postulada":
        return ApplyResult("ya_postulada")
    page.locator(START).first.click()
    for _ in range(30):  # el aviso «Comience su solicitud» puede tardar más de 4 s (Accenture, 2026-11-30)
        time.sleep(0.5)
        if page.locator(_START_OPTIONS).count() or _step(page):
            break
    for option in ("useMyLastApplication", "autofillWithResume", "applyManually"):
        choice = page.locator(f"[data-automation-id={option}]")
        if choice.count():
            choice.first.click()
            time.sleep(5)
            break
    # Un borrador (p. ej. de un ensayo) reanuda en un paso avanzado con datos viejos: se vuelve a «Mi información».
    for _ in range(5):
        step = _step(page)
        if not step or "autom" in step or "informacion" in step and "voluntaria" not in step or "my information" in step:
            break
        back = page.locator("[data-automation-id=pageFooterBackButton]")
        if not back.count():
            break
        back.first.click()
        time.sleep(3)
    seen: list[str] = []
    for _ in range(10):
        step = _step(page)
        seen.append(step)
        missing: list[str] = []
        if not step:
            return ApplyResult("error", "No encontré el formulario de Workday")
        if re.search(r"crear cuenta|conectar|sign in|create account", step):  # la sesión venció (Accenture, 2026-11-30)
            return ApplyResult("sin_sesion", "Workday pide iniciar sesión otra vez")
        if "revis" in step or "review" in step:
            break
        if "autom" in step or "autofill" in step or "curricul" in step or "resume" in step:
            upload = page.locator(f"{FLOW} input[type=file]")
            if upload.count():
                upload.first.set_input_files(str(cv_pdf))
                time.sleep(5)
        elif "informacion" in step and "voluntaria" not in step or "my information" in step:
            missing = _my_information(page, person, source)
        elif "experiencia" in step or "experience" in step:
            missing = _my_experience(page, profile, person, cv_pdf)
        elif "pregunta" in step or "question" in step:
            missing, reason = _questions(page, answerer, overrides)
            if reason:
                return ApplyResult("saltada", "Esta postulación la envías tú (lo pide el formulario)", follow_up=reason)
        elif "voluntar" in step or "disclos" in step or "identif" in step:
            missing = _disclosures(page, overrides)
        if missing and ("pregunta" in step or "question" in step or "voluntar" in step or "disclos" in step):
            return ApplyResult("saltada", f"Workday: falta en «{step}»", unanswered=missing[:6])  # preguntas: el banco
        if missing:  # datos que llena el bot (teléfono, titulación…): un fallo suyo, se reintenta, no va a /preguntas
            return ApplyResult("error", f"Workday: no pude llenar en «{step}»: {'; '.join(missing)[:200]}")
        if errors := _next(page):  # un fallo al llenar, no una pregunta sin respuesta: se reintenta en el próximo lote
            return ApplyResult("error", f"Workday no aceptó «{step}»: {'; '.join(errors)[:200]}")
        if len(seen) >= 3 and seen[-1] == seen[-3]:
            return ApplyResult("error", f"Workday se quedó en «{step}»")
    else:
        return ApplyResult("error", "Workday no llegó a la revisión")
    if problems := _review_problems(page):
        return ApplyResult("error", "La revisión de Workday muestra sin respuesta: " + ", ".join(problems))
    if not submit:
        if shot:  # para que la persona vea lo que se habría enviado (la revisión tarda en cargar)
            time.sleep(8)
            shot.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shot), full_page=True)
        return ApplyResult("revisada", "Modo prueba: todo lleno hasta la revisión y no se envió")
    page.locator(NEXT).first.click()  # «Enviar»
    for _ in range(30):
        time.sleep(1)
        text = page.inner_text("body")
        if DONE.search(text) or ALREADY.search(text):
            return ApplyResult("enviada", "Confirmada por Workday")
    errors = _errors(page)
    if not errors:  # el primer envío real no mostró un aviso conocido: la oferta dice si quedó solicitada
        page.goto(offer_url, wait_until="domcontentloaded")
        if _offer_state(page) == "postulada":
            return ApplyResult("enviada", "Confirmada en la oferta («Solicitó este puesto»)")
    return ApplyResult("error", "Workday no confirmó el envío" + (": " + "; ".join(errors)[:300] if errors else ": revísalo tú"))
