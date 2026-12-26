"""Bot de postulación de CV Optimizer.

    python -m runner configurar      crea la configuración para editar
    python -m runner token           guarda el token del bot (se crea en la app: Perfil → Bot de LinkedIn)
    python -m runner entrar [portal] abre el navegador del bot para que inicies sesión (linkedin, computrabajo, magneto, elempleo, bancolombia)
    python -m runner importar CV.pdf carga tu CV o el PDF de tu LinkedIn en tu perfil de la app (solo lo nuevo)
    python -m runner buscar          busca vacantes, las analiza con tu perfil y prepara el CV de cada una
    python -m runner postular        postula a las preparadas con «Solicitud sencilla» (--prueba: sin enviar)
    python -m runner diario          una vuelta completa: buscar y luego postular (la que corre la programación)
    python -m runner programar       lo programa cada día (temporizador de systemd del usuario; --quitar lo quita)
    python -m runner seguimiento     revisa en cada portal qué pasó con tus postulaciones (también al final de cada vuelta)
    python -m runner lote bancolombia postula a las ofertas preparadas de un portal de empresa (entras tú; él postula)
"""

import argparse
import contextlib
import getpass
import re
import sys
import unicodedata
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from runner import computrabajo, discover, elempleo, magneto
from runner import config as cfg
from runner.api import Api, ApiError
from runner.browser import LOGINS  # sin Playwright: solo direcciones y nombres de cookies
from runner.state import State


def _plain(text: str) -> str:
    """Minúsculas sin tildes: «QA Sênior» pasaba el filtro de «senior» (vuelta del 2026-11-29)."""
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


def _excluded(card, conf: cfg.Config) -> str:  # tarjeta de cualquier portal
    title, company = _plain(card.title), _plain(card.company)
    words = set(re.findall(r"\w+", title))  # palabras completas: «sr» no descarta «SRE»
    if word := next((w for w in conf.exclude_words if w and (_plain(w) in words if " " not in w else _plain(w) in title)), ""):
        return f"el cargo contiene «{word}»"
    if company and any(c and _plain(c) in company for c in conf.exclude_companies):
        return "empresa excluida"
    return ""


def cmd_configurar(_args) -> int:
    path = cfg.write_template()
    print(f"Configuración en {path}. Edítala (dirección de la app, búsquedas) y luego: python -m runner token")
    return 0


def cmd_token(_args) -> int:
    path = cfg.save_token(getpass.getpass("Pega el token del bot (no se muestra): "))
    print(f"Token guardado en {path} (solo tú puedes leerlo).")
    return 0


def cmd_importar(args) -> int:
    from pathlib import Path

    pdf = Path(args.pdf).expanduser()
    if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
        print(f"No encuentro el PDF «{pdf}».", file=sys.stderr)
        return 2
    conf = cfg.load()
    print("Leyendo tu PDF con la app (puede tardar un minuto)…")
    result, applied = Api(conf.api, conf.token).import_profile(pdf)
    c = applied["counts"]
    print(f"Guardado: {c.get('experiencias', 0)} experiencias, {c.get('logros', 0)} logros, "
          f"{c.get('habilidades', 0)} habilidades y {c.get('estudios', 0)} estudios.")
    if result.get("duplicate_experiences"):
        print(f"Ya estaban en tu perfil: {len(result['duplicate_experiences'])} experiencias (no se repitieron).")
    if result.get("discarded"):
        print(f"No se importó (no aparece tal cual en el PDF): {len(result['discarded'])} elementos.")
    print("Revísalo en la app: Perfil.")
    return 0


def cmd_entrar(args) -> int:
    from runner.browser import login  # Playwright solo hace falta para el navegador

    return login(args.portal)


def _not_included(title: str, conf: cfg.Config) -> str:
    """Motivo para no analizar una vacante cuyo cargo no tiene ninguna palabra de `[incluir]` (vacío si pasa)."""
    from runner import watch

    if not conf.include_words:
        return ""
    text = watch._norm(title)
    return "" if any(watch._has(w, text) for w in conf.include_words) else "el cargo no tiene ninguna palabra de [incluir]"


def _foreign(api: Api, conf: cfg.Config, app_id: int) -> str:
    """Motivo para omitir una vacante escrita en un idioma que no está en `solo_idiomas`, salvo que sea de
    `salvo_pais` (decisión del dueño, 2026-11-22: su inglés es básico; llegaban ofertas de EE. UU. y Alemania)."""
    from runner import watch

    if not conf.languages:
        return ""
    try:
        detail = api.get(f"/applications/{app_id}")
    except ApiError:
        return ""
    vacancy = detail.get("vacancy") or {}
    language = str(vacancy.get("language") or "").lower()[:2]
    if not language or language in conf.languages:
        return ""
    where = watch._norm(f"{vacancy.get('location') or ''} {(detail.get('vacancy_text') or '')[:300]}")
    if conf.home_country and watch._norm(conf.home_country).strip() in where:
        return ""
    return f"vacante en «{language}» fuera de {conf.home_country or 'tu país'}"


# Una postulación por empresa y cargo (2026-11-27: Stefanini recibió 10 «Help Desk Analyst N1» y 6 «On-Site Technical
# Support L1», la misma vacante en varias ciudades; para un reclutador eso parece spam). Con empresas genéricas
# («Confidencial», «Importante empresa del sector») no se compara: pueden ser empleadores distintos.
_GENERIC_COMPANY = re.compile(r"^(confidencial|empresa confidencial|(importante|reconocida|prestigiosa) empresa\b.*|empresa del sector.*)?$")
_LEGAL_FORM = re.compile(r"\b(s ?a ?s|s ?a|ltda|inc|llc|corp|sucursal|latam|latinoamerica|colombia)\b")
_SENT_OR_READY = ("postulada", "en_revision", "entrevista", "oferta", "rechazada", "retirada", "guardada", "cv_generado")


def _job_key(company: str, title: str) -> tuple[str, str] | None:
    from runner.answers import normalize

    plain = lambda text: " ".join(re.sub(r"[^\w ]", " ", normalize(text or "")).split())  # noqa: E731
    firm = " ".join(_LEGAL_FORM.sub(" ", plain(company)).split())
    role = plain(title)
    return None if not role or _GENERIC_COMPANY.match(firm) else (firm, role)


def _taken_jobs(api: Api) -> list[tuple]:
    """(empresa, cargo, postulación, día) de lo ya enviado o preparado en la app; el día cuenta para `por_empresa`."""
    try:
        apps = api.get("/applications?view=todas")
        apps = apps["items"] if isinstance(apps, dict) else list(apps)
    except Exception:  # noqa: BLE001 — sin la lista solo se pierde este filtro, nunca la vuelta
        return []
    return [(*key, a["id"], str(a.get("applied_on") or a.get("created_at") or "")[:10]) for a in apps
            if isinstance(a, dict) and a.get("status") in _SENT_OR_READY
            and (key := _job_key(a.get("company") or "", a.get("role") or ""))]


def _repeated(taken: list[tuple], company: str, title: str, app_id: int | None = None) -> str:
    """Motivo si ya hay una postulación a ese cargo en esa empresa (otra que esta), o «»."""
    key = _job_key(company, title)
    if key is None:
        return ""
    firm, role = key
    for other_firm, other_role, other_id, *_ in taken:
        if other_role == role and other_id != app_id and (firm in other_firm or other_firm in firm):
            return f"ya te postulaste a «{title}» en {company}"
    return ""


def _crowded(taken: list[tuple], company: str, conf: cfg.Config, app_id: int | None = None,
             today: date | None = None) -> str:
    """Motivo si ya hay `por_empresa` postulaciones a esa empresa en 30 días (otras que esta), o «». Con 32 a Stefanini
    y 15 a Periferia (2026-12), el mismo reclutador veía el nombre en decenas de vacantes."""
    key = _job_key(company, "cargo")  # solo importa la empresa
    if not conf.per_company or key is None:
        return ""
    since = ((today or date.today()) - timedelta(days=30)).isoformat()
    firm = key[0]
    count = sum(1 for other_firm, _, other_id, *day in taken if other_id != app_id
                and (firm in other_firm or other_firm in firm) and (not day or not day[0] or day[0] >= since))
    return f"ya van {count} postulaciones a {company} en 30 días (máximo {conf.per_company})" if count >= conf.per_company else ""


# Puntería (decisión del dueño, 2026-12-23, tras revisar 734 envíos: el 62 % iba a vacantes con un requisito obligatorio
# que no cumplía, el 57 % a Bogotá presencial, donde avanzaba el 1,7 %, y las enviadas a los 4-7 días de publicadas
# tenían menos de la mitad de vistas). Cada regla se activa con su clave de [excluir].
_REMOTE = re.compile(r"\b(remot|teletrabaj|home office|trabajo en casa|100 ?% virtual)")


def targeting_reason(detail: dict, conf: cfg.Config, today: date | None = None) -> str:
    """Por qué no vale la pena esta vacante analizada por la app («» si pasa): nivel, años, un obligatorio que no se
    cumple y no se negocia, presencial fuera de `presencial_solo_en`, o publicada hace demasiado."""
    from runner import watch

    vacancy = detail.get("vacancy") or {}
    level = watch._norm(str(vacancy.get("seniority") or "")).strip()
    if level and level in {watch._norm(x).strip() for x in conf.exclude_levels}:
        return f"es de nivel {vacancy.get('seniority')}"
    years = vacancy.get("min_years_experience")
    if conf.max_years and isinstance(years, int | float) and years > conf.max_years:
        return f"pide {years:g} años de experiencia (máximo {conf.max_years})"
    for must in detail.get("missing_musts") or []:
        if any(watch._has(p, watch._norm(str(must))) for p in conf.hard_requirements):
            return f"pide «{str(must)[:80]}» y no lo cumples"
    if conf.onsite_places:
        place = watch._norm(str(vacancy.get("location") or ""))
        modality = watch._norm(str(vacancy.get("modality") or "")).strip()
        remote = "remot" in modality or (not modality and _REMOTE.search(watch._norm((detail.get("vacancy_text") or "")[:3000])))
        anywhere = not re.sub(r"\b(colombia|colombia nacional|nacional|todo el pais)\b|[^a-z ]", "", place).strip()
        if not remote and not anywhere and not any(watch._has(p, place) for p in conf.onsite_places):
            return f"es {str(vacancy.get('modality') or 'presencial').lower()} en {vacancy.get('location')}"
    if conf.max_age_days and (posted := str(detail.get("posted_on") or "")[:10]):
        try:
            age = ((today or date.today()) - date.fromisoformat(posted)).days
        except ValueError:
            age = 0
        if age > conf.max_age_days:
            return f"se publicó hace {age} días (máximo {conf.max_age_days})"
    return ""


def _targeting(api: Api, conf: cfg.Config, app_id: int) -> str:
    if not (conf.exclude_levels or conf.max_years or conf.hard_requirements or conf.onsite_places or conf.max_age_days):
        return ""
    try:
        return targeting_reason(api.get(f"/applications/{app_id}"), conf)
    except ApiError:
        return ""  # sin el detalle solo se pierde este filtro, nunca la vuelta


# Nivel de inglés que exige un requisito obligatorio (decisión del dueño, 2026-11-26: «su inglés es básico»; Sutherland,
# SGS y Rappi pedían B2 o más y la compatibilidad no lo pesaba).
_ENGLISH = re.compile(r"\b(ingles|english)\b")
_ENGLISH_LEVELS = [(5, r"\bc2\b|nativ|bilingu"), (4, r"\bc1\b|fluen|fluid"),
                   (3, r"\bb2\b|avanzad|advanced|upper[ -]?intermediate|intermedio[ -]?(alto|avanzado)|profesional"),
                   (2, r"\bb1\b|intermedi"), (1, r"\ba[12]\b|basic|basico")]
_LEVEL_FROM = {"B1": 2, "B2": 3, "C1": 4}


def english_required(requirements: list[dict]) -> int:
    """El nivel de inglés más alto que pide un requisito obligatorio (0: no lo pide). 1 A1-A2 … 3 B2 … 5 nativo."""
    from runner.answers import normalize

    level = 0
    for req in requirements or []:
        if req.get("kind") != "obligatorio":
            continue
        text = normalize(str(req.get("text") or ""))
        if not _ENGLISH.search(text):
            continue
        level = max(level, next((n for n, pattern in _ENGLISH_LEVELS if re.search(pattern, text)), 0))
    return level


def _english_gap(detail: dict, conf: cfg.Config) -> str:
    if not conf.english_from:
        return ""
    if english_required((detail.get("vacancy") or {}).get("requirements") or []) >= _LEVEL_FROM[conf.english_from]:
        return f"exige inglés {conf.english_from} o más"
    return ""


def _english(api: Api, conf: cfg.Config, app_id: int) -> str:
    if not conf.english_from:
        return ""
    try:
        return _english_gap(api.get(f"/applications/{app_id}"), conf)
    except ApiError:
        return ""


# Señales de estafa de empleo (caso real, 2026-11-25: una falsa convocatoria «de RTVC» en elempleo pidió por WhatsApp
# cédula, correo y 150.000 pesos por cursos de SST y primeros auxilios «con devolución»). Una oferta real no cobra.
_SCAM_PAY = re.compile(r"(consignar|consignacion|cancelar el valor|pagar (el|un|los) (curso|certificado|examen)|"
                       r"costo (del|de los) (curso|certificado|examen)|la inscripcion tiene un (costo|valor))")
_SCAM_MASS = re.compile(r"convocatoria (dirigida a|para) (los )?profesionales,? tecnicos")


def scam_reason(text: str) -> str:
    """Por qué una vacante parece una estafa («» si no hay señales): pide pagar, o es una «convocatoria» masiva de
    decenas de cargos a la vez (la plantilla de las falsas RTVC y Comfamiliar de Nariño)."""
    from runner.answers import normalize

    plain = normalize(text or "")
    if _SCAM_PAY.search(plain):
        return "la oferta pide pagar (cursos, certificados o inscripción): señal de estafa"
    roles = sum(1 for line in (text or "").splitlines() if re.match(r"\s*[-•*]\s*\w", line))
    if _SCAM_MASS.search(plain) or (roles >= 12 and "convocatoria" in plain and "perfiles" in plain):
        return "convocatoria masiva de decenas de cargos a la vez (plantilla de estafas que usan nombres de entidades)"
    return ""


