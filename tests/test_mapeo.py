from core.models import EquipoLaLiga
from core.sources.mapeo import (
    cargar_mapeo_manual,
    emparejar_equipos,
    emparejar_jugadores,
    nombre_de_slug,
    normalizar,
)

UMBRAL = 0.85

EQUIPOS = [
    EquipoLaLiga(1, "Athletic Club", True),
    EquipoLaLiga(2, "Atlético de Madrid", True),
    EquipoLaLiga(3, "Barcelona", True),
    EquipoLaLiga(4, "Real Sociedad", True),
    EquipoLaLiga(5, "Rayo Vallecano", True),
    EquipoLaLiga(6, "Descendido", False),
]


def test_normalizar_quita_acentos_puntuacion_y_sufijos():
    assert normalizar("Muñoz") == normalizar("Munoz") == "munoz"
    assert normalizar("  Vinícius  Júnior ") == "vinicius"
    assert normalizar("Vini Jr.") == "vini"
    assert normalizar("Sergi-Roberto, D'Alba") == "sergi roberto d alba"
    assert nombre_de_slug("roberto-fernandez-1") == "roberto fernandez"


# --- Equipos ------------------------------------------------------------------


def test_equipos_exacto_aproximado_y_manual():
    externos = ["barcelona", "real-sociedad", "rayo-vallecano", "atletico", "mallorca"]
    resultado = emparejar_equipos(externos, EQUIPOS, {"atletico": 2}, UMBRAL)
    assert resultado == {
        "barcelona": 3,
        "real-sociedad": 4,
        "rayo-vallecano": 5,
        "atletico": 2,  # solo por el manual
    }  # "mallorca" no existe: sin emparejar


def test_equipos_el_manual_manda_sobre_lo_automatico():
    assert emparejar_equipos(["barcelona"], EQUIPOS, {"barcelona": 1}, UMBRAL) == {
        "barcelona": 1
    }


def test_equipos_ignora_los_inactivos_y_los_ambiguos():
    assert emparejar_equipos(["descendido"], EQUIPOS, {}, UMBRAL) == {}
    parecidos = [
        EquipoLaLiga(1, "Real Union", True),
        EquipoLaLiga(2, "Real Unio", True),
    ]
    assert emparejar_equipos(["real-union-b"], parecidos, {}, 0.8) == {}


def test_equipos_aproximado_con_un_unico_candidato():
    equipos = [EquipoLaLiga(1, "Athletic Club", True), EquipoLaLiga(2, "Betis", True)]
    assert emparejar_equipos(["athletic-clu"], equipos, {}, UMBRAL) == {
        "athletic-clu": 1
    }


# --- Jugadores ----------------------------------------------------------------

POR_EQUIPO = {
    1: [(10, "Iñaki Williams"), (11, "Nico Williams"), (12, "Álex Berenguer")],
    2: [(20, "Nico Williams"), (21, "Antonio Muñoz"), (22, "Vinícius Júnior")],
    3: [(30, "Pedri"), (31, "Jules Koundé")],
}


def test_jugadores_acentos_exacto():
    externos = [("antonio-munoz", "Antonio Munoz", 2)]
    assert emparejar_jugadores(externos, POR_EQUIPO, {}, UMBRAL) == {
        "antonio-munoz": (21, "exacto", 1.0)
    }


def test_jugadores_sufijos_jr_y_junior_se_igualan():
    externos = [("vinicius-jr", "Vinicius Jr.", 2)]
    assert emparejar_jugadores(externos, POR_EQUIPO, {}, UMBRAL) == {
        "vinicius-jr": (22, "exacto", 1.0)
    }


def test_jugadores_apodo_solo_con_el_manual():
    externos = [("vini", "Vini", 2)]
    assert emparejar_jugadores(externos, POR_EQUIPO, {}, UMBRAL) == {}
    resultado = emparejar_jugadores(externos, POR_EQUIPO, {"vini": 22}, UMBRAL)
    assert resultado == {"vini": (22, "manual", 1.0)}


def test_jugadores_apellidos_repetidos_en_el_mismo_equipo():
    externos = [
        ("nico-williams", "Nico Williams", 1),
        ("inaki-williams", "Iñaki Williams", 1),
        ("williams", "Williams", 1),  # ambiguo: no se empareja
    ]
    resultado = emparejar_jugadores(externos, POR_EQUIPO, {}, UMBRAL)
    assert resultado == {
        "nico-williams": (11, "exacto", 1.0),
        "inaki-williams": (10, "exacto", 1.0),
    }


def test_jugadores_mismo_nombre_en_equipos_distintos():
    externos = [("nico-williams", "Nico Williams", 2)]
    assert emparejar_jugadores(externos, POR_EQUIPO, {}, UMBRAL) == {
        "nico-williams": (20, "exacto", 1.0)
    }


def test_jugador_que_no_esta_en_mister_o_sin_equipo_queda_sin_emparejar():
    externos = [
        ("fichaje-nuevo", "Fichaje Nuevo", 1),
        ("pedri", "Pedri", None),  # equipo sin emparejar
        ("jules-kounde", "Jules Koundé", 1),  # está en otro equipo de Mister
    ]
    assert emparejar_jugadores(externos, POR_EQUIPO, {}, UMBRAL) == {}


def test_jugadores_aproximado_con_un_unico_candidato():
    externos = [("alex-berenger", "Alex Berenger", 1)]
    resultado = emparejar_jugadores(externos, POR_EQUIPO, {}, UMBRAL)
    assert resultado["alex-berenger"][:2] == (12, "aproximado")
    assert UMBRAL <= resultado["alex-berenger"][2] < 1


