\
\
\
\
\
\
\
\
\
\
\
\
\
\
\
\
\
\
\
\


import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


def _login_personal(client):
    with client.session_transaction() as sess:
        sess["user_email"] = "personal@teste.com"
        sess["user_role"] = "Personal Trainer"
        sess["user_id"] = "personal-1"
        sess["user_nome"] = "Personal Teste"
        sess["_csrf_token"] = "test-token"


ALUNO = {"id": "a1", "nome": "Ana", "email": "ana@x", "plano_id": "pl1"}


PRIMEIRA = {
    "id": "av-antiga",
    "aluno_id": "a1",
    "data": "2026-07-01",
    "peso": 70,
    "estatura": 170,
    "idade": 30,
    "sexo": "Masculino",
    "created_at": "2026-07-01T10:00:00+00:00",
}
SEGUNDA = {
    "id": "av-nova",
    "aluno_id": "a1",
    "data": "2026-08-01",
    "peso": 68,
    "estatura": 170,
    "idade": 30,
    "sexo": "Masculino",
    "created_at": "2026-08-01T10:00:00+00:00",
}


def _mock_avaliacoes(monkeypatch, linhas):

    monkeypatch.setattr(app_module, "_students", lambda: [ALUNO])
    monkeypatch.setattr(
        app_module,
        "_load_rows",
        lambda table, **kwargs: list(linhas) if table == app_module.TABLE_AVALIACOES else [],
    )


def test_ordem_nao_muda_quando_o_banco_devolve_em_outra_ordem(monkeypatch):
\
\
\
\

    with app_module.app.test_request_context("/avaliacoes"):
        _mock_avaliacoes(monkeypatch, [PRIMEIRA, SEGUNDA])
        antes = [item["id"] for item in app_module._assessments("a1")]


        _mock_avaliacoes(monkeypatch, [SEGUNDA, PRIMEIRA])
        depois = [item["id"] for item in app_module._assessments("a1")]

    assert antes == depois == ["av-nova", "av-antiga"]


def test_ordem_estavel_mesmo_com_created_at_nulo(monkeypatch):
\
\
\
\

    a = dict(PRIMEIRA, created_at=None)
    b = dict(SEGUNDA, created_at=None)
    with app_module.app.test_request_context("/avaliacoes"):
        _mock_avaliacoes(monkeypatch, [a, b])
        antes = [item["id"] for item in app_module._assessments("a1")]
        _mock_avaliacoes(monkeypatch, [b, a])
        depois = [item["id"] for item in app_module._assessments("a1")]

    assert antes == depois


def test_editar_a_data_nao_reordena(monkeypatch):

    antiga_com_data_futura = dict(PRIMEIRA, data="2026-12-31")
    with app_module.app.test_request_context("/avaliacoes"):
        _mock_avaliacoes(monkeypatch, [antiga_com_data_futura, SEGUNDA])
        ordem = [item["id"] for item in app_module._assessments("a1")]

    assert ordem == ["av-nova", "av-antiga"]


def test_avaliacao_mais_antiga_e_a_numero_1(monkeypatch):
\
\
\
\

    with app_module.app.test_request_context("/avaliacoes"):
        _mock_avaliacoes(monkeypatch, [PRIMEIRA, SEGUNDA])
        itens = app_module._assessments("a1")

    numeros = {item["id"]: item["numero"] for item in itens}
    assert numeros == {"av-antiga": 1, "av-nova": 2}
    assert itens[0]["historico_label"] == "Avaliacao 2"


def test_numeracao_e_contada_por_aluno(monkeypatch):

    outro = {"id": "a2", "nome": "Bruno", "email": "b@x", "plano_id": "pl1"}
    b1 = dict(PRIMEIRA, id="b-1", aluno_id="a2", created_at="2026-07-15T10:00:00+00:00")
    with app_module.app.test_request_context("/avaliacoes"):
        monkeypatch.setattr(app_module, "_students", lambda: [ALUNO, outro])
        monkeypatch.setattr(
            app_module,
            "_load_rows",
            lambda table, **kw: [PRIMEIRA, SEGUNDA, b1] if table == app_module.TABLE_AVALIACOES else [],
        )
        itens = app_module._assessments()

    numeros = {item["id"]: item["numero"] for item in itens}
    assert numeros == {"av-antiga": 1, "av-nova": 2, "b-1": 1}


def _sem_supabase(monkeypatch, gravacoes):
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: ALUNO if i == "a1" else None)
    monkeypatch.setattr(app_module, "_owned_assessment_or_none", lambda i: dict(SEGUNDA, id=i))
    monkeypatch.setattr(
        app_module, "_insert",
        lambda table, payload: gravacoes.append(("insert", table, payload)) or {"ok": True, "data": [], "error": None},
    )
    monkeypatch.setattr(
        app_module, "_update",
        lambda table, row_id, payload: gravacoes.append(("update", table, row_id)) or {"ok": True, "data": [], "error": None},
    )


def test_post_de_edicao_atualiza_e_nao_cria(monkeypatch, client):
    _login_personal(client)
    gravacoes = []
    _sem_supabase(monkeypatch, gravacoes)

    client.post(
        "/avaliacoes/editar",
        data={"csrf_token": "test-token", "avaliacao_id": "av-nova", "aluno_id": "a1", "peso": "67"},
    )

    assert gravacoes == [("update", app_module.TABLE_AVALIACOES, "av-nova")]


def test_edicao_sem_id_nao_cria_avaliacao(monkeypatch, client):

    _login_personal(client)
    gravacoes = []
    _sem_supabase(monkeypatch, gravacoes)

    resposta = client.post(
        "/avaliacoes/editar",
        data={"csrf_token": "test-token", "avaliacao_id": "", "aluno_id": "a1", "peso": "67"},
    )

    assert resposta.status_code == 302
    assert gravacoes == []


def test_post_com_avaliacao_id_na_rota_de_criacao_vira_edicao(monkeypatch, client):
\
\
\
\

    _login_personal(client)
    gravacoes = []
    _sem_supabase(monkeypatch, gravacoes)

    client.post(
        "/avaliacoes",
        data={"csrf_token": "test-token", "avaliacao_id": "av-nova", "aluno_id": "a1", "peso": "67"},
    )

    assert gravacoes == [("update", app_module.TABLE_AVALIACOES, "av-nova")]


def test_criacao_normal_continua_inserindo(monkeypatch, client):

    _login_personal(client)
    gravacoes = []
    _sem_supabase(monkeypatch, gravacoes)

    client.post(
        "/avaliacoes",
        data={"csrf_token": "test-token", "aluno_id": "a1", "peso": "70", "data": "2026-08-17"},
    )

    assert [g[0] for g in gravacoes] == ["insert"]