def _scam(api: Api, app_id: int) -> str:
    try:
        return scam_reason((api.get(f"/applications/{app_id}") or {}).get("vacancy_text") or "")
    except Exception:  # noqa: BLE001 — el filtro nunca frena la preparación
        return ""


def _key(kind: str, portal: str) -> str:
    """Claves del estado por portal; las de LinkedIn conservan su nombre de antes."""
    return kind if portal == "linkedin" else f"{kind}_{portal}"


def _portal(name: str):
    from runner import linkedin_jobs

    return {"linkedin": linkedin_jobs.Source, "computrabajo": computrabajo, "magneto": magneto, "elempleo": elempleo}[name]


PLATFORM_PORTAL = {"LinkedIn": "linkedin", "Computrabajo": "computrabajo", "Magneto": "magneto", "elempleo": "elempleo"}


def _job_id(portal: str, url: str) -> str:
    """El identificador de la vacante en el estado del bot, a partir de su enlace canónico."""
    if portal == "linkedin":
        match = re.search(r"/jobs/view/(\d+)", url)
        return match.group(1) if match else ""
    if portal in ("magneto", "elempleo"):  # el número final del enlace
        match = re.search(r"-(\d+)/?$", url.split("#")[0].split("?")[0])
        return (magneto.PREFIX if portal == "magneto" else elempleo.PREFIX) + match.group(1) if match else ""
    match = re.search(r"-([0-9A-Fa-f]{16,})/?$", url.split("#")[0].split("?")[0])
    return computrabajo.PREFIX + match.group(1).upper() if match else ""


def _discard(api: Api, app_id: int, note: str) -> None:
    try:
        api.post(f"/applications/{app_id}/status", {"status": "descartada", "note": note})
    except ApiError as e:
        print(f"        No se pudo descartar en la app: {e.detail}")


def _refresh_alerts(api: Api, *, wait_seconds: int = 300, poll_seconds: int = 15) -> None:
    """Pide a la app revisar el buzón de alertas por correo y espera a que analice lo nuevo (hasta `wait_seconds`).

    La app solo lo revisa sola una vez al día (temprano): sin esto, una alerta de la tarde esperaría al otro día.
    Lo que siga en análisis al terminar la espera se toma en la vuelta siguiente.
    """
    import time as _time

    try:
        status = api.post("/alerts/check", {})
        if not status.get("enabled") or not status.get("address"):
            return
        if problem := status.get("mailbox_problem"):
            from runner import telegram

            print(f"Alertas por correo: {problem}")
            telegram.notify(f"⚠ Alertas de LinkedIn: {problem} Renueva la contraseña de aplicación (deploy/README.md).")
            return
        deadline = _time.monotonic() + wait_seconds
        if status.get("analyzing"):
            print(f"Alertas por correo: {status['analyzing']} en análisis; espero a que terminen…")
        while status.get("analyzing") and _time.monotonic() < deadline:
            _time.sleep(poll_seconds)
            status = api.get("/alerts")
    except ApiError as e:
        print(f"No se pudo revisar el buzón de alertas: {e.detail}")


def _prepare(api: Api, conf: cfg.Config, state: State, args, *, portal: str, job_id: str, app_id: int,
             score: int | None, url: str) -> bool:
    """Descarta por idioma o compatibilidad, o hace el CV y deja la vacante lista para postular. True si quedó preparada."""
    if reason := (_foreign(api, conf, app_id) or _scam(api, app_id) or _english(api, conf, app_id)
                  or _targeting(api, conf, app_id)):
        _discard(api, app_id, f"El bot la omitió: {reason}.")
        state.mark(job_id, "excluida", portal=portal, app=app_id, motivo=reason, puntaje=score)
        print(f"        Omitida: {reason}.")
        state.save()
        return False
    minimum = conf.min_score(portal)
    if minimum and (score is None or score < minimum):
        _discard(api, app_id, f"El bot la descartó: compatibilidad {score if score is not None else '—'} (mínimo {minimum}).")
        state.mark(job_id, "baja_compatibilidad", portal=portal, app=app_id, puntaje=score)
        print(f"        Menos de {minimum}: descartada, sin CV.")
        state.save()
        return False
    cv_path, cv_id, keywords = "", None, {}
    if conf.make_cv and not args.sin_cv:
        try:
            cv = api.make_cv(app_id)
            # con su nombre real: es el que ve el reclutador en el portal
            cv_path = str(api.download_cv(cv["id"], cfg.DATA_DIR / "cvs" / str(app_id) / cv["filename"]))
            cv_id = cv["id"]
            print(f"        CV: {cv['filename']}")
            if (keywords := cv.get("keywords") or {}).get("total"):
                print(f"        Palabras clave de la vacante: {len(keywords['present'])} de {keywords['total']} "
                      f"({keywords['coverage']} %)")
        except ApiError as e:
            print(f"        CV no generado: {e.detail}")
    extra = {"claves": keywords["coverage"], "faltan": keywords.get("missing", [])[:8]} if keywords.get("total") else {}
    state.mark(job_id, "preparada", portal=portal, app=app_id, puntaje=score, cv=cv_path, cv_id=cv_id, url=url, **extra)
    state.count(_key("preparadas", portal))
    state.save()
    return True


def _keywords_today(state: State) -> str:
    """Cuánto de lo que piden las vacantes muestran los CV preparados hoy, y lo que más piden que no está en el perfil
    (para agregarlo si es cierto: el CV nunca lo pone por su cuenta)."""
    today = [r for r in state.data["vistas"].values() if r.get("claves") is not None and r.get("cuando")
             and datetime.fromisoformat(r["cuando"]).astimezone().date() == date.today()]
    if not today:
        return ""
    average = round(sum(r["claves"] for r in today) / len(today))
    wanted: dict[str, list] = {}
    for r in today:
        for word in r.get("faltan") or []:
            wanted.setdefault(word.casefold(), [word, 0])[1] += 1
    top = sorted(wanted.values(), key=lambda item: -item[1])[:5]
    text = f" Palabras clave de la vacante en los CV de hoy: {average} % en promedio."
    if top:
        text += (f" Lo que más piden y no está en tu perfil: {', '.join(f'{w} ({n})' for w, n in top)}"
                 " (agrégalo en la app solo si lo tienes).")
    return text


def cmd_buscar(args) -> int:
    conf = cfg.load()
    api = Api(conf.api, conf.token)
    state = State(cfg.DATA_DIR / "estado.json")
    me = api.me()
    if not me.get("has_experience"):
        print("Tu perfil no tiene experiencia todavía: cárgalo en la app (Perfil → Importar CV) antes de usar el bot.")
        return 1
    print(f"Modo {conf.mode}.")
    prepared_now, told = 0, set()
    taken = _taken_jobs(api)

    def full(portal: str) -> bool:
        return state.today(_key("preparadas", portal)) >= conf.cap(portal) or bool(args.max and prepared_now >= args.max)

    try:
        # Primero la bandeja de la app (p. ej. las alertas de LinkedIn por correo): ya vienen analizadas.
        _refresh_alerts(api)
        inbox = [x for x in api.get("/applications?view=bandeja") if x.get("platform") in PLATFORM_PORTAL]
        if inbox:
            print(f"\nBandeja de la app: {len(inbox)} vacantes de portales por revisar")
        for item in inbox:
            portal = PLATFORM_PORTAL[item["platform"]]
            job_id = _job_id(portal, item.get("url") or "")
            if (args.portal and portal != args.portal) or not job_id or state.seen(job_id) or full(portal):
                continue
            if item.get("closes_on") and date.fromisoformat(item["closes_on"]) < date.today():
                state.mark(job_id, "cerrada", portal=portal, app=item["id"])
                continue
            role, company = item.get("role") or "", item.get("company") or ""
            if reason := (_excluded(SimpleNamespace(title=role, company=company), conf)
                          or _repeated(taken, company, role, item["id"]) or _crowded(taken, company, conf, item["id"])):
                _discard(api, item["id"], f"El bot la omitió: {reason}.")
                state.mark(job_id, "excluida", portal=portal, app=item["id"], motivo=reason)
                print(f"  · {role} — {company}: omitida ({reason})")
                continue
            score = item.get("match_score")
            print(f"  ✓ {score if score is not None else '—':>3}  {role}" + (f" — {company}" if company else "") + "  (bandeja)")
            if _prepare(api, conf, state, args, portal=portal, job_id=job_id, app_id=item["id"], score=score,
                        url=item["url"]):
                prepared_now += 1
                if job := _job_key(company, role):
                    taken.append((*job, item["id"]))
        state.save()
        for search in conf.searches:
            if args.portal and search.portal != args.portal:
                continue
            portal, name = search.portal, cfg.PORTALS[search.portal]
            paused = _key("busqueda", portal)
            if (until := state.pause_until(paused)) and until > datetime.now(UTC):
                if portal not in told:  # una vez por portal, no por cada búsqueda
                    told.add(portal)
                    print(f"\n{name}: búsqueda en pausa hasta {until:%Y-%m-%d %H:%M} UTC ({state.pause_reason(paused)}).")
                continue
            if full(portal):
                continue
            source = _portal(portal)
            if portal == "linkedin":  # con sesión, solo se abren las ofertas que pasan los filtros
                source = source(keep=lambda c: not state.seen(c.job_id) and not (
                    _excluded(c, conf) or _not_included(c.title, conf) or _repeated(taken, c.company, c.title)
                    or _crowded(taken, c.company, conf)))
            try:
                cards = source.discover(search)
                print(f"\n{name} · «{search.keywords}» en {search.place}: {len(cards)} vacantes")
                for card in cards:
                    if full(portal):
                        print("Tope alcanzado.")
                        break
                    if state.seen(card.job_id):
                        continue
                    if reason := (_excluded(card, conf) or _not_included(card.title, conf)
                                  or _repeated(taken, card.company, card.title) or _crowded(taken, card.company, conf)):
                        state.mark(card.job_id, "excluida", portal=portal, motivo=reason, cargo=card.title[:120])
                        print(f"  · {card.title} — {card.company}: omitida ({reason})")
                        continue
                    discover.pause()
                    try:
                        text = source.posting_text(card)
                    except discover.BlockedError:
                        raise  # el portal frenó: pausa de la búsqueda, como siempre
                    except Exception as e:  # noqa: BLE001 — una oferta que no se lee no corta la búsqueda (2026-12-13)
                        gone = getattr(e, "code", None) in (404, 410)  # la quitaron entre la lista y la lectura
                        print(f"  ✗ {card.title}: no se pudo leer la oferta ({'ya no existe' if gone else type(e).__name__})")
                        if gone:
                            state.mark(card.job_id, "sin_texto", portal=portal)
                        continue  # cualquier otro error: se reintenta en la próxima vuelta
                    if not text:
                        state.mark(card.job_id, "sin_texto", portal=portal)
                        continue
                    header = f"{card.title}\n{card.company}\n{card.place}\n\n"
                    try:
                        vacancy = api.add_vacancy(text=header + text, url=card.url, posted=card.posted)
                    except ApiError as e:
                        if e.status == 429:  # cupo diario de IA de la cuenta
                            print(f"Cupo de IA agotado por hoy: {e.detail}")
                            return 0
                        if e.status >= 500:  # corte o servidor ocupado: se reintenta en la próxima vuelta
                            print(f"  ✗ {card.title}: {e.detail} (se reintenta en la próxima vuelta)")
                            continue
                        state.mark(card.job_id, "error", portal=portal, detalle=e.detail[:200])
                        print(f"  ✗ {card.title}: {e.detail}")
                        continue
                    if not vacancy.created and not vacancy.unfinished:
                        state.mark(card.job_id, "repetida", portal=portal, app=vacancy.id)
                        continue
                    line = f"  ✓ {vacancy.score if vacancy.score is not None else '—':>3}  {vacancy.role}"
                    line += f" — {vacancy.company}" if vacancy.company else ""
                    if vacancy.missing:
                        line += f"  (falta: {'; '.join(vacancy.missing[:2])})"
                    print(line)
                    if _prepare(api, conf, state, args, portal=portal, job_id=card.job_id, app_id=vacancy.id,
                                score=vacancy.score, url=card.url):
                        prepared_now += 1
                        if job := _job_key(vacancy.company or card.company, vacancy.role or card.title):
                            taken.append((*job, vacancy.id))
            except discover.BlockedError as e:
                state.pause(6, str(e), kind=paused)
                print(f"\nParo la búsqueda en {name}: {e} Pausa de 6 horas (tu cuenta no se toca).")
    finally:
        state.save()
    today = ", ".join(f"{name} {state.today(_key('preparadas', p))} de {conf.cap(p)}" for p, name in cfg.PORTALS.items()
                      if any(s.portal == p for s in conf.searches))
    print(f"\nListo ({date.today()}): preparadas hoy — {today}. Revísalas en la app: Postulaciones.")
    return 0


