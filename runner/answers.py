"""Respuestas para los formularios: banco de la persona, motor de preguntas de la app y emparejar con opciones.

Sin navegador ni red: todo se puede probar. Lo que no sale del banco ni del perfil (vía la app) no se responde y
la vacante se salta, salvo las preguntas de experiencia, que `sin_evidencia` decide.
"""

import math
import re
import unicodedata
from datetime import date

YEARS = re.compile(r"\b(cu[aá]nt[oa]s?|how many)\b.*\b(a[nñ]os|years?|meses|months?)\b"
                   r"|\b(cu[aá]nto tiempo|how long)\b.*\b(experiencia|experience|trabaj|llevas)", re.I)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_YES = {"si", "sí", "yes", "true", "1"}
_NO = {"no", "false", "0"}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[*¿?¡!:]", " ", text)).strip()


# Preguntas contra bots (Zone & Co, 2026-11-28: «Are you applying via an automated script or spoofing?», «To confirm you
# are a human applicant, select the THIRD option»). El bot nunca las responde: sería mentir o burlar el control. Tampoco
# se le preguntan a la persona por Telegram (si respondiera «No», el bot mentiría al enviar): esa vacante la envía ella.
BOT_CHECK = re.compile(r"automated (script|tool|application)|spoofing|human applicant|confirm (that )?you are (a )?human|"
                       r"are you (a )?(human|robot|bot)\b|not a (robot|bot)|no soy un robot|eres (un )?humano|"
                       r"(script|bot|programa) autom[aá]tico", re.I)


def bot_check(question: str) -> bool:
    return bool(BOT_CHECK.search(question or ""))


def bank_answer(question: str, bank: dict[str, str]) -> str | None:
    """Respuesta del banco: cada clave es una lista de patrones separados por «|» (sin tildes)."""
    q = normalize(question)
    for patterns, value in bank.items():
        if any(p.strip() and normalize(p) in q for p in patterns.split("|")):
            return value
    return None


def is_years(question: str) -> bool:
    return bool(YEARS.search(normalize(question)))


def asks_months(question: str) -> bool:
    """«¿Cuántos meses de experiencia…?»: la respuesta va en meses, no en años."""
    q = normalize(question)
    return bool(re.search(r"\b(meses|months?)\b", q)) and not re.search(r"\b(anos|years?)\b", q)


def to_integer(answer: str) -> str | None:
    """«2,5 años» → «3»: la experiencia se redondea hacia arriba (decisión del dueño, 2026-11-27: «siempre redondea hacia
    arriba cuando se trate de experiencia»; antes era hacia abajo)."""
    match = _NUMBER.search(answer or "")
    if not match:
        return None
    return str(math.ceil(float(match.group(0).replace(",", "."))))


_DURATION = re.compile(r"(\d+(?:[.,]\d+)?)\s*(anos?|years?|mes(?:es)?|months?)\b")


def to_period(answer: str, *, months: bool = False) -> str | None:
    """Cuánto tiempo dice la respuesta, en años (o en `months`), hacia arriba: «4 meses» es 1 año, no 4; «1 año» son 12
    meses. Sin unidad, el número tal cual (`to_integer`)."""
    match = _DURATION.search(normalize(answer or ""))
    if not match:
        return to_integer(answer)
    amount = float(match.group(1).replace(",", "."))
    in_months = match.group(2).startswith(("mes", "month"))
    if months:
        return str(math.ceil(amount if in_months else amount * 12))
    return str(math.ceil(amount / 12 if in_months else amount))


_LESS = re.compile(r"\b(menos de|menor a|less than|under)\b|^<")
_MORE = re.compile(r"\b(mas de|mayor a|more than|over)\b|\+|^>")
_OR_MORE = re.compile(r"\b(o mas|y mas|en adelante|or more|and above)\b")
_EDGE = 1e-6  # «Más de 2 años» no incluye 2; «Menos de 1 año» no incluye 1