def test_jugadores_aproximado_con_dos_candidatos_no_empareja():
    por_equipo = {1: [(1, "Pablo Garcia"), (2, "Pablo Garcia B")]}
    externos = [("pablo-garcia-a", "Pablo Garcia A", 1)]
    assert emparejar_jugadores(externos, por_equipo, {}, 0.8) == {}


def test_jugadores_el_manual_manda_aunque_el_automatico_acierte():
    externos = [("pedri", "Pedri", 3)]
    assert emparejar_jugadores(externos, POR_EQUIPO, {"pedri": 31}, UMBRAL) == {
        "pedri": (31, "manual", 1.0)
    }


def test_jugadores_dos_externos_al_mismo_jugador_gana_el_exacto():
    externos = [
        ("alex-berenguer", "Alex Berenguer", 1),  # exacto
        ("alex-berenger", "Alex Berenger", 1),  # aproximado al mismo
    ]
    resultado = emparejar_jugadores(externos, POR_EQUIPO, {}, UMBRAL)
    assert resultado == {"alex-berenguer": (12, "exacto", 1.0)}


def test_jugadores_dos_aproximados_al_mismo_jugador_no_se_emparejan():
    externos = [
        ("alex-berenger", "Alex Berenger", 1),
        ("alex-berenguerr", "Alex Berenguerr", 1),
    ]
    assert emparejar_jugadores(externos, POR_EQUIPO, {}, UMBRAL) == {}


# --- Mapeo manual -------------------------------------------------------------


def test_mapeo_manual_sin_archivo_es_vacio(tmp_path):
    assert cargar_mapeo_manual(tmp_path / "no_existe.yaml") == {
        "equipos": {},
        "jugadores": {},
    }


def test_mapeo_manual_se_lee_en_utf8(tmp_path):
    ruta = tmp_path / "mapeo.yaml"
    ruta.write_text(
        "equipos:\n  futbolfantasy:\n    atletico: 2\n"
        "jugadores:\n  futbolfantasy:\n    vini-jr: 12345  # Vinícius\n",
        encoding="utf-8",
    )
    assert cargar_mapeo_manual(ruta) == {
        "equipos": {"futbolfantasy": {"atletico": 2}},
        "jugadores": {"futbolfantasy": {"vini-jr": 12345}},
    }


def test_la_plantilla_del_mapeo_manual_es_yaml_valido():
    from core.paths import RAIZ

    plantilla = cargar_mapeo_manual(RAIZ / "config" / "mapeo_manual.example.yaml")
    assert plantilla == {
        "equipos": {"futbolfantasy": None},
        "jugadores": {"futbolfantasy": None},
    }


def test_equipos_reales_de_mister_con_los_slugs_de_futbolfantasy():
    # Caso real: "athletic" acababa en "Atlético" porque se le parece más que
    # "Athletic Club", y "atletico" también; dos externos en el mismo equipo.
    nombres = [
        "Alavés", "Athletic Club", "Atlético", "Barcelona", "Betis", "Celta",
        "Deportivo da Coruña", "Elche", "Espanyol", "Getafe", "Levante", "Málaga",
        "Osasuna", "Racing de Santander", "Rayo Vallecano", "Real Madrid",
        "Real Sociedad", "Sevilla", "Valencia", "Villarreal",
    ]  # fmt: skip
    equipos = [EquipoLaLiga(i, n, True) for i, n in enumerate(nombres, start=1)]
    slugs = [
        "alaves", "athletic", "atletico", "barcelona", "betis", "celta", "deportivo",
        "elche", "espanyol", "getafe", "levante", "malaga", "osasuna", "racing",
        "rayo-vallecano", "real-madrid", "real-sociedad", "sevilla", "valencia",
        "villarreal",
    ]  # fmt: skip
    resultado = emparejar_equipos(slugs, equipos, {}, UMBRAL)
    assert resultado == {s: i for i, s in enumerate(slugs, start=1)}


def test_dos_externos_que_se_disputan_un_equipo_no_se_asignan():
    equipos = [EquipoLaLiga(1, "Real Madrid", True), EquipoLaLiga(2, "Getafe", True)]
    assert emparejar_equipos(["real", "madrid"], equipos, {}, UMBRAL) == {}


def test_jugadores_nombre_completo_frente_a_apodo():
    plantilla = {
        3: [(1, "Pedri"), (2, "Gavi"), (3, "Lamine Yamal")],
        9: [(4, "Ramón Terrats"), (5, "Kang-In Lee")],
    }
    externos = [
        ("pedri-gonzalez", "Pedri González", 3),
        ("pablo-gavi", "Pablo Gavi", 3),
        ("terrats", "Terrats", 9),
        ("lee-kang-in", "Lee Kang-in", 9),
    ]
    resultado = emparejar_jugadores(externos, plantilla, {}, UMBRAL)
    assert {k: v[:2] for k, v in resultado.items()} == {
        "pedri-gonzalez": (1, "contenido"),
        "pablo-gavi": (2, "contenido"),
        "terrats": (4, "contenido"),
        "lee-kang-in": (5, "contenido"),
    }


def test_jugadores_apellido_compartido_por_contencion_no_se_empareja():
    plantilla = {1: [(1, "Iñaki Williams"), (2, "Nico Williams")]}
    assert (
        emparejar_jugadores([("williams", "Williams", 1)], plantilla, {}, UMBRAL) == {}
    )