def _answerer(api: Api, conf: cfg.Config, application_id: int, *, units: bool = False, quota: dict | None = None):
    """Respuestas: primero el banco de la persona; lo demás, el motor de la app con su perfil (verificado).

    - Si la verificación marca una respuesta (p. ej. una sigla que el perfil no usa), se pide una vez más.
    - `units`: en las preguntas abiertas de años se escribe «2 años» (Computrabajo); si no, solo el número, que es
      lo que validan los campos de LinkedIn.
    - Preguntas de experiencia que el perfil no respalda, según `sin_evidencia`: "saltar" la vacante; "cero"
      («No», «0», «Aún no tengo experiencia con eso»); o "si" (decisión del dueño: «Sí» y, en años, lo que muestre
      el perfil o al menos `experiencia_por_defecto`). Solo las de experiencia: el resto sigue igual.
    - `quota`: compartido entre vacantes. Si la app dice que se acabó el cupo diario de IA, queda `quota["agotado"]`
      y no se le vuelve a preguntar en esta vuelta (las vacantes con preguntas esperan a la siguiente).
    """
    from runner import answers

    quota = quota if quota is not None else {}

    def screening(questions: list) -> dict[str, dict]:
        if quota.get("agotado"):
            return {}
        try:
            replies = api.post(f"/applications/{application_id}/screening", {"questions": [q.label for q in questions]})
        except ApiError as e:
            if e.status == 429:
                quota["agotado"] = True
            print(f"        No se pudieron preparar respuestas: {e.detail}")
            return {}
        return {r["question"]: r for r in replies} if isinstance(replies, list) else {}

    def flagged(reply: dict) -> bool:  # la IA respondió, pero la verificación no lo respaldó
        return bool(reply.get("needs_you") and (reply.get("answer") or "").strip())

    vacancy: dict = {}

    def salary(q) -> str | None:
        """La aspiración según la vacante (rango que publica o 3 millones); en prácticas, sin cifra."""
        if not vacancy:
            with contextlib.suppress(Exception):  # sin la vacante, la aspiración por defecto
                vacancy.update(api.get(f"/applications/{application_id}") or {})
            vacancy.setdefault("role", "")
        amount = answers.expected_salary(vacancy.get("vacancy_text") or "", vacancy.get("role") or "")
        if amount is None:
            return None if q.numeric else "A convenir: el apoyo de sostenimiento que tenga definido la empresa para la práctica"
        return str(amount)

    def answer(questions) -> dict[str, str]:
        out, ask = {}, []
        for q in questions:
            if answers.bot_check(q.label):  # «¿Postulas con un programa automático?»: nunca se responde
                continue
            if answers.asks_expected_salary(q.label):  # nunca la cifra fija del banco en una práctica
                if answers.foreign_currency(q.label):
                    # «in US Dollars» (Sezzle, 2026-12-05): la cifra en pesos no sirve. Solo una del banco que nombre esa
                    # moneda; si no hay, la vacante espera a la persona.
                    in_currency = {k: v for k, v in conf.answers.items() if answers.foreign_currency(k)}
                    if (value := answers.bank_answer(q.label, in_currency)) is not None:
                        out[q.label] = value
                elif (value := salary(q)) is not None:
                    out[q.label] = value
                continue
            value = answers.bank_answer(q.label, conf.answers)
            if value is not None and (answers.is_years(q.label) or q.numeric) and answers.to_period(value) is None:
                value = None  # «¿Cuántos años… prácticas de IaC?» no se responde con el «Sí» de «práctica»
            if value is not None:
                out[q.label] = value
            else:
                ask.append(q)
        if not ask:
            return out
        by_question = screening(ask)
        if retry := [q for q in ask if flagged(by_question.get(q.label, {}))]:
            again = screening(retry)
            by_question.update({k: v for k, v in again.items() if not v.get("needs_you")})
        for q in ask:
            reply = by_question.get(q.label, {})
            text = "" if reply.get("needs_you") else (reply.get("answer") or "")
            choice = q.kind in ("radio", "select")
            if answers.is_years(q.label) and not choice and not q.numeric and len(re.findall(r"[^\W\d_]{3,}", text)) >= 4:
                pass  # pregunta abierta («¿cuánto tiempo y en qué empresas?»): la respuesta del perfil dice más que un número
            elif answers.is_years(q.label) or (q.numeric and answers.asks_experience(q.label)):  # «nivel» en número: años
                text = answers.to_period(text, months=answers.asks_months(q.label)) or ""  # «4 meses» no son 4 años
                if conf.no_evidence == "si":
                    least = conf.default_years * (12 if answers.asks_months(q.label) else 1)
                    text = str(max(int(text or 0), least))
                elif not text and conf.no_evidence == "cero":
                    text = "0"
                if text and choice and answers.asks_months(q.label):
                    text = str(int(text) // 12)  # las opciones («12 a 24 meses») se comparan en años
                elif text and units and not q.numeric:
                    text += " meses" if answers.asks_months(q.label) else (" año" if text == "1" else " años")
            elif q.numeric:
                text = answers.to_integer(text) or ""
            elif conf.no_evidence == "si" and answers.asks_experience(q.label):
                if choice:  # la opción del perfil si es afirmativa; si no, la favorable («Sí», «Intermedio»…)
                    picked = answers.pick_option(text, q.options) if text else None
                    text = picked if picked and not answers.negative(picked) else (answers.favorable_option(q.options) or "Sí")
                elif not text or answers.normalize(text).startswith(("no ", "aun no", "todavia no")):
                    text = "Sí, tengo experiencia con eso. Con gusto amplío los detalles en una entrevista."
            elif not text and not flagged(reply) and conf.no_evidence == "cero" and answers.asks_experience(q.label):
                text = "No" if choice else "Aún no tengo experiencia con eso."
            if text:
                out[q.label] = text
        return out

    return answer


def _answerable(q: str, conf: cfg.Config, extra: dict | None = None) -> bool:
    """¿El banco (o la regla de experiencia) ya responde esta pregunta?"""
    from runner import answers

    if answers.bot_check(q):  # nunca: esa vacante la envía la persona
        return False
    bank = {**conf.answers, **(extra or {})}
    if answers.asks_expected_salary(q) and answers.foreign_currency(q):  # en dólares, solo una cifra en esa moneda
        bank = {k: v for k, v in bank.items() if answers.foreign_currency(k)}
    if answers.bank_answer(q, bank) is not None:
        return True
    return conf.no_evidence == "si" and (answers.asks_experience(q) or answers.is_years(q))


def _retry_answered(state: State, conf: cfg.Config) -> int:
    """Las vacantes saltadas por preguntas que ahora sí tienen respuesta en el banco vuelven a «preparada»."""
    def answerable(q: str) -> bool:
        return _answerable(q, conf)

    retried = 0
    for job_id, v in list(state.data["vistas"].items()):
        questions = v.get("preguntas") or []
        if v.get("estado") == "saltada" and questions and v.get("cv") and v.get("cv_id") \
                and all(answerable(q) for q in questions):
            state.mark(job_id, "preparada", **{k: v[k] for k in ("portal", "app", "cv", "cv_id", "url", "puntaje") if k in v})
            retried += 1
    return retried


def _pending(state: State, portal: str) -> list[tuple[str, dict]]:
    from pathlib import Path

    return [(job_id, v) for job_id, v in state.data["vistas"].items()
            if v.get("estado") == "preparada" and v.get("portal", "linkedin") == portal
            and v.get("cv") and Path(v["cv"]).is_file() and v.get("cv_id")]


EXTERNAL_MIN_SCORE = 60  # vacantes de LinkedIn sin «Solicitud sencilla» que se le pasan a la persona por Telegram


def _hand_over(api: Api, v: dict, name: str, note: str, answers: dict[str, str] | None = None) -> None:
    """Lo que solo la persona puede hacer tras una postulación (p. ej. seguir en el sitio de la empresa): a Telegram, con
    las respuestas que el bot ya preparó (`answers`) para que solo las copie."""
    from hashlib import sha256

    from runner import telegram

    try:
        app = api.get(f"/applications/{v['app']}")
    except ApiError:
        app = {}
    item = {"id": sha256(v["url"].encode()).hexdigest()[:12], "url": v["url"], "titulo": app.get("role") or f"Vacante de {name}",
            "empresa": app.get("company") or name, "cv": v.get("cv") or "", "nota": note, "motivo": "",
            "respuestas": "\n\n".join(f"• {q}\n{a}" for q, a in (answers or {}).items()), "puntaje": v.get("puntaje"),
            "app": v.get("app")}
    sent = telegram.add_manual(item)
    print(f"    Para ti: {note}" + (" (te lo mandé por Telegram)" if sent else ""))


def _outside_module(url: str):
    """El módulo que postula sin cuenta en el sitio al que lleva una vacante de LinkedIn (Ashby o Greenhouse)."""
    from runner import ashby_apply, greenhouse_apply

    if ashby_apply.application_url(url):
        return ashby_apply
    if greenhouse_apply.parse_url(url) and "greenhouse.io" in url:
        return greenhouse_apply
    return None


def _apply_outside(page, result, v: dict, *, api: Api, answerer, submit: bool):
    """Una vacante de LinkedIn sin «Solicitud sencilla»: si «Solicitar» lleva a Ashby o Greenhouse, el bot la postula
    allá con el mismo CV (2026-11-28). Lo que no pueda terminar (código de Greenhouse, captcha, error), y los demás
    sitios, pasan a la persona con el enlace directo y las respuestas ya preparadas. Nunca pausa LinkedIn: lo que
    pasó fue en otro sitio."""
    from runner.linkedin import ApplyResult

    by_hand = (f"En LinkedIn esta vacante se postula en el sitio de la empresa: {result.target}" if result.target else
               "En LinkedIn esta vacante se postula en el sitio de la empresa: abre el enlace, pulsa «Solicitar»") \
        + " y usa el CV adjunto."
    from runner import greenhouse_apply

    result.target = greenhouse_apply.resolve(result.target) if result.target else ""  # grnh.se/… → la oferta
    module = _outside_module(result.target) if result.target else None
    if module is None:
        result.follow_up = by_hand
        return result
    try:
        contact = (api.get("/profile") or {}).get("contact") or {}
        out = module.apply(page, result.target, Path(v["cv"]), answerer, submit=submit, contact=contact, overrides={},
                           cover=lambda: _cover_letter(api, v["app"]))
    except Exception as e:  # noqa: BLE001 — si falla allá, la persona la termina
        out = ApplyResult("error", f"Falló al llenar el formulario: {str(e)[:150]}")
    site = module.__name__.rsplit(".", 1)[-1].split("_")[0].capitalize()
    print(f"    {site}: {out.status}{': ' + out.detail if out.detail else ''}")
    if out.status in ("enviada", "revisada", "ya_postulada") or (out.status == "saltada" and out.unanswered):
        out.target = result.target
        return out
    detail = out.detail if out.status == "verificacion" else ""
    follow_up = (f"{out.follow_up} Formulario: {result.target}" if out.follow_up
                 else f"{detail}. Formulario: {result.target}" if detail else by_hand)
    return ApplyResult("externa", f"{site}: {out.detail}", target=result.target, answers=out.answers,
                       follow_up=follow_up + (" Abajo van las respuestas que preparé." if out.answers else ""))


def _apply_portal(page, portal: str, pending, *, conf: cfg.Config, api: Api, state: State, submit: bool, limit: int) -> None:
    """Postula a las preparadas de un portal. Se detiene ante una verificación, el tope o una sesión perdida."""
    import importlib
    import random
    import time as _time
    from pathlib import Path

    name, sent_key = cfg.PORTALS[portal], _key("enviadas", portal)
    quota: dict = {}  # cupo diario de IA de la cuenta (para las preguntas de filtro)
    for n, (job_id, v) in enumerate(pending[: limit or len(pending)]):
        if submit and state.today(sent_key) >= conf.cap(portal):
            print("Tope diario de envíos alcanzado.")
            break
        print(f"\n· {v.get('url')}  (compatibilidad {v.get('puntaje')})")
        answerer = _answerer(api, conf, v["app"], units=portal != "linkedin", quota=quota)
        module = importlib.import_module("runner.linkedin" if portal == "linkedin" else f"runner.{portal}_apply")
        try:
            if portal == "linkedin":
                result = module.apply(page, v["url"], Path(v["cv"]), answerer, submit=submit, shots=cfg.DATA_DIR / "capturas")
            elif portal == "computrabajo":
                result = module.apply(page, v["url"], Path(v["cv"]), answerer, submit=submit, general=Path(conf.general_cvs[portal]),
                                      uploaded=state.data.setdefault(f"pdfs_{portal}", []))
            else:  # magneto, elempleo
                result = module.apply(page, v["url"], Path(v["cv"]), answerer, submit=submit)
        except Exception as e:  # noqa: BLE001 — una oferta que falla no tumba las demás ni los otros portales (2026-12-09)
            import traceback

            from runner.linkedin import ApplyResult

            traceback.print_exc()
            result = ApplyResult("error", f"Falló al postular ({type(e).__name__}): {str(e).splitlines()[0][:150] if str(e) else ''}")
        print(f"  → {result.status}{': ' + result.detail if result.detail else ''}")
        if result.unanswered:
            print("    Sin respuesta (agrégalas a [respuestas] o a tu perfil):", "; ".join(result.unanswered[:4]))
        if result.status in ("verificacion", "tope"):
            state.pause(24, f"{name}: {result.status} ({result.detail[:80]})", kind=_key("cuenta", portal))
            print(f"Paro {name} 24 horas. Si fue una verificación, entra tú a {name} y complétala.")
            break
        if (result.status == "externa" and portal == "linkedin" and not result.follow_up
                and (v.get("puntaje") or 0) >= EXTERNAL_MIN_SCORE):  # ya tiene su CV: el bot o la persona la envían
            result = _apply_outside(page, result, v, api=api, answerer=answerer, submit=submit)
        if result.follow_up:
            _hand_over(api, v, name, result.follow_up, result.answers)
        if result.status in ("sin_espacio", "perfil"):
            print(f"Paro {name}: {result.detail}")
            break
        if result.status == "sin_sesion":
            state.data.setdefault("sesion_perdida", []).append(portal)
            print(f"Sin sesión de {name}: python -m runner entrar {portal}")
            break
        if result.status == "enviada":
            try:  # una de LinkedIn postulada en Ashby o Greenhouse se registra como en la página de la empresa
                api.post(f"/applications/{v['app']}/sent", {"cv_id": v["cv_id"],
                                                            "platform": "Página de la empresa" if result.target else name})
            except ApiError as e:
                print(f"    Enviada en {name}, pero la app no la registró: {e.detail}")
            state.mark(job_id, "enviada", portal=portal, **{k: v[k] for k in ("app", "cv", "cv_id", "url", "puntaje")})
            state.count(sent_key)
        elif result.status == "saltada" and result.unanswered and quota.get("agotado"):
            print("    Sin cupo de IA para sus preguntas hoy: sigue preparada para la próxima vuelta.")
        elif result.status in ("saltada", "externa", "ya_postulada"):
            keep = {k: v[k] for k in ("cv", "cv_id", "puntaje") if k in v}  # para reintentarla si luego hay respuesta
            state.mark(job_id, result.status, portal=portal, app=v["app"], url=v["url"], **keep,
                       preguntas=result.unanswered[:6], detalle=result.detail[:200])
        state.save()
        if n < min(len(pending), limit or len(pending)) - 1:
            _time.sleep(random.uniform(*conf.pause_seconds) if result.status == "enviada" else random.uniform(8, 20))


def cmd_postular(args) -> int:
    from playwright.sync_api import sync_playwright

    from runner import browser

    conf = cfg.load()
    submit = conf.mode == "auto" and not args.prueba
    api = Api(conf.api, conf.token)
    state = State(cfg.DATA_DIR / "estado.json")
    state.data["sesion_perdida"] = []
    print("Modo AUTOMÁTICO: se envían." if submit else "Modo PRUEBA: no se envía nada.")
    if retried := _retry_answered(state, conf):
        print(f"{retried} vacantes saltadas ya tienen respuesta a sus preguntas: vuelven a la cola.")
    todo = []
    for portal, name in cfg.PORTALS.items():
        if args.portal and portal != args.portal:
            continue
        pending = _pending(state, portal)
        if not pending:
            continue
        paused = _key("cuenta", portal)
        if (until := state.pause_until(paused)) and until > datetime.now(UTC):
            print(f"{name}: postulación en pausa hasta {until:%Y-%m-%d %H:%M} UTC ({state.pause_reason(paused)}).")
            continue
        if portal == "linkedin" and not browser.has_session():
            print("El navegador del bot no tiene sesión de LinkedIn: python -m runner entrar")
            state.data["sesion_perdida"].append(portal)
            continue
        if portal == "computrabajo" and not conf.general_cvs.get(portal):
            print(f"{name}: falta «cv_general» en [{portal}] (el PDF que queda por defecto): no se postula.")
            continue
        print(f"{name}: {len(pending)} preparadas; hoy van {state.today(_key('enviadas', portal))} de {conf.cap(portal)} enviadas.")
        todo.append((portal, pending))
    if todo:
        with sync_playwright() as p:
            try:
                context = browser.open_context(p)
            except browser.BrowserUnavailableError as e:
                print(e)
                return 0
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(90_000)
            page.set_default_navigation_timeout(120_000)
            try:
                for portal, pending in todo:
                    _apply_portal(page, portal, pending, conf=conf, api=api, state=state, submit=submit, limit=args.max)
            finally:
                state.save()
                context.close()
    state.save()
    return 1 if state.data["sesion_perdida"] else 0


def _notify(text: str) -> None:
    """Aviso de escritorio al terminar una vuelta programada (si el sistema lo permite; nunca falla la vuelta)."""
    import contextlib
    import shutil
    import subprocess

    if shutil.which("notify-send"):
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["notify-send", "--app-name=CV Optimizer", "Bot de LinkedIn", text], timeout=10, check=False)