def _span(option: str) -> tuple[float, float] | None:
    """Años que cubre una opción: «1 a 2 años» → (1, 2), «Menos de 1 año» → (0, 1), «Más de 5» → (5, ∞), «6 meses» → (0.5, 0.5)."""
    numbers = [float(n.replace(",", ".")) for n in _NUMBER.findall(option)]
    if not numbers:
        return (0.0, 0.0) if re.search(r"\b(ninguna|ninguno|sin experiencia|none|no tengo)\b", option) else None
    if re.search(r"\b(mes|meses|months?)\b", option) and not re.search(r"\b(ano|anos|years?)\b", option):
        numbers = [n / 12 for n in numbers]
    if _LESS.search(option):
        return 0.0, numbers[0] - _EDGE
    if _OR_MORE.search(option):  # «4 años o más»
        return numbers[0], math.inf
    if _MORE.search(option):
        return numbers[0] + _EDGE, math.inf
    return min(numbers), max(numbers)


def pick_years(years: float, options: list[str]) -> str | None:
    """La opción de años que contiene `years` («1 a 2 años» para 2); si ninguna, la más cercana. Si dos la contienen
    (1 año: «6-12 meses» y «1-3 años»), la mayor: la experiencia se redondea hacia arriba (decisión del dueño)."""
    spans = [(original, _span(o)) for original, o in ((x, normalize(x)) for x in options) if o]
    spans = [(original, s) for original, s in spans if s is not None]
    inside = [(low, original) for original, (low, high) in spans if low <= years <= high]
    if inside:
        return max(inside, key=lambda x: x[0])[1]
    return min(spans, key=lambda x: min(abs(years - x[1][0]), abs(years - x[1][1])))[0] if spans else None


# Niveles de idioma del marco europeo y cómo los llaman los formularios (de lo más exacto a lo más general).
_CEFR = {"a1": ("basico|basic|elemental|principiante|beginner",), "a2": ("basico|basic|elemental|principiante|beginner",),
         "b1": ("intermedio|intermediate",), "b2": ("intermedio alto|upper intermediate|intermedio avanzado", "intermedio|intermediate"),
         "c1": ("avanzado|advanced",), "c2": ("nativo|native|bilingue|bilingual|fluent", "avanzado|advanced")}


# Periodos académicos: «2026 I», «2026II», «2027-1», «Primer semestre 2027», «II-2026».
_YEAR_FIRST = re.compile(r"\b(20\d\d)\s*[-/]?\s*(ii|i|2|1)\b")
_TERM_FIRST = re.compile(r"\b(primer|segundo|ii|i|1|2)(?:er|do|o)?\s*(?:semestre|periodo|sem)?\s*(?:del?)?\s*[-/]?\s*(20\d\d)\b")
NEAREST_PERIOD = "periodo mas cercano"  # en el banco: «el periodo más cercano» elige la opción más próxima a hoy


def _period(option: str) -> tuple[int, int] | None:
    o = normalize(option)
    if match := _YEAR_FIRST.search(o):
        return int(match.group(1)), 2 if match.group(2) in ("ii", "2") else 1
    if match := _TERM_FIRST.search(o):
        return int(match.group(2)), 2 if match.group(1) in ("segundo", "ii", "2") else 1
    return None


def nearest_period(options: list[str], today: date | None = None) -> str | None:
    """Entre opciones que son periodos académicos, la del periodo actual o el siguiente más cercano (el dueño puede
    hacer prácticas desde ya, 2026-11-28: «coloca la que esté más cerca del tiempo actual»). Si todas pasaron, la
    última. None si no hay al menos dos periodos."""
    today = today or date.today()
    now = (today.year, 1 if today.month <= 6 else 2)
    periods = [(p, o) for o in options if (p := _period(o))]
    if len(periods) < 2:
        return None
    upcoming = [x for x in periods if x[0] >= now]
    return min(upcoming)[1] if upcoming else max(periods)[1]


_OTHER = re.compile(r"^(otr[oa]s?|other|ninguna de las anteriores|otr[oa] (ciudad|municipio|departamento|pais|lugar))$")


def _years_of(answer: str) -> float | None:
    """«1 año» → 1, «6 meses» → 0,5, «Más de 1 año» → un poco más de 1. None si no dice un tiempo."""
    match = _DURATION.search(answer)
    if not match:
        return None
    amount = float(match.group(1).replace(",", "."))
    years = amount / 12 if match.group(2).startswith(("mes", "month")) else amount
    return years + 0.01 if _MORE.search(answer[:match.start()]) else years


