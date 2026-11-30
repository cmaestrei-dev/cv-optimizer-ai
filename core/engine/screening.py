"""Respuestas a las preguntas de filtro de los portales ("¿cuántos años de experiencia tienes en…?").

La IA responde SOLO con datos del perfil; lo que depende de la persona (aspiración salarial,
disponibilidad, documentos) se marca para que lo complete ella. Cada respuesta se verifica.
"""

import math
import re

from pydantic import BaseModel, Field

from core.engine.matching import profile_catalog
from core.engine.verification import unsupported
from core.engine.writing import style_problems, tidy
from core.llm.client import LLMClient
from core.llm.structured import generate_structured
from core.profile.snapshot import ProfileSnapshot
from core.vacancy import VacancyAnalysis

MAX_QUESTIONS = 15


class ScreeningAnswer(BaseModel):
    question: str
    answer: str = Field(default="", description="Respuesta lista para pegar; vacía si depende de la persona")
    needs_you: bool = Field(
        default=False,
        description="true si la respuesta depende de algo que NO está en el perfil "
        "(salario, disponibilidad, licencia, documentos, preferencias)",
    )
    note: str = Field(default="", description="Para la persona: qué falta o en qué se basa la respuesta (máx. 20 palabras)")


class ScreeningAnswers(BaseModel):
    answers: list[ScreeningAnswer] = Field(default_factory=list)


_PROMPT = """Ayuda a esta persona a responder las preguntas del formulario de postulación de un portal \
de empleo, usando SOLO los datos de su perfil.

{vacancy}PERFIL (L# logro, H# habilidad, E# educación):
{catalog}

DURACIÓN DE CADA EMPLEO (calculada con sus fechas):
{durations}
Experiencia total: {total_years} años.

PREGUNTAS:
{questions}

Reglas:
1. Responde en el idioma de cada pregunta (si está en inglés, en inglés), en primera persona, breve y lista para \
pegar en el formulario.
2. Para "¿cuántos años/meses de experiencia en X?": suma solo los empleos donde el perfil muestra X, \
usando las duraciones dadas. Si no hay evidencia de X, needs_you=true.
3. Si la pregunta depende de algo que no está en el perfil (aspiración salarial, disponibilidad, \
licencia, vehículo, documentos, preferencias), deja answer vacío, needs_you=true y explica en note qué responder.
4. PROHIBIDO inventar datos. Nunca afirmes una habilidad o experiencia que el perfil no muestre.
5. Una respuesta por pregunta, en el mismo orden.
6. Preguntas abiertas de motivación o para contar algo («¿Por qué quieres trabajar aquí?», «What excites you…», \
«Tell us about…»): 2 a 4 oraciones naturales, como las contaría la persona: un hecho concreto del perfil (con su \
cifra si la tiene) conectado con lo que pide la vacante. De la empresa, solo lo que dice la VACANTE.
7. Que no suene a IA: nada de «apasionado», «me apasiona», «de alta calidad», «con éxito», «robusto», «sinergia», \
«impulsar», «aportar valor», «de manera eficiente», ni rayas largas (—), ni frases que cierran con un gerundio."""

_STYLE_REPAIR = """Reescribe estas respuestas de un formulario de postulación para que suenen escritas por la persona, \
con los MISMOS hechos (nada nuevo) y COMPLETAS en el idioma de su pregunta (si la pregunta está en inglés, todo en inglés). Sin muletillas de IA, sin rayas largas y sin \
cerrar frases con un gerundio. Devuelve una respuesta por pregunta, en el mismo orden.

{items}"""

_ACRONYMS = {"IA": "AI", "TI": "IT", "BD": "DB", "RRHH": "HR", "PLN": "NLP", "AA": "ML"}
_ENGLISH = re.compile(r"\b(you|your|what|why|how|tell|describe|are|have|the|and)\b", re.I)


def _language(question: str) -> str:
    """«en» si la pregunta está en inglés (sin tildes ni «¿» y con palabras comunes del inglés); si no, «es»."""
    return "en" if _ENGLISH.search(question) and not re.search(r"[áéíóúñ¿¡]", question.lower()) else "es"


_ES_WORDS = {"de", "la", "que", "el", "en", "y", "con", "los", "las", "para", "por", "mi", "una", "del", "como", "es"}
_EN_WORDS = {"the", "and", "to", "of", "in", "with", "my", "for", "a", "an", "i", "is", "that", "on", "at"}


def _answer_problems(question: str, answer: str) -> list[str]:
    """Lo que hace sonar a IA una respuesta (las reglas de las viñetas del CV) y responder en otro idioma que la
    pregunta (pasó en producción el 2026-11-28: «Me entusiasma… Addi, Colombia's fastest-growing marketplace»)."""
    language = _language(question)
    problems = style_problems(answer, "", language)
    words = re.findall(r"[a-záéíóúñü]+", answer.lower())
    spanish, english = sum(w in _ES_WORDS for w in words), sum(w in _EN_WORDS for w in words)
    if language == "en" and spanish > english:
        problems.append("está en español: la pregunta está en inglés, respóndela en inglés")
    return problems


_AFFIRMATIVE = re.compile(r"^\W*(s[ií]|yes|claro|correcto)\b", re.I)
_RELATION = re.compile(r"trabaj|proyecto|client|vincul|usad|utiliz|manej|conoc|experiencia|integr|"
                       r"\b(work(ed|ing)?|used?|experience|familiar|knowledge|contract)", re.I)
_NAME = re.compile(r"\b[A-ZÁÉÍÓÚÑ][\w&+.#-]*[\w+#]")
_STARTS = re.compile(r"(?:^|[.?!¿¡:;]\s*)([A-ZÁÉÍÓÚÑ]\w*)")