ONLINE_WAIT_SECONDS = 600  # al prender el computador la red tarda; el 15 y el 26-12 la vuelta murió sin internet en 7 s


def _wait_online(url: str, *, wait: float = ONLINE_WAIT_SECONDS, step: float = 15, connect=None, sleep=None,
                 clock=None) -> bool:
    """Espera, hasta `wait` segundos, a poder abrir una conexión con el servidor de la app. True si hay red."""
    import socket
    import time as _time
    from urllib.parse import urlsplit

    connect, sleep, clock = connect or socket.create_connection, sleep or _time.sleep, clock or _time.monotonic
    parts = urlsplit(url)
    if not parts.hostname:
        return True  # sin dirección no hay a qué probar: que siga y falle donde siempre
    address = (parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    deadline, warned = clock() + wait, False
    while True:
        try:
            connect(address, timeout=5).close()
            if warned:
                print("Volvió el internet: sigo con la vuelta.")
            return True
        except OSError:
            if clock() >= deadline:
                return False
            if not warned:
                print(f"Sin internet todavía: espero hasta {round(wait / 60)} minutos a que vuelva.")
                warned = True
            sleep(step)


def cmd_diario(_args) -> int:
    """Una vuelta completa: buscar y luego postular. Nunca corren dos vueltas a la vez."""
    import fcntl
    import traceback

    cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(cfg.DATA_DIR / "vuelta.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Ya hay una vuelta del bot corriendo: esta se omite.")
            return 0
        print(f"\n===== Vuelta del {datetime.now():%Y-%m-%d %H:%M} =====")
        from runner import telegram

        if until := telegram.paused_until():
            print(f"En pausa (pedida por Telegram) hasta {until.astimezone():%Y-%m-%d %H:%M}: no corro esta vuelta.")
            return 0
        try:
            api_url = cfg.load().api
        except cfg.ConfigError:
            api_url = ""  # el error de configuración sale abajo, donde siempre
        if api_url and not _wait_online(api_url):
            print(f"Sin internet después de {round(ONLINE_WAIT_SECONDS / 60)} minutos: no corro esta vuelta. "
                  "La siguiente lo vuelve a intentar.")
            return 1
        try:
            conf = cfg.load()
            state = State(cfg.DATA_DIR / "estado.json")
            paused = (until := state.pause_until(_key("cuenta", "linkedin"))) and until > datetime.now(UTC)
            if (conf.mentions or conf.post_searches) and not paused and "linkedin" not in state.data.get("sesion_perdida", []):
                _linkedin_posts(Api(conf.api, conf.token), conf, state)  # antes de buscar: lo enlazado va a la bandeja
        except Exception:  # noqa: BLE001 — leer las menciones nunca tumba la vuelta
            traceback.print_exc()
        try:
            cmd_buscar(argparse.Namespace(sin_cv=False, max=0, portal=None))
        except (cfg.ConfigError, ApiError):
            raise
        except Exception:  # noqa: BLE001 — si la búsqueda falla, igual se postula a lo ya preparado
            traceback.print_exc()
        try:
            watched = _watch_sites()
        except Exception:  # noqa: BLE001 — vigilar nunca tumba la vuelta
            traceback.print_exc()
            watched = []
        try:
            from runner import watch as _watch

            conf = cfg.load()
            _auto_apply_watched(Api(conf.api, conf.token), conf, State(cfg.DATA_DIR / "estado.json"), _watch.load_sites(),
                                submit=conf.mode == "auto")
        except Exception:  # noqa: BLE001 — los portales de empresas nunca tumban la vuelta
            traceback.print_exc()
        failed = ""
        try:
            code = cmd_postular(argparse.Namespace(prueba=False, max=0, portal=None))
        except (cfg.ConfigError, ApiError):
            raise
        except Exception as e:  # noqa: BLE001 — si postular falla, igual hay seguimiento y resumen
            traceback.print_exc()
            code, failed = 1, f" La postulación falló ({type(e).__name__}): la próxima vuelta lo intenta."
        try:
            conf = cfg.load()
            news = _follow_up(Api(conf.api, conf.token), State(cfg.DATA_DIR / "estado.json"))
        except Exception:  # noqa: BLE001 — el seguimiento nunca tumba la vuelta
            traceback.print_exc()
            news = ""
        settled = 0
        try:
            settled = _settle_manuals(Api(conf.api, conf.token), State(cfg.DATA_DIR / "estado.json"))
        except Exception:  # noqa: BLE001 — tampoco la limpieza de /manuales
            traceback.print_exc()
        state = State(cfg.DATA_DIR / "estado.json")
        notice = f"Hoy: {state.today('enviadas')} enviadas y {state.today('preparadas')} preparadas.{failed}"
        if settled:
            notice += f" Quité {settled} de /manuales: ya enviadas, descartadas o cerradas."
        if companies := state.today(_key("enviadas", "empresas")):
            notice += f" Portales de empresas: {companies} enviadas."
        for portal, name in cfg.PORTALS.items():
            if portal == "linkedin":
                continue
            sent, ready = state.today(_key("enviadas", portal)), state.today(_key("preparadas", portal))
            if sent or ready:
                notice += f" {name}: {sent} enviadas y {ready} preparadas."
        for portal, name in cfg.PORTALS.items():
            paused = _key("cuenta", portal)
            if (until := state.pause_until(paused)) and until > datetime.now(UTC):
                notice += f" Postulación en pausa: {state.pause_reason(paused)}. Entra tú a {name} y revisa."
        for portal in state.data.get("sesion_perdida", []):
            notice += f" El navegador del bot perdió la sesión de {cfg.PORTALS[portal]}: python -m runner entrar {portal}."
        notice += _keywords_today(state)
        print(notice)
        _notify(notice)
        questions = telegram.pending_questions(state)
        from runner import watch

        telegram.notify(notice + (f"\n\n{len(questions)} preguntas de filtro sin respuesta: /preguntas" if questions else "")
                        + ("\n\n" + watch.notice(watched) if watched else "") + ("\n\n" + news if news else ""))
        return code


# Estados de la app que resuelven una postulación manual (enviada —aunque luego la rechacen— o descartada).
_SETTLED = {**dict.fromkeys(("postulada", "en_revision", "entrevista", "oferta", "rechazada"), "ya enviada"),
            "descartada": "descartada"}


def _settle_manuals(api: Api, state: State) -> int:
    """Quita de /manuales las que la app ya da por enviadas o descartadas. La lista crecía con vacantes resueltas: el
    2026-11-29 tenía 25, entre ellas la de Unisys que el bot ya había enviado y una descartada por exigir inglés."""
    from runner import telegram

    records = [v for section in ("vistas", "vigiladas") for v in state.data.get(section, {}).values()
               if isinstance(v, dict) and v.get("url")]
    apps = {v["url"].rstrip("/"): v["app"] for v in records if v.get("app")}
    # las que el bot vio cerradas (Workday «La página que busca no existe»): el 2026-12-01 quedaban 4 en /manuales
    closed = {v["url"].rstrip("/") for v in records if v.get("estado") == "cerrada"}
    settled = []
    for item in telegram.manual_items():
        if (item.get("url") or "").rstrip("/") in closed:
            settled.append(item["id"])
            print(f"/manuales: {item.get('titulo', '')[:60]} — {item.get('empresa', '')}: la oferta cerró; la quito de la lista.")
            continue
        app_id = item.get("app") or apps.get((item.get("url") or "").rstrip("/"))
        if not app_id:
            continue
        try:
            status = api.get(f"/applications/{app_id}").get("status", "")
        except ApiError:
            continue
        if why := _SETTLED.get(status):
            settled.append(item["id"])
            print(f"/manuales: {item.get('titulo', '')[:60]} — {item.get('empresa', '')}: {why} en la app; la quito de la lista.")
    telegram.mark_manual_done(settled)
    return len(settled)


def _follow_up(api: Api, state: State) -> str:
    """Revisa en cada portal qué pasó con las postulaciones (solo lectura), pasa los cambios a la app y devuelve el
    aviso de novedades («» si no hay)."""
    from playwright.sync_api import sync_playwright

    from runner import browser
    from runner import seguimiento as sg

    previous = state.data.get("seguimiento", {})
    seen: list = []
    with sync_playwright() as p:
        try:
            context = browser.open_context(p)
        except browser.BrowserUnavailableError as e:
            print(e)
            return ""
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(45_000)
        try:
            readers = {**sg.READERS, "elempleo": lambda page: sg.read_elempleo(page, previous)}
            for portal, read in readers.items():
                try:
                    seen += read(page)
                except Exception as e:  # noqa: BLE001 — un portal que no responde no frena a los demás
                    print(f"Seguimiento: no pude leer {sg.NAMES[portal]} ({str(e)[:120]})")
        finally:
            context.close()
    changes, state.data["seguimiento"] = sg.compare(previous, seen, now=datetime.now(UTC).isoformat(timespec="minutes"))
    state.save()
    if changes:
        try:
            refs = {key: v["app"] for key, v in state.data["vistas"].items() if v.get("app")}
            moved = sg.update_app(api, changes, api.get("/applications?view=todas"), refs)
            print(f"Seguimiento: {moved} postulaciones cambiaron de estado en la app.")
        except ApiError as e:
            print(f"Seguimiento: la app no registró los cambios ({e.detail})")
    text = sg.notice(changes)
    print(text or f"Seguimiento: revisé {len(seen)} postulaciones; sin novedades.")
    return text


POSTS_PER_ROUND = 8  # publicaciones nuevas donde te etiquetaron que se leen por vuelta (cada una usa IA)


def _linkedin_posts(api: Api | None, conf: cfg.Config, state: State, *, limit: int = POSTS_PER_ROUND) -> int:
    """Vacantes publicadas como posts normales de LinkedIn (texto o afiche): las publicaciones donde etiquetaron a la
    persona y, con `[publicaciones] buscar`, las que el bot busca solo (recientes, las más nuevas primero).

    Si enlazan una oferta de un portal que el bot postula, la oferta va a la bandeja de la app (la toma `buscar`); si
    no, la publicación pasa por la app (texto e imágenes), recibe su CV si encaja y llega por Telegram con cómo
    postular. Las encontradas buscando se filtran antes sin IA (quien busca empleo, sin palabras de empleo o sin
    ninguna de `[incluir]`). Sin `api` (prueba) solo muestra lo que encontró. Devuelve cuántas trató."""
    import random
    import time as _time

    from playwright.sync_api import sync_playwright

    from runner import browser
    from runner import linkedin_posts as lp

    seen = state.data.setdefault("publicaciones", {})
    handled = 0
    with sync_playwright() as p:
        try:
            context = browser.open_context(p)
        except browser.BrowserUnavailableError as e:
            print(e)
            return 0
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(60_000)
        try:
            todo: list[tuple[str, str, bool]] = []  # (publicación, de dónde salió, si la encontró buscando)
            if conf.mentions:
                found = lp.mentions(page)
                new = [m for m in found if m.activity not in seen]
                print(f"\nLinkedIn: {len(found)} publicaciones donde te etiquetaron; {len(new)} nuevas")
                todo += [(m.activity, m.who, False) for m in new[:limit]]
            for words in conf.post_searches:
                room = conf.post_max - sum(1 for *_, searched in todo if searched)
                if room <= 0:
                    break
                _time.sleep(random.uniform(3, 7))
                queued = {activity for activity, *_ in todo}
                ids = [a for a in lp.search(page, words, period=conf.post_period) if a not in seen and a not in queued]
                print(f"LinkedIn, publicaciones con «{words}»: {len(ids)} nuevas")
                todo += [(a, f"La encontró el bot buscando «{words}» en publicaciones de LinkedIn", True) for a in ids[:room]]
            for activity, who, searched in todo:
                if handled:
                    _time.sleep(random.uniform(4, 9))  # al ritmo de una persona
                try:
                    post = lp.read_post(page, activity)
                except ValueError as e:
                    print(f"  · {lp.POST_URL.format(activity)}: {e}")
                    continue
                if api is None:
                    print(f"  · {post.author or '—'}: {post.text[:90]!r} — {len(post.images)} imagen(es), "
                          f"{len(post.links)} enlace(s), ofertas de portales: {post.job_links or 'ninguna'}"
                          + (f" [omitida: {skip['estado']}]" if searched and (skip := _skip_post(post, conf)) else ""))
                    continue
                record = (_skip_post(post, conf) if searched else None) or _handle_post(api, conf, post, who, state, page=page)
                if record is None:  # sin cupo de IA o la app ocupada: se retoma en la próxima vuelta
                    break
                seen[activity] = {"cuando": datetime.now(UTC).isoformat(timespec="seconds"), "quien": who,
                                  "autor": post.author, **record}
                handled += 1
        except lp.SessionError as e:
            print(f"LinkedIn: {e}; no se leyeron las publicaciones.")
        finally:
            if api is not None:
                state.save()
            context.close()
    return handled


def _skip_post(post, conf: cfg.Config) -> dict | None:
    """Filtros sin IA para las publicaciones que el bot encontró buscando (None si pasa)."""
    if post.job_seeker():
        return {"estado": "busca_empleo"}
    if not post.looks_like_job():
        return {"estado": "no_es_vacante"}
    if reason := _not_included(post.text, conf):
        return {"estado": "no_encaja", "motivo": reason.replace("el cargo no tiene", "no tiene")}
    return None


# Una vacante de una publicación fuera del país y no remota (las búsquedas de LinkedIn traen Ecuador, Perú, España…).
_ABROAD = re.compile(r"\b(ecuador|guayaquil|quito|cuenca ecuador|peru|lima|mexico|cdmx|monterrey|guadalajara|chile|"
                     r"santiago de chile|argentina|buenos aires|cordoba argentina|espana|madrid|barcelona|valencia espana|"
                     r"estados unidos|usa|eeuu|united states|venezuela|caracas|panama|costa rica|san jose costa rica|uruguay|"
                     r"montevideo|paraguay|bolivia|guatemala|honduras|el salvador|republica dominicana|santo domingo|brasil|"
                     r"brazil|sao paulo|puerto rico)\b")


def _abroad(detail: dict, conf: cfg.Config) -> str:
    from runner import watch

    if not conf.home_country:
        return ""
    vacancy = detail.get("vacancy") or {}
    place = watch._norm(str(vacancy.get("location") or ""))
    if not place or "remot" in watch._norm(str(vacancy.get("modality") or "")) or watch._norm(conf.home_country) in place:
        return ""
    return f"es en {vacancy.get('location')} y no es remota" if _ABROAD.search(place) else ""


def _handle_post(api: Api, conf: cfg.Config, post, who: str, state: State | None = None, page=None) -> dict | None:
    """Pasa una publicación por la app. Devuelve qué se hizo (para el estado) o None si hay que reintentar luego."""
    from hashlib import sha256

    from runner import telegram

    if reason := scam_reason(post.text):
        print(f"  · {post.url}: omitida, {reason}")
        return {"estado": "estafa", "motivo": reason}
    apps, skipped = [], ""
    for url in post.job_links:  # ofertas de portales que el bot postula: a la bandeja de la app
        body = {"url": url, "prepare": False}
        if linkedin := re.search(r"linkedin\.com/jobs/view/(\d+)", url):
            # la app no puede traer las de LinkedIn (le responde 429): el bot lee la oferta pública y manda el texto
            try:
                card, text = discover.offer(linkedin.group(1))
            except (discover.BlockedError, OSError) as e:
                card, text = None, ""
                if page is not None:  # la página pública también frena: con la sesión del navegador del bot
                    from runner import linkedin_jobs

                    try:
                        card, text = linkedin_jobs.read_offer(page, linkedin.group(1))
                    except discover.BlockedError:
                        card, text = None, ""
                if not text:
                    print(f"  · no pude leer {url} ({str(e)[:80]}); la app lo intenta")
            if card and (reason := _excluded(card, conf) or _not_included(card.title, conf)):
                print(f"  · {card.title} — {card.company}: omitida ({reason})")
                skipped = skipped or reason
                continue
            if card and text:
                body["text"] = f"{card.title}\n{card.company}\n{card.place}\n\n{text}"
        try:
            out = api.post("/vacancies", body)
            print(f"  ✓ {out.get('role') or url} — {out.get('company') or ''}: a la bandeja (enlazada en la publicación)")
            apps.append(out["id"])
        except ApiError as e:
            if e.status == 409 and e.body.get("application_id"):
                apps.append(e.body["application_id"])
            elif e.status == 429 or e.status >= 500:
                return None
            else:
                print(f"  · la app no pudo traer {url}: {e.detail}")
    if apps:
        return {"estado": "bandeja", "apps": apps}
    if skipped:  # la oferta enlazada no sirve: la publicación no se analiza como si fuera otra vacante
        return {"estado": "excluida", "motivo": skipped}
    if not post.looks_like_job():
        print(f"  · {post.url}: no parece una vacante")
        return {"estado": "no_es_vacante"}
    try:
        vacancy = api.add_vacancy(text=post.vacancy_text(), url=post.url, posted=None, images=post.images)
    except ApiError as e:
        if e.status == 429 or e.status >= 500:
            print(f"  · la app no pudo analizar {post.url} ahora: {e.detail}")
            return None
        print(f"  · {post.url}: {e.detail}")
        return {"estado": "no_es_vacante" if e.status == 422 else "error", "motivo": e.detail[:200]}
    if not vacancy.created and not vacancy.unfinished:
        return {"estado": "ya_estaba", "app": vacancy.id}
    detail = api.get(f"/applications/{vacancy.id}")
    text = detail.get("vacancy_text") or ""
    card = SimpleNamespace(title=vacancy.role, company=vacancy.company)
    reason = (scam_reason(text) or _excluded(card, conf) or _not_included(vacancy.role, conf)
              or _foreign(api, conf, vacancy.id) or _abroad(detail, conf) or _english_gap(detail, conf)
              or targeting_reason(detail, conf) or _repeated(taken := _taken_jobs(api), vacancy.company, vacancy.role, vacancy.id)
              or _crowded(taken, vacancy.company, conf, vacancy.id))
    minimum = conf.min_score("linkedin")
    if not reason and (vacancy.score is None or vacancy.score < minimum):
        reason = f"compatibilidad {vacancy.score if vacancy.score is not None else '—'} (mínimo {minimum})"
    if reason:
        _discard(api, vacancy.id, f"El bot la descartó: {reason}.")
        print(f"  · {vacancy.role} — {vacancy.company or post.author}: {reason}")
        return {"estado": "descartada", "app": vacancy.id, "motivo": reason}
    cv_path, cv_id = "", None
    try:
        cv = api.make_cv(vacancy.id)
        cv_path = str(api.download_cv(cv["id"], cfg.DATA_DIR / "cvs" / str(vacancy.id) / cv["filename"]))
        cv_id = cv["id"]
    except ApiError as e:
        print(f"        CV no generado: {e.detail}")
    from runner import linkedin_posts as lp

    emails = lp.emails_in(f"{post.text}\n{text}")
    why: list[str] = []
    if state is not None and emails and cv_path and (to := _apply_by_email(
            api, conf, state, vacancy, emails, text, Path(cv_path), cv_id, why=why)):
        return {"estado": "correo", "app": vacancy.id, "para": to}
    item = {"id": sha256(post.url.encode()).hexdigest()[:12], "url": post.url, "titulo": vacancy.role,
            "empresa": vacancy.company or post.author, "cv": cv_path, "nota": _how_to_apply(post, text, who),
            "motivo": f"no la envié por correo: {why[0]}" if why else "", "respuestas": "", "puntaje": vacancy.score,
            "app": vacancy.id}
    telegram.add_manual(item)
    print(f"  ✓ {vacancy.score:>3}  {vacancy.role} — {item['empresa']}: CV listo, enviado a Telegram (publicación)")
    return {"estado": "manual", "app": vacancy.id}


def _mail_key(to: str, vacancy) -> str:
    """La misma vacante a la misma dirección (empresa y cargo normalizados): nunca dos veces."""
    firm, role = _job_key(vacancy.company or "", vacancy.role) or ("", " ".join(vacancy.role.lower().split()))
    return f"{to.lower()}|{firm}|{role}"


def _apply_by_email(api: Api, conf: cfg.Config, state: State, vacancy, emails: list[str], vacancy_text: str,
                    cv_pdf: Path, cv_id: int | None, *, why: list[str] | None = None) -> str:
    """Postula por correo (autorizado por el dueño el 2026-11-26) cuando la vacante lo pide: desde su Gmail, con el CV de
    esa vacante y el mensaje que escribe la app. Devuelve a quién se envió, o «» si no se envió (sin configurar, tope
    del día, ya enviada, modo prueba, error): entonces la vacante sigue por Telegram para enviarla a mano, y `why`
    recibe el motivo para decírselo a la persona.

    Regla (decisión del dueño, 2026-11-28; antes: una dirección cada 30 días): nunca la misma vacante dos veces a la
    misma dirección; un cargo distinto sí puede ir al mismo reclutador, con máximo un correo al día por dirección."""
    from runner import mailer, telegram

    why = why if why is not None else []
    if not conf.mail_from or not (secret := mailer.password()):
        why.append("el correo del bot no está configurado (python -m runner correo)")
        return ""
    if state.today("correos") >= conf.mail_cap:
        print(f"        Tope de {conf.mail_cap} correos por hoy: esta va por Telegram.")
        why.append(f"ya van {conf.mail_cap} correos hoy, el tope diario")
        return ""
    recent = state.data.setdefault("correos_enviados", {})  # dirección → último día
    vacancies = state.data.setdefault("correos_vacantes", {})  # dirección|empresa|cargo → día
    today = date.today().isoformat()
    candidates = mailer.recipients(emails)
    to = next((e for e in candidates if _mail_key(e, vacancy) not in vacancies and recent.get(e.lower()) != today), "")
    if not to:
        if not candidates:
            why.append("la vacante solo trae direcciones de «no responder»")
        elif all(_mail_key(e, vacancy) in vacancies for e in candidates):
            why.append(f"ya enviaste esta misma vacante a {candidates[0]}")
        else:
            why.append(f"hoy ya le escribí a {candidates[0]} por otra vacante (máximo un correo al día por dirección)")
        return ""
    contact = (api.get("/profile") or {}).get("contact") or {}
    name = contact.get("full_name") or conf.mail_from
    subject = mailer.requested_subject(vacancy_text) or f"Postulación: {vacancy.role} — {name}"
    letter = _cover_letter(api, vacancy.id) or (
        f"Buen día.\n\nMe postulo a la vacante de {vacancy.role}" + (f" en {vacancy.company}" if vacancy.company else "")
        + ". Adjunto mi hoja de vida.\n\nQuedo atento a sus comentarios.")
    signature = "\n".join(x for x in (name, contact.get("phone"), contact.get("email") or conf.mail_from,
                                       contact.get("linkedin_url")) if x)
    body = f"{letter.strip()}\n\nCordialmente,\n{signature}\n"
    if conf.mode != "auto":
        print(f"        Modo prueba: el correo a {to} («{subject}») no se envió.")
        why.append("el bot está en modo prueba")
        return ""
    msg = mailer.build(sender=conf.mail_from, name=name, to=to, subject=subject, body=body, attachment=cv_pdf)
    try:
        mailer.send(conf.mail_from, secret, msg)
    except mailer.MailError as e:
        print(f"        Correo no enviado: {e}")
        why.append(str(e))
        return ""
    state.count("correos")
    recent[to.lower()] = today
    vacancies[_mail_key(to, vacancy)] = today
    state.save()
    try:
        api.post(f"/applications/{vacancy.id}/sent", {"cv_id": cv_id, "platform": "Correo o referido"})
        api.post(f"/applications/{vacancy.id}/notes", {"note": f"Enviada por correo a {to} · asunto «{subject}»"})
    except ApiError as e:
        print(f"        Correo enviado, pero la app no lo registró: {e.detail}")
    telegram.notify(f"Te postulé por correo: {vacancy.role}" + (f" — {vacancy.company}" if vacancy.company else "")
                    + f".\nPara: {to}\nAsunto: {subject}\nAdjunto: {cv_pdf.name}")
    print(f"  ✓ {vacancy.score:>3}  {vacancy.role}: postulada por correo a {to}")
    return to


def _buk_app(api: Api, form, offer: str) -> int | None:
    """La postulación de la app para un formulario de Buk: la de esa empresa (mismo subdominio) cuyo cargo más se
    parece, aún sin enviar; o, con el enlace de la oferta, una nueva."""
    from runner.answers import normalize

    apps = api.get("/applications?view=todas")
    apps = apps["items"] if isinstance(apps, dict) else apps
    host = f"https://{form.host}.buk.co/"
    sent = {"postulada", "en_revision", "entrevista", "oferta", "rechazada", "retirada"}
    candidates = [a for a in apps if (a.get("url") or "").startswith(host) and a.get("status") not in sent]
    words = set(re.findall(r"\w{3,}", normalize(form.role)))

    def overlap(app) -> float:
        other = set(re.findall(r"\w{3,}", normalize(app.get("role") or "")))
        return len(words & other) / max(1, len(words | other))

    best = max(candidates, key=overlap, default=None)
    if best and (overlap(best) >= 0.3 or len(candidates) == 1):
        return best["id"]
    if offer:
        try:
            return api.post("/vacancies", {"url": offer, "prepare": True})["id"]
        except ApiError as e:
            if e.status == 409 and e.body.get("application_id"):
                return e.body["application_id"]
            raise
    return None


def _buk_one(api: Api, conf: cfg.Config, page, item: dict, contact: dict, secret: str) -> str:
    """Un formulario de la cola: lo llena, lo envía y confirma el correo. Devuelve el aviso para Telegram."""
    from runner import buk_apply as buk

    form = buk.read_form(page, item["form"])
    title = f"{form.role or 'la vacante'} — {form.company or form.host}"
    app_id = _buk_app(api, form, item.get("offer", ""))
    if app_id is None:
        item["estado"] = "sin_vacante"
        return (f"Buk: no encontré «{title}» entre tus vacantes preparadas. Mándame /buk con el enlace del formulario y, "
                "separado por un espacio, el de la oferta, y la preparo.")
    detail = api.get(f"/applications/{app_id}")
    cvs = detail.get("cvs") or []
    cv = cvs[-1] if cvs else api.make_cv(app_id)
    cv_path = api.download_cv(cv["id"], cfg.DATA_DIR / "cvs" / str(app_id) / cv["filename"])
    since = buk.since_now()
    result = buk.apply(page, item["form"], cv_path, _answerer(api, conf, app_id), submit=conf.mode == "auto",
                       contact=contact, overrides=conf.answers, bank=conf.answers, legal_name=conf.legal_name)
    item["app"] = app_id
    if result.status == "saltada":
        item["estado"] = "faltan_respuestas"
        return (f"Buk, {title}: no la envié, faltan respuestas: " + "; ".join(result.unanswered)
                + ". Agrégalas a tu banco y vuelve a mandarme el /buk.")
    if result.status != "enviada":
        item["estado"] = result.status
        return f"Buk, {title}: {result.detail}."
    problem = buk.confirm_by_email(page, conf.mail_from, secret, form.host, since) if secret and conf.mail_from else (
        "falta la contraseña de correo (python -m runner correo)")
    try:
        api.post(f"/applications/{app_id}/sent", {"cv_id": cv["id"], "platform": "Página de la empresa"})
        api.post(f"/applications/{app_id}/notes", {"note": "Enviada en Buk por el bot (formulario por /buk)"
                                                           + ("; correo confirmado." if not problem else f"; {problem}.")})
    except ApiError as e:
        print(f"        La app no registró el envío: {e.detail}")
    item["estado"] = "enviada" if not problem else "enviada_sin_confirmar"
    if problem:
        return f"Buk, {title}: enviada, pero {problem}. Abre el correo «Confirma tu correo» de Buk y confírmalo tú."
    return f"✓ Postulado en Buk: {title}, con su CV ({cv['filename']}). Correo de confirmación aprobado."


def cmd_buk(_args) -> int:
    """Los formularios de Buk que la persona mandó por Telegram (/buk): llena, envía y confirma el correo."""
    import fcntl

    from playwright.sync_api import sync_playwright

    from runner import buk_apply as buk
    from runner import mailer, telegram

    lock = open(cfg.DATA_DIR / "buk.lock", "w")  # noqa: SIM115 — se mantiene abierto mientras corre
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Ya hay un envío a Buk en curso.")
        return 0
    items = buk.read_queue()
    todo = [x for x in items if x.get("estado") == "pendiente"]
    if not todo:
        print("No hay formularios de Buk pendientes.")
        return 0
    conf = cfg.load()
    api = Api(conf.api, conf.token)
    contact = (api.get("/profile") or {}).get("contact") or {}
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)  # navegador aparte: el formulario no pide sesión
        try:
            for item in todo:
                page = b.new_page(locale="es-CO", viewport={"width": 1280, "height": 900})
                try:
                    notice = _buk_one(api, conf, page, item, contact, mailer.password())
                except Exception as e:  # noqa: BLE001 — un formulario raro no detiene los demás
                    item["estado"] = "error"
                    notice = f"Buk: no pude con un formulario ({type(e).__name__}). Revísalo tú."
                finally:
                    page.close()
                print(notice)
                telegram.notify(notice)
                buk.write_queue(items)
        finally:
            b.close()
    return 0