def pick_option(answer: str, options: list[str]) -> str | None:
    """La opción que corresponde a la respuesta (exacta, sí/no, rango de años o que la contiene; si no está entre las
    opciones y hay una sola «Otra», esa). None si ninguna calza."""
    a = normalize(answer)
    if not a:
        return None
    clean = [(o, normalize(o)) for o in options if normalize(o) and not normalize(o).startswith(("selecciona", "select"))]
    for original, o in clean:
        if o == a:
            return original
    if a.isdigit() and any(_NUMBER.search(o) for _, o in clean):
        return pick_years(int(a), [original for original, _ in clean])
    if NEAREST_PERIOD in a and (period := nearest_period([original for original, _ in clean])):
        return period
    ranges = [original for original, o in clean if _NUMBER.search(o) and _span(o) is not None]
    if len(ranges) >= 2 and (years := _years_of(a)) is not None:  # «1 año» con «De 1 a 3 años», «0-6 meses»…
        return pick_years(years, ranges)
    found = _pick_text(a, clean)
    if found is None and not (a in _YES or a in _NO or a.isdigit()):
        others = [original for original, o in clean if _OTHER.match(o)]
        if len(others) == 1:  # «Cartagena» con «Cali / Palmira / Jamundí / Otra»: lo cierto es «Otra»
            return others[0]
    return found


def _pick_text(a: str, clean: list[tuple[str, str]]) -> str | None:
    first = lambda s: re.split(r"[\s,.;:]+", s, maxsplit=1)[0]  # noqa: E731 — «Sí, tengo…» → «si»
    if a in _YES or a in _NO or first(a) in (_YES | _NO) - {"1", "0"}:
        wanted = _YES if (a in _YES or first(a) in _YES) else _NO
        for original, o in clean:
            if o in wanted or first(o) in wanted:
                return original
        if a in _YES or a in _NO:
            return None  # un «sí» o «no» solo no se parece a ninguna otra opción
    within = lambda x, y: re.search(rf"(?<!\w){re.escape(x)}(?!\w)", y)  # noqa: E731 — palabras enteras: «no» no está en «cercano»
    for original, o in clean:
        if within(a, o) or within(o, a):
            return original
    if level := _CEFR.get(a):  # «A2» cuando las opciones son «Básico / Intermedio / Avanzado…»
        for words in level:
            found = [original for original, o in clean if re.search(rf"\b({words})\b", o)]
            if found:
                return found[0]
    stems = lambda s: {w[:6] for w in re.findall(r"[a-z]{5,}", s)}  # noqa: E731 — «universitario» ~ «universitaria»
    scored = [(len(stems(o) & stems(a)), original) for original, o in clean]
    best = max((s for s, _ in scored), default=0)
    winners = [original for s, original in scored if s == best]
    return winners[0] if best and len(winners) == 1 else None


_NEGATIVE = {"no", "ninguno", "ninguna", "nada", "sin", "nunca", "none", "never"}
_MIDDLE = ("intermedio", "intermedia", "intermediate", "medio", "media")
_LOW = ("basico", "basica", "basic", "bajo", "baja", "poco", "poca", "principiante")


def negative(option: str) -> bool:
    words = normalize(option).split()
    return bool(words) and words[0].strip(",.;:") in _NEGATIVE


def favorable_option(options: list[str]) -> str | None:
    """En una pregunta de experiencia (decisión del dueño: «sí» cuando le favorece): la opción afirmativa; si no hay,
    un nivel intermedio; si no, la primera que no sea negativa ni de nivel bajo. None si todas son negativas."""
    clean = [o for o in options if normalize(o) and not normalize(o).startswith(("selecciona", "select"))]
    first = lambda o: normalize(o).split()[0].strip(",.;:")  # noqa: E731
    for o in clean:
        if first(o) in _YES - {"1"}:
            return o
    for o in clean:
        if first(o) in _MIDDLE:
            return o
    positive = [o for o in clean if not negative(o)]
    return next((o for o in positive if first(o) not in _LOW), positive[0] if positive else None)


_EXPERIENCE = re.compile(r"\b(experienc\w*|conocimientos?|manejas?|manejo|(has|ha|haz) (trabajado|usado|tenido)|dominas?|"
                         r"sabes|knowledge)\b")  # «experienc…» también con errores («¿haz tenido experiencien…?»)


