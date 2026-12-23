"""Puntería (decisión del dueño, 2026-12-23): nivel, años, obligatorios que no se cumplen, presencial fuera de los lugares
elegidos, vacantes viejas y demasiadas postulaciones a una misma empresa se descartan antes del CV."""

import dataclasses
from datetime import date
from types import SimpleNamespace

import pytest

from runner import __main__ as cli
from runner import config as cfg

TODAY = date(2026, 12, 23)
CONF = cfg.Config(api="http://127.0.0.1:9", token="t", exclude_levels=["semi-senior", "senior", "lider"], max_years=2,
                  hard_requirements=["titulo profesional", "tarjeta profesional", "posgrado", "copnia"],
                  onsite_places=["medellin", "antioquia", "cartagena"], max_age_days=3, per_company=3)


def detail(**vacancy):
    extra = {k: vacancy.pop(k) for k in ("missing_musts", "posted_on", "vacancy_text") if k in vacancy}
    return {"vacancy": {"location": "Medellín, Antioquia", "modality": "Presencial", "seniority": "junior",
                        "min_years_experience": 1.0, **vacancy}, **extra}


def test_a_good_match_passes():
    assert cli.targeting_reason(detail(posted_on="2026-12-22"), CONF, TODAY) == ""


@pytest.mark.parametrize("vacancy, reason", [
    ({"seniority": "Semi-Senior"}, "es de nivel Semi-Senior"),
    ({"seniority": "Líder"}, "es de nivel Líder"),
    ({"min_years_experience": 3.0}, "pide 3 años de experiencia (máximo 2)"),
    ({"missing_musts": ["Título profesional en Ingeniería de Sistemas"]},
     "pide «Título profesional en Ingeniería de Sistemas» y no lo cumples"),
    ({"missing_musts": ["Debe estar registrado en el COPNIA"]}, "pide «Debe estar registrado en el COPNIA» y no lo cumples"),
    ({"location": "Bogotá, D.C.", "modality": "Híbrido"}, "es híbrido en Bogotá, D.C."),
    ({"location": "Bogotá", "modality": ""}, "es presencial en Bogotá"),
    ({"posted_on": "2026-12-18"}, "se publicó hace 5 días (máximo 3)"),
])
def test_reasons(vacancy, reason):
    assert cli.targeting_reason(detail(**vacancy), CONF, TODAY) == reason


@pytest.mark.parametrize("vacancy", [
    {"min_years_experience": 2.0},                                     # justo en el límite
    {"min_years_experience": None},                                    # la app no lo supo
    {"seniority": ""},
    {"missing_musts": ["Trabajo en equipo", "Edad: entre 18 y 60 años"]},  # obligatorios que no son de los duros
    {"location": "Bogotá, D.C.", "modality": "Remoto"},
    {"location": "Bogotá", "modality": "Híbrido / Remoto"},
    {"location": "Bogotá", "modality": "", "vacancy_text": "Analista de datos\nModalidad: 100% remoto desde Colombia"},
    {"location": "Colombia", "modality": "Presencial"},                   # nacional: no dice ciudad
    {"location": "", "modality": ""},
    {"location": "Itagüí, Antioquia"},
    {"location": "Cartagena de Indias, Bolívar", "modality": "Híbrido"},
    {"posted_on": ""},
    {"posted_on": "no es fecha"},
])
def test_passes(vacancy):
    assert cli.targeting_reason(detail(**vacancy), CONF, TODAY) == ""


def test_text_says_remote_only_when_the_app_left_the_modality_empty():
    text = "Trabajo remoto no disponible"
    assert cli.targeting_reason(detail(location="Bogotá", modality="Presencial", vacancy_text=text), CONF, TODAY) != ""


def test_without_the_rules_nothing_is_filtered():
    plain = cfg.Config(api="http://127.0.0.1:9", token="t")
    tough = detail(seniority="senior", min_years_experience=8.0, location="Bogotá", posted_on="2026-11-01",
                   missing_musts=["Posgrado en seguridad"])
    assert cli.targeting_reason(tough, plain, TODAY) == ""