def cmd_correo(args) -> int:
    """Guarda la contraseña de aplicación de Google para postular por correo (la escribe la persona; no se muestra)."""
    from runner import mailer

    conf = cfg.load()
    if not conf.mail_from:
        print('Primero agrega en la configuración: [correo] remitente = "tu-correo@gmail.com"')
        return 1
    print(f"Crea una contraseña de aplicación para {conf.mail_from} en https://myaccount.google.com/apppasswords "
          "(necesita la verificación en dos pasos). No es la contraseña de tu cuenta.")
    secret = getpass.getpass("Contraseña de aplicación (16 letras): ").replace(" ", "")
    try:
        mailer.check_login(conf.mail_from, secret)
    except mailer.MailError as e:
        print(e)
        return 1
    mailer.save_password(secret)
    print(f"Listo: el bot postulará por correo desde {conf.mail_from} (máximo {conf.mail_cap} al día).")
    if args.probar:
        msg = mailer.build(sender=conf.mail_from, name=conf.mail_from, to=conf.mail_from, subject="Prueba del bot de CV Optimizer",
                           body="Si te llegó este correo, el bot ya puede postular por correo por ti.", attachment=None)
        mailer.send(conf.mail_from, secret, msg)
        print(f"Te envié un correo de prueba a {conf.mail_from}.")
    return 0