def _plain(text: str) -> str:
    return text.lower().translate(str.maketrans("áéíóúü", "aeiouu"))


def _yes_without_evidence(question: str, answer: str, profile_text: str) -> list[str]:
    """Un «sí» a «¿has trabajado/usado X?» cuando X no está en el perfil. La verificación de cifras y habilidades no
    tiene nada que mirar en un «sí» suelto: la IA respondió «Sí» a «¿has trabajado en algún proyecto con Accenture?»
    sin que Accenture estuviera en el perfil (2026-11-30)."""
    if not _AFFIRMATIVE.search(answer) or not _RELATION.search(question):
        return []
    starts = set(_STARTS.findall(question)) | {"I"}
    names = [n for n in dict.fromkeys(_NAME.findall(question)) if n not in starts]
    profile = _plain(profile_text)
    return [f"«{n}» no está en el perfil: un «sí» sin respaldo" for n in names if _plain(n) not in profile]


def _vacancy_text(vacancy: VacancyAnalysis | None) -> str:
    if not vacancy:
        return ""
    lines = [f"VACANTE: {vacancy.role} — {vacancy.company}"]
    if vacancy.summary:
        lines.append(f"Propósito: {vacancy.summary}")
    if vacancy.responsibilities:
        lines.append("Funciones: " + "; ".join(vacancy.responsibilities[:6]))
    if vacancy.requirements:
        lines.append("Pide: " + "; ".join(r.text for r in vacancy.requirements[:8]))
    return "\n".join(lines) + "\n\n"


def _durations(profile: ProfileSnapshot) -> tuple[str, set[str]]:
    lines, numbers = [], set()
    for exp in profile.experiences:
        months = exp.period.months()
        if months is None:
            lines.append(f"- {exp.role} @ {exp.company}: sin fechas")
            continue
        years = round(months / 12, 1)
        numbers.update({str(months), f"{years:g}".replace(".", ""), str(int(years))})
        lines.append(f"- {exp.role} @ {exp.company} ({exp.period_text}): {months} meses ≈ {years:g} años")
    return "\n".join(lines) or "(sin empleos)", numbers


def answer_screening(
    llm: LLMClient, questions: list[str], profile: ProfileSnapshot, vacancy: VacancyAnalysis | None = None
) -> list[ScreeningAnswer]:
    questions = [q.strip() for q in questions if q.strip()][:MAX_QUESTIONS]
    if not questions:
        return []
    catalog, _ = profile_catalog(profile)
    durations, duration_numbers = _durations(profile)
    total_years = round(profile.total_experience_months() / 12, 1)
    prompt = _PROMPT.format(
        vacancy=_vacancy_text(vacancy),
        catalog=catalog or "(vacío)", durations=durations, total_years=f"{total_years:g}",
        questions="\n".join(f"{i}. {q}" for i, q in enumerate(questions, start=1)),
    )
    answers = generate_structured(llm, prompt, ScreeningAnswers, cache=False).answers
    # Sumas de duraciones: se acepta cualquier cantidad de años/meses que no supere la experiencia total.
    max_years = math.ceil(total_years)
    allowed = duration_numbers | {str(n) for n in range(0, max(max_years, 0) + 1)}
    allowed |= {str(n) for n in range(0, profile.total_experience_months() + 1)}
    source = f"{catalog} {durations} {_vacancy_text(vacancy)}"
    profile_text = f"{catalog} {durations}"  # sin la vacante: que la vacante nombre a la empresa no respalda un «sí»

    def check(question: str, answer: str) -> list[str]:
        # En inglés solo se comprueban cifras y siglas (como al traducir un CV): las mayúsculas no dicen nada. Una sigla
        # española respalda su traducción («IA» del perfil → «AI»).
        if _language(question) == "es":
            return unsupported(answer, source, extra_numbers=allowed)
        english = source + " " + " ".join(en for es, en in _ACRONYMS.items() if re.search(rf"\b{es}\b", source))
        return unsupported(answer, english, extra_numbers=allowed, strict=False)

    items = [(answers[i] if i < len(answers) else ScreeningAnswer(question=q, needs_you=True, note="Sin respuesta; complétala tú"))
             .model_copy(update={"question": q}) for i, q in enumerate(questions)]
    # Lo que suena a IA (las mismas reglas que las viñetas del CV) se reescribe una vez; lo que queda se limpia sin IA.
    styled = {i: _answer_problems(it.question, it.answer) for i, it in enumerate(items) if it.answer.strip()}
    styled = {i: p for i, p in styled.items() if p}
    if styled:
        listing = "\n".join(f"{n}. Pregunta: {items[i].question} | Respuesta: {items[i].answer} | Problemas: {'; '.join(p)}"
                            for n, (i, p) in enumerate(styled.items(), start=1))
        try:
            fixed = generate_structured(llm, _STYLE_REPAIR.format(items=listing), ScreeningAnswers, cache=False).answers
        except Exception:  # noqa: BLE001 — sin la reescritura se sigue con la limpieza sin IA
            fixed = []
        for (i, _), new in zip(styled.items(), fixed, strict=False):
            text = new.answer.strip()
            if text and not check(items[i].question, text) and not _answer_problems(items[i].question, text):
                items[i] = items[i].model_copy(update={"answer": text})
    results = []
    for item in items:
        if item.answer.strip():
            item = item.model_copy(update={"answer": tidy(item.answer, "", _language(item.question))})
            if problems := check(item.question, item.answer) or _yes_without_evidence(item.question, item.answer, profile_text):
                item = item.model_copy(update={
                    "needs_you": True,
                    "note": f"Revísala: incluye datos que no están en tu perfil ({'; '.join(problems)})",
                })
        results.append(item)
    return results
