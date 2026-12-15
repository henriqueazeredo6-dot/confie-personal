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


demo_ID = "11111111-1111-4111-8111-111111111111"
OUTRO_ID = "22222222-2222-4222-8222-222222222222"

AGACHAMENTO_DO_demo = {"id": "ex-1", "nome": "Agachamento", "criado_por": demo_ID}
EXERCICIO_LEGADO = {"id": "ex-2", "nome": "Supino", "criado_por": None}


def _login(client, *, user_id, email, role="Personal Trainer"):
    with client.session_transaction() as sess:
        sess["user_email"] = email
        sess["user_role"] = role
        sess["user_id"] = user_id
        sess["user_nome"] = "Personal"
        sess["_csrf_token"] = "test-token"


@pytest.fixture(autouse=True)
def _sem_dono_da_plataforma(monkeypatch):

    monkeypatch.setattr(app_module, "PLATFORM_OWNER_EMAILS", set())
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_IDS", set())
    monkeypatch.setattr(app_module, "DEV_BYPASS_AUTH", False)


def _capturar_delete(monkeypatch):
    apagados = []
    monkeypatch.setattr(
        app_module, "_delete",
        lambda t, i: apagados.append((t, i)) or {"ok": True, "data": [], "error": None},
    )
    return apagados


def _biblioteca(monkeypatch, exercicio):
    monkeypatch.setattr(
        app_module, "_select_one",
        lambda t, i: {"ok": True, "data": exercicio if i == exercicio["id"] else None, "error": None},
    )


def test_personal_nao_apaga_exercicio_de_outro(client, monkeypatch):

    _login(client, user_id=OUTRO_ID, email="outro@example.org")
    _biblioteca(monkeypatch, AGACHAMENTO_DO_demo)
    apagados = _capturar_delete(monkeypatch)

    client.post("/exercicios/excluir/ex-1", data={"csrf_token": "test-token"})

    assert apagados == []


def test_criador_apaga_o_proprio_exercicio(client, monkeypatch):
    _login(client, user_id=demo_ID, email="demo@example.org")
    _biblioteca(monkeypatch, AGACHAMENTO_DO_demo)
    apagados = _capturar_delete(monkeypatch)

    client.post("/exercicios/excluir/ex-1", data={"csrf_token": "test-token"})

    assert apagados == [(app_module.TABLE_EXERCICIOS, "ex-1")]


def test_exercicio_legado_sem_criador_nao_e_apagado_por_personal(client, monkeypatch):

    _login(client, user_id=OUTRO_ID, email="outro@example.org")
    _biblioteca(monkeypatch, EXERCICIO_LEGADO)
    apagados = _capturar_delete(monkeypatch)

    client.post("/exercicios/excluir/ex-2", data={"csrf_token": "test-token"})

    assert apagados == []


def test_dono_da_plataforma_apaga_qualquer_exercicio(client, monkeypatch):
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_EMAILS", {"dono@example.org"})
    _login(client, user_id=OUTRO_ID, email="dono@example.org")
    _biblioteca(monkeypatch, AGACHAMENTO_DO_demo)
    apagados = _capturar_delete(monkeypatch)

    client.post("/exercicios/excluir/ex-1", data={"csrf_token": "test-token"})

    assert apagados == [(app_module.TABLE_EXERCICIOS, "ex-1")]


def test_exercicio_inexistente_nao_chega_no_delete(client, monkeypatch):
    _login(client, user_id=demo_ID, email="demo@example.org")
    monkeypatch.setattr(app_module, "_select_one", lambda t, i: {"ok": True, "data": None, "error": None})
    apagados = _capturar_delete(monkeypatch)

    client.post("/exercicios/excluir/ex-999", data={"csrf_token": "test-token"})

    assert apagados == []


def test_exercicio_novo_nasce_com_o_criador(client, monkeypatch):
    _login(client, user_id=demo_ID, email="demo@example.org")
    monkeypatch.setattr(app_module, "_get_or_create_muscle_group_id", lambda nome: "grupo-1")
    inseridos = []
    monkeypatch.setattr(
        app_module, "_insert",
        lambda t, p: inseridos.append((t, p)) or {"ok": True, "data": [p], "error": None},
    )

    client.post("/exercicios/salvar", data={"csrf_token": "test-token", "nome": "Remada"})

    assert inseridos and inseridos[0][1]["criado_por"] == demo_ID


def test_editar_nao_reescreve_o_criador(client, monkeypatch):

    _login(client, user_id=OUTRO_ID, email="outro@example.org")
    monkeypatch.setattr(app_module, "_get_or_create_muscle_group_id", lambda nome: "grupo-1")
    atualizados = []
    monkeypatch.setattr(
        app_module, "_update",
        lambda t, i, p: atualizados.append((t, i, p)) or {"ok": True, "data": [p], "error": None},
    )

    client.post("/exercicios/salvar", data={
        "csrf_token": "test-token", "exercicio_id": "ex-1", "nome": "Agachamento livre",
    })

    assert atualizados and "criado_por" not in atualizados[0][2]


def test_base_sem_a_coluna_criado_por_ainda_salva(client, monkeypatch):

    _login(client, user_id=demo_ID, email="demo@example.org")
    monkeypatch.setattr(app_module, "_get_or_create_muscle_group_id", lambda nome: "grupo-1")
    tentativas = []

    def _insert(t, p):
        tentativas.append(dict(p))
        if "criado_por" in p:

            return {
                "ok": False, "data": None,
                "error": "Could not find the 'criado_por' column of 'tb_exercicios' in the schema cache",
            }
        return {"ok": True, "data": [p], "error": None}

    monkeypatch.setattr(app_module, "_insert", _insert)

    client.post("/exercicios/salvar", data={"csrf_token": "test-token", "nome": "Remada"})

    assert len(tentativas) == 2
    assert "criado_por" not in tentativas[1]


def test_botao_de_excluir_some_para_quem_nao_criou(client, monkeypatch):

    _login(client, user_id=demo_ID, email="demo@example.org")
    do_outro = {"id": "ex-3", "nome": "Leg press", "criado_por": OUTRO_ID}
    monkeypatch.setattr(
        app_module, "_select_all",
        lambda t, **k: {"ok": True, "data": [AGACHAMENTO_DO_demo, do_outro], "error": None},
    )
    monkeypatch.setattr(app_module, "_optional_rows", lambda t, **k: [])

    html = client.get("/exercicios").get_data(as_text=True)

    assert "/exercicios/excluir/ex-1" in html
    assert "/exercicios/excluir/ex-3" not in html

    assert "/exercicios/editar/ex-3" in html


def test_pode_excluir_acompanha_quem_esta_logado(client, monkeypatch):

    monkeypatch.setattr(
        app_module, "_select_all",
        lambda t, **k: {"ok": True, "data": [AGACHAMENTO_DO_demo], "error": None},
    )
    monkeypatch.setattr(app_module, "_optional_rows", lambda t, **k: [])

    _login(client, user_id=demo_ID, email="demo@example.org")
    with client.application.test_request_context("/"):
        pass

    _login(client, user_id=OUTRO_ID, email="outro@example.org")
    html_do_outro = client.get("/exercicios").get_data(as_text=True)
    assert "/exercicios/excluir/ex-1" not in html_do_outro

    _login(client, user_id=demo_ID, email="demo@example.org")
    html_do_demo = client.get("/exercicios").get_data(as_text=True)
    assert "/exercicios/excluir/ex-1" in html_do_demo