def _how_to_apply(post, vacancy_text: str, who: str) -> str:
    """Cómo se postula según la publicación: correo, enlace o, si no lo dice, revisarla. Nunca se abre el enlace."""
    from runner import linkedin_posts as lp

    emails = lp.emails_in(f"{post.text}\n{vacancy_text}")  # también los del afiche (texto transcrito)
    lines = [f"{who}." if who else "Te etiquetaron en esta publicación."]
    if emails:
        lines.append(f"Cómo postular: envía tu CV a {', '.join(emails[:3])} (mira en la publicación si piden un asunto).")
    if links := post.other_links:
        lines.append("Enlace de la publicación: " + " · ".join(links[:2]))
    if not emails and not links:
        lines.append("La publicación no dice cómo postular: ábrela (quizá piden escribir por mensaje o comentar).")
    return " ".join(lines)


def cmd_menciones(args) -> int:
    """Lee las publicaciones de LinkedIn donde te etiquetaron y busca las de `[publicaciones]`; con --prueba solo muestra."""
    conf = cfg.load()
    state = State(cfg.DATA_DIR / "estado.json")
    _linkedin_posts(None if args.prueba else Api(conf.api, conf.token), conf, state, limit=args.max or POSTS_PER_ROUND)
    return 0


def cmd_seguimiento(_args) -> int:
    from runner import telegram

    conf = cfg.load()
    if news := _follow_up(Api(conf.api, conf.token), State(cfg.DATA_DIR / "estado.json")):
        telegram.notify(news)
    return 0


WATCH_PER_ROUND = 20  # ofertas de portales de empresas que la app analiza por vuelta (usan cupo de IA)


def _watch_sites(*, prepare: bool = True) -> list[dict]:
    """Revisa los portales de empresas de `[[vigilar]]` y devuelve las vacantes nuevas que encajan (no postula).

    Con `prepare`, las que encajan pasan a la app, que las analiza; las que llegan a la compatibilidad mínima reciben
    su CV y le llegan a la persona por Telegram, listas para postular."""
    from runner import watch

    sites = watch.load_sites()
    if not sites:
        return []
    state = State(cfg.DATA_DIR / "estado.json")
    new = watch.check(sites, state.data)
    state.save()
    if new:
        print("\n" + watch.notice(new))
    if prepare:
        conf = cfg.load()
        try:
            _prepare_watched(Api(conf.api, conf.token), state, sites, conf=conf)
        finally:
            state.save()
    return new


def _prepare_watched(api: Api, state: State, sites, *, limit: int = WATCH_PER_ROUND, conf: cfg.Config | None = None) -> int:
    """Las vigiladas que encajan y aún no pasan por la app: análisis, CV y Telegram. Devuelve cuántas se enviaron."""
    import urllib.error
    from hashlib import sha256

    from runner import telegram, watch

    by_name, handled, sent = {s.name: s for s in sites}, 0, 0
    taken: list | None = None  # se pide a la app solo si hay algo que revisar
    for_batch: dict[str, int] = {}
    blocked: set[str] = set()  # portales que frenaron en esta vuelta: sus ofertas esperan y no gastan cupo
    # Primero las de los portales donde el bot postula (rinden más que las que van a Telegram para que postule la persona)
    queue = sorted(state.data.get("vigiladas", {}).items(),
                   key=lambda kv: not getattr(by_name.get(kv[0].split(":", 1)[0]), "apply", False))
    for key, rec in queue:
        site = by_name.get(key.split(":", 1)[0])
        if not site or not rec.get("encaja") or "app" in rec or rec.get("listo") or site.name in blocked:
            continue
        if taken is None:
            taken = _taken_jobs(api)
        if reason := _repeated(taken, site.name, rec.get("cargo", "")) or (conf is not None and _crowded(taken, site.name, conf)):
            rec["listo"] = "repetida"
            print(f"  · {site.name}: {rec.get('cargo', '')} — {reason}")
            continue
        if not watch.matches(site, rec.get("cargo", "")):  # anotada con reglas viejas
            rec["listo"] = "no_encaja"
            continue
        if handled >= limit:
            break
        try:
            info = watch.read_posting(site, rec["url"])
        except discover.BlockedError as e:
            print(f"  {site.name}: {e}")
            blocked.add(site.name)
            continue
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            handled += 1
            print(f"  {site.name}: no se pudo abrir «{rec.get('cargo', '')}» ({str(e)[:80]})")
            continue
        handled += 1
        if not info["text"] or (info["closes"] and info["closes"] < date.today()):
            rec["listo"] = "cerrada" if info["text"] else "sin_texto"
            continue
        company = info.get("company") or site.name  # en una bolsa de empleo (Get on Board), la empresa de la oferta
        header = f"{info['title'] or rec.get('cargo', '')}\n{company}\n{info['place']}\n\n"
        try:
            vacancy = api.add_vacancy(text=header + info["text"], url=rec["url"], posted=info["posted"])
        except ApiError as e:
            print(f"  {site.name}: la app no pudo analizar «{rec.get('cargo', '')}»: {e.detail}")
            if e.status == 429 or e.status >= 500:  # sin cupo de IA o servidor ocupado: se reintenta luego
                break
            rec["listo"] = "error"
            continue
        rec["app"], rec["puntaje"] = vacancy.id, vacancy.score
        if not vacancy.created and not vacancy.unfinished:
            continue  # ya estaba en la app
        if job := _job_key(site.name, vacancy.role or rec.get("cargo", "")):
            taken.append((*job, vacancy.id))
        if vacancy.role and not watch.matches(site, vacancy.role):  # la oferta completa dice «Senior» aunque la lista no
            rec["listo"] = "no_encaja"
            _discard(api, vacancy.id, f"El bot la descartó: el cargo de la oferta («{vacancy.role}») no encaja con tus reglas.")
            print(f"  · {site.name}: {vacancy.role} — el cargo de la oferta no encaja: descartada")
            continue
        if conf is not None and (reason := _english(api, conf, vacancy.id) or _targeting(api, conf, vacancy.id)):
            rec["listo"] = "ingles" if "inglés" in reason else "punteria"
            _discard(api, vacancy.id, f"El bot la descartó: {reason}.")
            print(f"  · {site.name}: {vacancy.role} — {reason}: descartada")
            continue
        if vacancy.score is None or vacancy.score < site.min_score:
            _discard(api, vacancy.id, f"El bot la descartó: compatibilidad {vacancy.score if vacancy.score is not None else '—'} "
                                      f"(mínimo {site.min_score}).")
            print(f"  · {site.name}: {vacancy.role} — compatibilidad {vacancy.score}: descartada")
            continue
        cv_path = ""
        try:
            cv = api.make_cv(vacancy.id)
            cv_path = str(api.download_cv(cv["id"], cfg.DATA_DIR / "cvs" / str(vacancy.id) / cv["filename"]))
            rec["cv"], rec["cv_id"] = cv_path, cv["id"]
        except ApiError as e:
            print(f"        CV no generado: {e.detail}")
        if site.apply:  # la postula el bot: solo (Teamtailor) o en el lote con la sesión de la persona (SuccessFactors)
            rec["estado"] = "preparada"
            if site.portal in watch.LOGIN_APPLY:
                for_batch[site.name] = for_batch.get(site.name, 0) + 1
            print(f"  ✓ {vacancy.score:>3}  {vacancy.role} — {site.name}: CV listo, "
                  + ("pendiente para el lote" if site.portal in watch.LOGIN_APPLY else "el bot la postula en esta vuelta"))
            continue
        note = {"workday": f"Postúlate en el portal de {site.name} (Workday): pide tu cuenta en esa empresa; el bot aún no postula ahí.",
                "eightfold": f"Postúlate en la página de empleos de {site.name}: pide tu cuenta allí; el bot aún no postula ahí.",
                "getonbrd": "Postúlate en Get on Board: pide tu cuenta allí (Google, LinkedIn o GitHub); el bot aún no postula ahí.",
                **dict.fromkeys(("recruitee", "greenhouse", "lever", "ashby", "smartrecruiters", "teamtailor", "buk", "gupy", "muevete"),
                                f"Postúlate en la página de empleos de {site.name}: su formulario pide cuenta o captcha, así que el bot no puede."),
                }.get(site.portal, f"Postúlate en el portal de {site.name}: pide iniciar sesión (con captcha), así que el bot no puede.")
        if info["closes"]:
            note += f" Cierra el {info['closes']:%d/%m/%Y}."
        item = {"id": sha256(rec["url"].encode()).hexdigest()[:12], "url": rec["url"], "titulo": vacancy.role or rec.get("cargo", ""),
                "empresa": company, "cv": cv_path, "nota": note, "motivo": "", "respuestas": "", "puntaje": vacancy.score,
                "app": vacancy.id}
        telegram.add_manual(item)
        sent += 1
        print(f"  ✓ {vacancy.score:>3}  {item['titulo']} — {site.name}: CV listo, enviado a Telegram")
    for name, count in for_batch.items():
        telegram.notify(f"{count} oferta(s) nueva(s) de {name} lista(s) para postular, cada una con su CV. En tu computador: "
                        f"python -m runner lote {name.lower()} — entras tú (contraseña y captcha) y el bot postula.")
    return sent


def _cover_letter(api: Api, application_id: int) -> str:
    """El mensaje al reclutador que escribe la app (verificado contra el perfil); vacío si no se pudo."""
    try:
        return (api.post(f"/applications/{application_id}/cover") or {}).get("text", "")
    except ApiError as e:
        print(f"        No se pudo escribir la carta: {e.detail}")
        return ""


AUTO_APPLY_PER_ROUND = 10  # postulaciones por vuelta en portales de empresas sin cuenta (Teamtailor)