def asks_experience(question: str) -> bool:
    """¿La pregunta es sobre experiencia o conocimiento de algo? (la que `sin_evidencia` responde sin evidencia)."""
    return bool(_EXPERIENCE.search(normalize(question)))


# --- Aspiración salarial según la vacante (decisión del dueño, 2026-11-22) ---
# «Decídela tú según la vacante y mi experiencia; si es solo para el perfil de la plataforma, 3 millones.»
SALARY_DEFAULT = 3_000_000
# Cuando un formulario exige una cifra para una práctica (AIRA de Falabella): el apoyo de sostenimiento usual, cerca de
# un salario mínimo (decisión delegada por el dueño, 2026-11-23).
INTERNSHIP_SALARY = 1_750_000
_EXPECTED = ("aspiracion salari", "expectativa salari", "pretension salari", "salario esperado", "salario deseado",  # «salaria»: errata real
             "aspiracion economica", "expectativa economica", "cuanto esperas ganar", "cuanto aspiras", "expected salary",
             "salary expectation", "desired salary", "expectativa de honorarios", "honorarios mensuales",
             "aspiracion de honorarios",  # contratos por prestación de servicios
             "pay expectation", "compensation expectation")  # Sezzle (2026-12-05): «monthly pay expectations»
_INTERNSHIP = re.compile(r"\b(practicante|practica|pasante|pasantia|aprendiz|intern|internship|trainee|estudiante en practica)\b")
# Cifras en pesos: «$2.500.000», «2500000 COP», «3 millones», «2,8 a 3,2 millones». Solo cuentan si llevan moneda o si
# van justo después de una palabra de sueldo: las ofertas hablan de «11.000.000 de transacciones» o de teléfonos.
_MONEY = re.compile(r"(?<![\d.,])(\$\s*|cop\s*)?(\d{1,3}(?:[.,]\d{3}){1,2}|\d{7,8})(?![\d.,]*\d)(\s*(?:cop|pesos))?"
                    r"|(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:(?:a|y|-|–)\s*(\d+(?:[.,]\d+)?)\s*)?millones")
_PAY = re.compile(r"(salari|sueldo|remuneraci|asignaci|compensaci|ingreso|pago mensual|salary|rango)")


# Una aspiración en otra moneda (Sezzle, 2026-12-05: «salary expectation (in US Dollars)»): la cifra en pesos no sirve.
_FOREIGN = re.compile(r"\b(usd|u\.?s\.? dollars?|dollars?|dolares|eur|euros?)\b|\bus ?\$")


def foreign_currency(question: str) -> bool:
    return bool(_FOREIGN.search(normalize(question)))


def asks_expected_salary(question: str) -> bool:
    """«¿Cuál es tu aspiración salarial?» (no el salario actual o el último)."""
    q = normalize(question)
    return any(p in q for p in _EXPECTED) and not re.search(r"\b(actual|ultimo|anterior|current|last)\b", q)


def _amounts(text: str) -> list[int]:
    t, out = normalize(text), []
    for m in _MONEY.finditer(t):
        if m.group(4):  # «N millones» o «N a M millones»
            values = [float(v.replace(",", ".")) * 1_000_000 for v in (m.group(4), m.group(5)) if v]
        else:
            if not (m.group(1) or m.group(3) or _PAY.search(t[max(0, m.start() - 60):m.start()])):
                continue
            values = [float(re.sub(r"[.,]", "", m.group(2)))]
        out.extend(int(v) for v in values if 1_000_000 <= v <= 20_000_000)  # sueldo mensual en pesos
    return out


def expected_salary(vacancy_text: str, title: str = "", *, default: int = SALARY_DEFAULT) -> int | None:
    """La aspiración para esta vacante: dentro del rango que publica (el punto medio) o su cifra; sin cifra, `default`.
    Para prácticas no se da cifra (None): el apoyo de sostenimiento lo fija la empresa."""
    amounts = _amounts(vacancy_text)
    if amounts:
        value = (min(amounts) + max(amounts)) / 2 if len(amounts) > 1 else amounts[0]
        return int(round(value / 100_000) * 100_000)
    if _INTERNSHIP.search(normalize(title)):
        return None
    return default