def test_hard_requirements_look_only_at_what_you_lack():
    partial = {"vacancy": detail()["vacancy"], "partial_musts": ["Título profesional"], "missing_musts": []}
    assert cli.targeting_reason(partial, CONF, TODAY) == ""


def test_crowded_company():
    taken = [("stefanini", "help desk analyst n1", 1, "2026-12-20"), ("stefanini", "devops engineer aws", 2, "2026-12-21"),
             ("stefanini latam", "qa", 3, "2026-12-01"), ("periferia it", "java", 4, "2026-12-22")]
    assert cli._crowded(taken, "Stefanini", CONF, today=TODAY) == "ya van 3 postulaciones a Stefanini en 30 días (máximo 3)"
    assert cli._crowded(taken, "Stefanini S.A.S.", CONF, app_id=3, today=TODAY) == ""   # sin contar la misma
    assert cli._crowded(taken, "Periferia IT", CONF, today=TODAY) == ""
    assert cli._crowded(taken, "Confidencial", CONF, today=TODAY) == ""                 # genérica: pueden ser varias
    assert cli._crowded(taken, "Stefanini", CONF, today=date(2027, 1, 25)) == ""          # pasaron los 30 días
    assert cli._crowded(taken, "Stefanini", dataclasses.replace(CONF, per_company=0), today=TODAY) == ""


def test_crowded_counts_what_this_round_just_prepared():
    taken = [("bluetab", "frontend", 1, "2026-12-23"), ("bluetab", "fullstack", 2, "2026-12-23")]
    taken.append(("bluetab", "data", 3))  # lo que la vuelta agrega mientras prepara: sin día, cuenta como de hoy
    assert cli._crowded(taken, "Bluetab, an IBM Company", CONF, today=TODAY).startswith("ya van 3")


def test_repeated_still_reads_dated_entries():
    taken = [("stefanini", "help desk analyst n1", 1, "2026-12-20")]
    assert cli._repeated(taken, "Stefanini", "Help Desk Analyst N1") != ""


def test_prepare_discards_before_the_cv(tmp_path):
    from runner.state import State

    calls = []

    class Api:
        def get(self, path):
            return detail(location="Bogotá", modality="Presencial", posted_on=date.today().isoformat())

        def post(self, path, body):
            calls.append((path, body))
            return {}

        def make_cv(self, app_id):
            pytest.fail("no debía hacer el CV")

    state = State(tmp_path / "estado.json")
    assert cli._prepare(Api(), CONF, state, SimpleNamespace(sin_cv=False), portal="magneto", job_id="mg:1", app_id=9,
                        score=90, url="u") is False
    assert calls == [("/applications/9/status", {"status": "descartada",
                                                 "note": "El bot la omitió: es presencial en Bogotá."})]
    assert state.data["vistas"]["mg:1"]["estado"] == "excluida"


def test_config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    monkeypatch.setattr(cfg, "_token", lambda: "t")
    base = 'api = "https://x.run.app/api"\n[[busqueda]]\npalabras = "qa"\n'
    path.write_text(base + '[excluir]\nniveles = ["Senior", " "]\nanios_maximos = 2\nrequisitos = ["Posgrado"]\n'
                           'presencial_solo_en = ["Medellín"]\ndias_publicada = 3\npor_empresa = 3\n')
    conf = cfg.load(path)
    assert (conf.exclude_levels, conf.max_years, conf.hard_requirements) == (["senior"], 2, ["posgrado"])
    assert (conf.onsite_places, conf.max_age_days, conf.per_company) == (["medellín"], 3, 3)
    path.write_text(base)
    conf = cfg.load(path)
    assert (conf.exclude_levels, conf.max_years, conf.onsite_places, conf.max_age_days, conf.per_company) == ([], 0, [], 0, 0)
    path.write_text(base + "[excluir]\npor_empresa = -1\n")
    with pytest.raises(cfg.ConfigError):
        cfg.load(path)