def _auto_apply_watched(api: Api, conf: cfg.Config, state: State, sites, *, submit: bool,
                        limit: int = AUTO_APPLY_PER_ROUND) -> int:
    """Postula sola a las ofertas preparadas de los portales de empresas sin cuenta (`postular = true`, Teamtailor),
    cada una con su CV. Las que quedan con preguntas sin respuesta esperan a que la persona las responda (Telegram)."""
    import random
    import time as _time

    from playwright.sync_api import sync_playwright

    from runner import (
        aira_apply,
        ashby_apply,
        browser,
        eightfold_apply,
        greenhouse_apply,
        gupy_apply,
        teamtailor_apply,
        watch,
    )

    modules = {"teamtailor": teamtailor_apply, "gupy": gupy_apply, "muevete": aira_apply, "eightfold": eightfold_apply,
               "greenhouse": greenhouse_apply, "ashby": ashby_apply}

    todo = []
    for site in sites:
        if not site.apply or site.portal not in watch.AUTO_APPLY:
            continue
        for key, rec in _batch_pending(state, site):
            if not rec.get("cv") or not Path(rec["cv"]).is_file() or not rec.get("cv_id"):
                continue
            if rec.get("estado") in ("error", "verificacion"):
                continue
            questions = rec.get("preguntas") or []
            if rec.get("estado") == "saltada" and not (questions and all(_answerable(q, conf, site.answers) for q in questions)):
                continue  # espera respuestas; sin preguntas (oferta cerrada, sin CV adjunto…) no se reintenta sola
            todo.append((site, key, rec))
    todo = _not_sent_yet(api, state, todo, limit)
    if not todo:
        return 0
    contact = (api.get("/profile") or {}).get("contact") or {}
    if not (contact.get("full_name") and contact.get("email") and contact.get("phone")):
        print("Falta tu nombre, correo o teléfono en el perfil de la app: no postulo en portales de empresas.")
        return 0
    print(("\nPortales de empresas (se envían):" if submit else "\nPortales de empresas (modo prueba):") + f" {len(todo)} oferta(s)")
    sent, quota, stopped = 0, {}, set()
    with sync_playwright() as p:
        try:
            context = browser.open_context(p)
        except browser.BrowserUnavailableError as e:
            print(e)
            return 0
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(60_000)
        try:
            for n, (site, _job_key, rec) in enumerate(todo):
                if site.name in stopped:
                    continue
                print(f"\n· {site.name}: {rec.get('cargo', '')}  (compatibilidad {rec.get('puntaje')})")
                answerer = _answerer(api, conf, rec["app"], units=True, quota=quota)
                try:
                    extra = {"title": rec.get("cargo", "")} if site.portal == "muevete" else {}  # AIRA: ¿es su formulario?
                    if site.portal == "eightfold":  # sin confirmación, una captura para revisarla
                        extra["shots"] = cfg.DATA_DIR / "capturas"
                    result = modules[site.portal].apply(page, rec["url"], Path(rec["cv"]), answerer, submit=submit,
                                                        contact=contact, overrides=site.answers,
                                                        cover=lambda app=rec["app"]: _cover_letter(api, app), **extra)
                except Exception as e:  # noqa: BLE001 — una oferta rara no tumba las demás
                    result = teamtailor_apply.ApplyResult("error", f"Falló al llenar el formulario: {str(e)[:150]}")
                print(f"  → {result.status}{': ' + result.detail if result.detail else ''}")
                if result.unanswered:
                    print("    Sin respuesta (respóndelas por Telegram: /preguntas):", "; ".join(result.unanswered[:4]))
                if result.status == "enviada":
                    try:
                        api.post(f"/applications/{rec['app']}/sent", {"cv_id": rec["cv_id"], "platform": "Página de la empresa"})
                    except ApiError as e:
                        print(f"    Enviada en {site.name}, pero la app no la registró: {e.detail}")
                    rec["estado"] = "enviada"
                    state.count(_key("enviadas", "empresas"))
                    sent += 1
                    if result.follow_up:  # p. ej. confirmar la postulación desde el correo
                        _hand_over(api, rec, site.name, result.follow_up)
                elif result.status == "verificacion":
                    rec["estado"] = "verificacion"
                    stopped.add(site.name)  # no insistir en ese portal en esta vuelta
                    _hand_over(api, {**rec, "url": rec["url"]}, site.name, result.detail, result.answers)
                elif result.status in ("sin_sesion", "perfil"):  # vale para todo el portal: se avisa y se sigue luego
                    stopped.add(site.name)
                    from runner import telegram
                    telegram.notify(f"{site.name}: {result.detail}")
                elif result.status in ("saltada", "ya_postulada", "error"):
                    rec["estado"] = result.status
                    rec["preguntas"], rec["detalle"] = result.unanswered[:6], result.detail[:200]
                    if result.follow_up:  # p. ej. la empresa pide respuestas sin IA: la envía la persona
                        _hand_over(api, rec, site.name, result.follow_up, result.answers)
                state.save()
                if n < len(todo) - 1:
                    _time.sleep(random.uniform(20, 40) if result.status == "enviada" else random.uniform(3, 8))
        finally:
            state.save()
            context.close()
    return sent


def cmd_vigilar(_args) -> int:
    from runner import telegram, watch

    if not watch.load_sites():
        print("No hay portales para vigilar: agrega [[vigilar]] a la configuración (ver runner/README.md).")
        return 0
    new = _watch_sites()
    if new:
        telegram.notify(watch.notice(new))
    else:
        print("Sin vacantes nuevas que encajen en los portales vigilados.")
    return 0


SENT_STATUSES = ("postulada", "en_revision", "entrevista", "oferta", "rechazada")  # en la app: ya se envió


def _not_sent_yet(api: Api, state: State, todo: list, limit: int) -> list:
    """Nunca dos veces la misma: si la app ya la tiene enviada (la persona la mandó, o una vuelta perdió su registro
    en el estado: pasó el 2026-11-24 con Mercado Libre), se marca «ya_postulada» y se sigue con la siguiente."""
    out = []
    for site, key, rec in todo:
        if limit and len(out) >= limit:
            break
        try:
            status = (api.get(f"/applications/{rec['app']}") or {}).get("status", "")
        except ApiError:
            status = ""
        if status in SENT_STATUSES:
            rec["estado"] = "ya_postulada"
            print(f"· {site.name}: {rec.get('cargo', '')} ya figura enviada en la app: no se repite.")
            continue
        out.append((site, key, rec))
    state.save()
    return out


def _offer_answers(site_answers: dict[str, str], rec: dict) -> dict[str, str]:
    """Las respuestas de un portal más las de una oferta (`respuestas` en su registro del estado), que van primero: p. ej.
    los códigos de una práctica de Bancolombia, que solo valen para esa oferta (sacados de su PDF)."""
    answers = dict(rec.get("respuestas") or {})
    answers.update({k: v for k, v in site_answers.items() if k not in answers})
    return answers


def _batch_pending(state: State, site) -> list[tuple[str, dict]]:
    """Las ofertas de un portal con «postular» que la app ya analizó, encajan y aún no se enviaron."""
    from runner import watch

    out = []
    for key, rec in state.data.get("vigiladas", {}).items():
        if not key.startswith(site.name + ":") or "app" not in rec or rec.get("listo"):
            continue
        if rec.get("estado") in ("enviada", "ya_postulada", "descartada", "cerrada"):
            continue
        if (rec.get("puntaje") or 0) < site.min_score or not watch.matches(site, rec.get("cargo", "")):
            continue
        out.append((key, rec))
    return out


WORKDAY_SOURCE = ["careers", "career", "sitio web", "website", "pagina web", "company site", "linkedin", "job site", "portal"]


def _workday_person(conf: cfg.Config, profile: dict):
    """Nombre legal partido, dirección (del banco, sin la ciudad), teléfono, enlaces y nivel de inglés para Workday."""
    from runner import answers
    from runner import workday_apply as wd

    contact = profile.get("contact") or {}
    first, last, second = wd.split_legal_name(conf.legal_name or contact.get("full_name", ""))
    city = (contact.get("city") or "").split(",")[0].strip()
    address = answers.bank_answer("tu direccion", conf.answers) or ""
    address = address.split(f", {city}")[0] if city and f", {city}" in address else address
    return wd.Person(first, last, second, address, city, contact.get("phone", ""), contact.get("linkedin_url", ""),
                     contact.get("github_url", ""), answers.bank_answer("nivel de ingles", conf.answers) or "",
                     postal=answers.bank_answer("codigo postal", conf.answers) or "",
                     region=answers.bank_answer("departamento de residencia", conf.answers) or "")


def _batch_ready(api: Api, state: State, site, limit: int = 0) -> list[tuple[str, dict]]:
    """Las ofertas preparadas de un portal de empresa, cada una con su CV (las de antes de este modo no lo guardaban)."""
    pending = _batch_pending(state, site)[: limit or None]
    for _key, rec in pending:
        if rec.get("cv") and Path(rec["cv"]).is_file() and rec.get("cv_id"):
            continue
        try:
            cvs = api.get(f"/applications/{rec['app']}").get("cvs") or []
            cv = cvs[-1] if cvs else api.make_cv(rec["app"])
            rec["cv"] = str(api.download_cv(cv["id"], cfg.DATA_DIR / "cvs" / str(rec["app"]) / cv["filename"]))
            rec["cv_id"] = cv["id"]
        except ApiError as e:
            print(f"  {rec.get('cargo', '')}: sin CV ({e.detail})")
    state.save()
    return [(k, r) for k, r in pending if r.get("cv")]


def _batch_apply(api: Api, conf: cfg.Config, state: State, site, page, pending: list[tuple[str, dict]], *,
                 submit: bool) -> list[tuple[str, str]]:
    """Postula, con la sesión ya abierta en `page`, a las ofertas preparadas de un portal (SuccessFactors o Workday).
    Devuelve (cargo, resultado) de cada una."""
    from runner import successfactors_apply as sf

    workday = site.portal == "workday"
    if workday:
        from runner import workday_apply as wd

        profile = api.get("/profile") or {}
        person = _workday_person(conf, profile)
    results = []
    for key, rec in pending:
        print(f"\n· {rec.get('cargo', '')}  (compatibilidad {rec.get('puntaje')})")
        answerer = _answerer(api, conf, rec["app"], units=True)
        if workday:
            shot = cfg.DATA_DIR / "capturas" / f"workday_{site.name.lower()}_{key.split(':')[-1]}.png"
            try:
                result = wd.apply(page, rec["url"], Path(rec["cv"]), answerer, submit=submit, profile=profile,
                                  person=person, overrides={**conf.answers, **_offer_answers(site.answers, rec)},
                                  source=WORKDAY_SOURCE, shot=None if submit else shot)
            except Exception as e:  # noqa: BLE001 — una oferta rara no tumba el lote
                from runner.linkedin import ApplyResult

                result = ApplyResult("error", f"Falló al llenar el formulario: {str(e)[:150]}")
            if result.follow_up:  # p. ej. un formulario solo para humanos: la persona la envía
                _hand_over(api, rec, site.name, result.follow_up, result.answers)
        else:
            result = sf.apply(page, rec["url"], Path(rec["cv"]), answerer, submit=submit, full_name=site.signature,
                              overrides=_offer_answers(site.answers, rec), login_url=site.login_url)
        print(f"  → {result.status}{': ' + result.detail if result.detail else ''}")
        if result.unanswered:
            print("    Sin respuesta:", "; ".join(result.unanswered[:4]))
        if workday and result.status == "revisada":
            print(f"    Captura de la revisión (lo que se habría enviado): {shot}")
        results.append((rec.get("cargo", ""), result.status))
        if result.status == "enviada":
            try:
                api.post(f"/applications/{rec['app']}/sent", {"cv_id": rec["cv_id"], "platform": "Página de la empresa"})
            except ApiError as e:
                print(f"    Enviada en {site.name}, pero la app no la registró: {e.detail}")
        if result.status in ("enviada", "ya_postulada", "saltada"):
            # una cerrada no se reintenta (las saltadas sí, por si ya tienen respuesta a sus preguntas)
            rec["estado"] = "cerrada" if workday and result.detail == wd.CLOSED else result.status
            if result.unanswered:
                rec["preguntas"] = result.unanswered[:6]
        state.save()
        if result.status == "sin_sesion":
            print("La sesión venció: corre el lote otra vez y entra.")
            break
    return results


def _lote_workday(api: Api, conf: cfg.Config, sites, *, submit: bool, limit: int = 0, minutes: int = 30) -> int:
    """Varias empresas de Workday a la vez (pedido del dueño, 2026-11-30): una pestaña de inicio de sesión por empresa
    en la ventana del bot; la persona entra en cada una (o pide su contraseña con «¿Ha olvidado su contraseña?») y el
    bot postula en cada empresa apenas ve su sesión. Nunca escribe ni guarda contraseñas."""
    import time

    from playwright.sync_api import sync_playwright

    from runner import browser, telegram
    from runner import workday_apply as wd

    state = State(cfg.DATA_DIR / "estado.json")
    batches = [(site, ready) for site in sites if (ready := _batch_ready(api, state, site, limit))]
    if not batches:
        print("No hay ofertas de Workday pendientes.")
        return 0
    print(("Modo AUTOMÁTICO: se envían." if submit else "Modo PRUEBA: se llena todo y no se envía.")
          + f" {sum(len(r) for _, r in batches)} oferta(s) en {len(batches)} empresa(s):")
    for site, ready in batches:
        for _key, rec in ready:
            print(f"  · {site.name}: {rec.get('puntaje')}  {rec.get('cargo', '')}")
    results: list[tuple[str, str, str]] = []
    with sync_playwright() as p:
        try:
            context = browser.open_context(p)
        except browser.BrowserUnavailableError as e:
            print(e)
            return 1
        try:
            waiting = []
            for n, (site, ready) in enumerate(batches):
                tab = context.pages[0] if n == 0 and context.pages else context.new_page()
                tab.set_default_timeout(60_000)
                wd.open_login(tab, site.login_url)
                waiting.append((site, ready, tab))
            print(f"\nEn la ventana del bot hay una pestaña por empresa ({', '.join(s.name for s, _, _ in waiting)}). "
                  "Entra en cada una con tu correo y tu contraseña. Si no tienes contraseña (creaste la cuenta con Google), "
                  "pulsa «¿Ha olvidado su contraseña?», abre el correo de Workday donde quieras, pon la contraseña nueva y "
                  f"entra con ella en la pestaña. Postulo en cada empresa apenas entres; tienes {minutes} minutos.")
            deadline, last_note = time.monotonic() + minutes * 60, time.monotonic()
            while waiting and time.monotonic() < deadline:
                inside = next((w for w in waiting if wd.logged_in(w[2])), None)
                if inside is None:
                    if time.monotonic() - last_note >= 60:
                        last_note = time.monotonic()
                        print(f"    (esperando que entres en: {', '.join(s.name for s, _, _ in waiting)})", flush=True)
                    time.sleep(3)
                    continue
                waiting.remove(inside)
                site, ready, tab = inside
                print(f"\n== {site.name}: sesión abierta; {len(ready)} oferta(s).", flush=True)
                started = time.monotonic()
                try:
                    results += [(site.name, cargo, status) for cargo, status in
                                _batch_apply(api, conf, state, site, tab, ready, submit=submit)]
                except ApiError as e:  # la app no respondió (p. ej. 504): esa empresa queda para el próximo lote
                    print(f"{site.name}: la app no respondió ({e.detail}); sigo con las demás.")
                deadline += time.monotonic() - started  # postular no gasta el tiempo para entrar en las demás
            for site, _ready, _tab in waiting:
                print(f"{site.name}: no entraste a tiempo; ahí no se postuló nada.")
        finally:
            state.save()
            context.close()
    sent = sum(1 for *_, status in results if status == "enviada")
    summary = f"Lote de Workday: {sent} enviada(s) de {len(results)}." + "".join(
        f"\n· {name}: {cargo[:55]}: {status}" for name, cargo, status in results)
    print("\n" + summary)
    if submit:
        telegram.notify(summary)
    return 0


def cmd_lote(args) -> int:
    """Postula a las ofertas preparadas de un portal de empresa (SuccessFactors, Workday) con la sesión que abre la
    persona: ella entra en la ventana del bot (contraseña y captcha) y el bot postula enseguida a todas, cada una con
    su CV. Varias empresas de Workday a la vez: `lote accenture dxc kyndryl` o `lote workday` (todas)."""
    from playwright.sync_api import sync_playwright

    from runner import browser, telegram, watch
    from runner import successfactors_apply as sf

    conf = cfg.load()
    api = Api(conf.api, conf.token)
    submit = conf.mode == "auto" and not args.prueba
    names = [n.lower() for n in (args.sitio if isinstance(args.sitio, list) else [args.sitio])]
    available = [s for s in watch.load_sites() if s.apply]
    if names == ["workday"]:
        sites = [s for s in available if s.portal == "workday"]
    else:
        sites = [s for name in names for s in available if s.name.lower() == name]
        if missing := [n for n in names if n not in {s.name.lower() for s in sites}]:
            print(f"No hay un [[vigilar]] con postular = true para: {', '.join(missing)}.")
            return 2
    if not sites:
        print("No hay empresas de Workday con postular = true en la configuración.")
        return 2
    if len(sites) > 1 or names == ["workday"]:
        if other := [s.name for s in sites if s.portal != "workday"]:
            print(f"Varias empresas a la vez solo en Workday ({', '.join(other)} no lo es): corre su lote aparte.")
            return 2
        return _lote_workday(api, conf, sites, submit=submit, limit=args.max)
    site = sites[0]
    if site.portal in watch.AUTO_APPLY:  # sin cuenta: el bot postula solo (también en cada vuelta)
        state = State(cfg.DATA_DIR / "estado.json")
        sent = _auto_apply_watched(api, conf, state, [site], submit=submit, limit=args.max or 50)
        print(f"\n{site.name}: {sent} enviada(s).")
        return 0
    workday = site.portal == "workday"
    if submit and not site.signature and not workday:
        print(f"Falta «firma» en el [[vigilar]] de {site.name}: el nombre completo con el que aceptas la declaración.")
        return 2
    state = State(cfg.DATA_DIR / "estado.json")
    pending = _batch_ready(api, state, site, args.max)
    if not pending:
        print(f"No hay ofertas de {site.name} pendientes.")
        return 0
    print(("Modo AUTOMÁTICO: se envían." if submit else "Modo PRUEBA: se llena todo y no se envía.")
          + f" {len(pending)} oferta(s) de {site.name}:")
    for _key, rec in pending:
        print(f"  · {rec.get('puntaje')}  {rec.get('cargo', '')}")
    general = conf.general_cvs.get("computrabajo", "")
    results = []
    with sync_playwright() as p:
        try:
            context = browser.open_context(p)
        except browser.BrowserUnavailableError as e:
            print(e)
            return 1
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(60_000)
        try:
            print(f"\nEntra a {site.name} en la ventana del bot (correo, contraseña y captcha). No la cierres: sigo solo.")
            if workday:
                from runner import workday_apply as wd

                if not wd.wait_login(page, site.login_url):
                    print("No entraste en 15 minutos: no se postuló nada.")
                    return 1
            elif not sf.wait_login(page, site.login_url):
                print("No entraste en 15 minutos: no se postuló nada.")
                return 1
            results = _batch_apply(api, conf, state, site, page, pending, submit=submit)
            # Subir el CV en el formulario también lo cambia en el perfil (aunque no se envíe): se deja el general.
            if not workday and general and any(s in ("enviada", "revisada") for _, s in results):
                shot = cfg.DATA_DIR / "capturas" / f"{site.name.lower()}_perfil.png"
                problem = sf.restore_cv(page, site.login_url, Path(general), shot=shot)
                print("CV general de vuelta en tu perfil." if not problem else
                      f"No pude dejar el CV general en tu perfil ({problem}). Captura: {shot}. Cámbialo tú en «Mis documentos».")
        finally:
            state.save()
            context.close()
    sent = sum(1 for _, s in results if s == "enviada")
    summary = f"Lote de {site.name}: {sent} enviada(s) de {len(results)}." + "".join(
        f"\n· {cargo[:60]}: {status}" for cargo, status in results)
    print("\n" + summary)
    if submit:
        telegram.notify(summary)
    return 0


def cmd_manual(args) -> int:
    """Agrega una postulación que debe enviar la persona (captcha, cédula o cuenta propia) y se la manda por Telegram."""
    from hashlib import sha256

    from runner import telegram

    cv = str(Path(args.cv).expanduser().resolve()) if args.cv else ""
    if cv and not Path(cv).is_file():
        print(f"No existe el CV: {cv}")
        return 2
    item = {"id": sha256(args.url.encode()).hexdigest()[:12], "url": args.url, "titulo": args.titulo,
            "empresa": args.empresa, "cv": cv, "nota": args.nota or "", "motivo": args.motivo or "",
            "respuestas": str(Path(args.respuestas).expanduser().resolve()) if args.respuestas else "",
            "puntaje": args.puntaje}
    sent = telegram.add_manual(item)
    print(f"Agregada: {args.titulo} — {args.empresa}." + (" Enviada por Telegram." if sent else " (Telegram no configurado)"))
    return 0


def cmd_telegram(args) -> int:
    """Configura y corre el bot de Telegram del dueño (avisos y control desde el celular)."""
    import getpass

    from runner import schedule, telegram

    if args.accion == "configurar":
        print("1. En Telegram, habla con @BotFather, envía /newbot y sigue los pasos.")
        try:
            telegram.save_token(getpass.getpass("2. Pega aquí el token que te dio (no se verá): "))
            client = telegram.Client(telegram.token())
            me = client.call("getMe")
        except telegram.TelegramError as e:
            print(e)
            return 1
        code = telegram.pending_code() or telegram.new_code()
        telegram.save_code(code)
        print(f"3. Abre tu bot @{me.get('username')} en Telegram y escríbele exactamente:  /start {code}")
        print("   (solo ese chat podrá usar el bot; te espero 10 minutos aquí)")
        chat = telegram.pair(client, code)
        if not chat:
            print("No llegó todavía. Si ya instalaste el servicio (python -m runner telegram instalar), tu bot seguirá")
            print(f"esperando «/start {code}» sin límite de tiempo.")
            return 1
        client.send(chat, "¡Listo! Desde aquí te aviso lo que solo tú puedes hacer.\n\n" + telegram.HELP)
        print("Emparejado. Ahora deja el bot escuchando siempre: python -m runner telegram instalar")
        return 0
    if args.accion == "instalar":
        workdir = Path(__file__).resolve().parent.parent
        try:
            schedule.install_listener(sys.executable, workdir, cfg.DATA_DIR / "telegram.log")
        except schedule.ScheduleError as e:
            print(e, file=sys.stderr)
            return 2
        print("El bot de Telegram queda escuchando (también al encender el computador).")
        return 0
    if args.accion == "quitar":
        schedule.remove_listener()
        print("Listo: el bot de Telegram ya no escucha.")
        return 0
    tok, chat = telegram.token(), telegram.chat_id()
    if tok and not chat and args.accion == "escuchar" and (code := telegram.pending_code()):
        print(f"Esperando «/start {code}» en Telegram para emparejar…")
        client = telegram.Client(tok)
        chat = telegram.pair(client, code, minutes=60 * 24 * 365)
        if chat:
            client.send(chat, "¡Listo! Desde aquí te aviso lo que solo tú puedes hacer.\n\n" + telegram.HELP)
    if not tok or not chat:
        print("Falta configurarlo: python -m runner telegram configurar")
        return 1
    if args.accion == "probar":
        return 0 if telegram.notify("Prueba del bot: todo bien.") else 1
    print("Escuchando mensajes de Telegram… (Ctrl+C para salir)")
    telegram.serve(telegram.Client(tok), chat)
    return 0


def cmd_programar(args) -> int:
    from pathlib import Path

    from runner import schedule

    if args.quitar:
        schedule.remove()
        print("Listo: el bot ya no corre solo.")
        return 0
    cfg.load()  # la configuración y el token deben estar bien antes de programar
    workdir = Path(__file__).resolve().parent.parent
    log = cfg.DATA_DIR / "registro.log"
    try:
        nxt = schedule.install(sys.executable, workdir, args.horas, log)
    except schedule.ScheduleError as e:
        print(e, file=sys.stderr)
        return 2
    print(f"Programado a las {', '.join(schedule.normalize_times(args.horas))} cada día, con el código de {workdir}.")
    print(f"Próxima vuelta: {nxt or '(systemd no la informó)'}")
    print(f"Lo que hace cada vuelta queda en {log}. Quitarlo: python -m runner programar --quitar")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m runner", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("configurar").set_defaults(fn=cmd_configurar)
    sub.add_parser("token").set_defaults(fn=cmd_token)
    entrar = sub.add_parser("entrar")
    entrar.add_argument("portal", nargs="?", default="linkedin", choices=list(LOGINS),
                        help="linkedin (si no se dice), computrabajo, magneto, elempleo o bancolombia")
    entrar.set_defaults(fn=cmd_entrar)
    importar = sub.add_parser("importar")
    importar.add_argument("pdf", help="ruta del PDF (tu CV o «Guardar en PDF» de tu perfil de LinkedIn)")
    importar.set_defaults(fn=cmd_importar)
    buscar = sub.add_parser("buscar")
    buscar.add_argument("--sin-cv", action="store_true", help="solo analizar, sin generar el CV")
    buscar.add_argument("--max", type=int, default=0, help="preparar como mucho N vacantes en esta vuelta")
    buscar.add_argument("--portal", choices=list(cfg.PORTALS), help="solo este portal")
    buscar.set_defaults(fn=cmd_buscar)
    lote = sub.add_parser("lote", help="postular a las ofertas preparadas de un portal de empresa (entras tú; el bot postula)")
    lote.add_argument("sitio", nargs="+", help="el «nombre» del [[vigilar]] (p. ej. bancolombia); varias de Workday a la "
                                               "vez, o «workday» para todas")
    lote.add_argument("--prueba", action="store_true", help="llenar todo sin pulsar «Aplicar»")
    lote.add_argument("--max", type=int, default=0, help="como mucho N ofertas")
    lote.set_defaults(fn=cmd_lote)
    postular = sub.add_parser("postular")
    postular.add_argument("--prueba", action="store_true", help="llegar a la revisión y descartar, aunque el modo sea auto")
    postular.add_argument("--max", type=int, default=0, help="como mucho N vacantes en esta vuelta")
    postular.add_argument("--portal", choices=list(cfg.PORTALS), help="solo este portal")
    postular.set_defaults(fn=cmd_postular)
    sub.add_parser("diario").set_defaults(fn=cmd_diario)
    sub.add_parser("vigilar").set_defaults(fn=cmd_vigilar)
    sub.add_parser("buk", help="envía los formularios de Buk que mandaste por Telegram con /buk").set_defaults(fn=cmd_buk)
    correo = sub.add_parser("correo", help="guarda la contraseña de aplicación de Google para postular por correo")
    correo.add_argument("--probar", action="store_true", help="además, te envía un correo de prueba a ti mismo")
    correo.set_defaults(fn=cmd_correo)
    menciones = sub.add_parser("menciones", help="vacantes en publicaciones de LinkedIn: donde te etiquetan y las que busca")
    menciones.add_argument("--prueba", action="store_true", help="solo leer y mostrar; no pasa nada a la app")
    menciones.add_argument("--max", type=int, default=0)
    menciones.set_defaults(fn=cmd_menciones)
    sub.add_parser("seguimiento", help="revisa en cada portal qué pasó con tus postulaciones y te avisa").set_defaults(
        fn=cmd_seguimiento)
    manual = sub.add_parser("manual", help="una postulación que envías tú; te llega por Telegram con su CV")
    manual.add_argument("url")
    manual.add_argument("--titulo", required=True)
    manual.add_argument("--empresa", required=True)
    manual.add_argument("--cv", help="ruta del CV en PDF")
    manual.add_argument("--nota", help="qué te pide el formulario")
    manual.add_argument("--motivo", help="por qué encaja contigo")
    manual.add_argument("--respuestas", help="archivo con respuestas sugeridas")
    manual.add_argument("--puntaje", type=int)
    manual.set_defaults(fn=cmd_manual)
    tg = sub.add_parser("telegram")
    tg.add_argument("accion", nargs="?", default="escuchar", choices=["configurar", "instalar", "quitar", "probar", "escuchar"])
    tg.set_defaults(fn=cmd_telegram)
    programar = sub.add_parser("programar")
    programar.add_argument("--horas", nargs="+", default=["09:17", "15:47"], help="horas del día (HH:MM)")
    programar.add_argument("--quitar", action="store_true", help="dejar de correrlo solo")
    programar.set_defaults(fn=cmd_programar)
    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except cfg.ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    except ApiError as e:
        if e.status == 401:
            print("La app rechazó el token del bot (¿revocado?). Crea otro: Perfil → Bot de LinkedIn.", file=sys.stderr)
        else:
            print(f"La app respondió con un error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
