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


ADMIN_ID = "33333333-3333-4333-8333-333333333333"
PENDENTE_ID = "55555555-5555-4555-8555-555555555555"


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


def _login_admin(client):
    with client.session_transaction() as sess:
        sess["user_email"] = "admin@example.org"
        sess["user_role"] = "Admin"
        sess["user_id"] = ADMIN_ID
        sess["user_nome"] = "Admin"
        sess["_csrf_token"] = "test-token"


CANDIDATO_PENDENTE = {
    "id": PENDENTE_ID, "nome": "Aluna Teste", "email": "maria@x",
    "tipo_conta": "Personal Trainer", "status_aprovacao": "pendente",
}


def _preparar_aprovacao(client, monkeypatch, *, colunas_existem=True):
    _login_admin(client)
    monkeypatch.setattr(app_module, "_current_user_can_approve_personal", lambda: True)
    monkeypatch.setattr(
        app_module, "_select_one",
        lambda t, i: {"ok": True, "data": CANDIDATO_PENDENTE, "error": None},
    )
    gravados = []

    def _update(tabela, row_id, payload):
        gravados.append(dict(payload))
        if not colunas_existem and "aprovado_por" in payload:
            return {"ok": False, "data": None, "error":
                    "Could not find the 'aprovado_por' column of 'tb_usuario' in the schema cache"}
        if not colunas_existem and "aprovado_em" in payload:
            return {"ok": False, "data": None, "error":
                    "Could not find the 'aprovado_em' column of 'tb_usuario' in the schema cache"}
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_update", _update)
    return gravados


def test_aprovar_personal_grava_a_decisao(client, monkeypatch):

    gravados = _preparar_aprovacao(client, monkeypatch)

    client.post(f"/configuracoes/usuarios/{PENDENTE_ID}/aprovar", data={"csrf_token": "test-token"})

    assert gravados, "aprovar tem que gravar alguma coisa"
    assert gravados[-1]["status_aprovacao"] == app_module.APPROVAL_STATUS_APPROVED
    assert gravados[-1]["aprovado_por"] == ADMIN_ID


def test_rejeitar_personal_grava_a_decisao(client, monkeypatch):
    gravados = _preparar_aprovacao(client, monkeypatch)

    client.post(f"/configuracoes/usuarios/{PENDENTE_ID}/rejeitar", data={"csrf_token": "test-token"})

    assert gravados[-1]["status_aprovacao"] == app_module.APPROVAL_STATUS_REJECTED


def test_aprovacao_funciona_em_base_sem_as_colunas_de_auditoria(client, monkeypatch):

    gravados = _preparar_aprovacao(client, monkeypatch, colunas_existem=False)

    client.post(f"/configuracoes/usuarios/{PENDENTE_ID}/aprovar", data={"csrf_token": "test-token"})

    ultima = gravados[-1]
    assert ultima["status_aprovacao"] == app_module.APPROVAL_STATUS_APPROVED
    assert "aprovado_por" not in ultima and "aprovado_em" not in ultima


def test_sessao_sem_id_nao_manda_vazio_para_campo_uuid(client, monkeypatch):

    _login_admin(client)
    with client.session_transaction() as sess:
        sess["user_id"] = ""
    monkeypatch.setattr(app_module, "_current_user_can_approve_personal", lambda: True)
    monkeypatch.setattr(
        app_module, "_select_one",
        lambda t, i: {"ok": True, "data": CANDIDATO_PENDENTE, "error": None},
    )
    gravados = []
    monkeypatch.setattr(
        app_module, "_update",
        lambda t, i, p: gravados.append(dict(p)) or {"ok": True, "data": [p], "error": None},
    )

    client.post(f"/configuracoes/usuarios/{PENDENTE_ID}/aprovar", data={"csrf_token": "test-token"})

    assert "aprovado_por" not in gravados[-1]


def _login_personal(client):
    with client.session_transaction() as sess:
        sess["user_email"] = "demo@example.org"
        sess["user_role"] = "Personal Trainer"
        sess["user_id"] = "11111111-1111-4111-8111-111111111111"
        sess["_csrf_token"] = "test-token"


def test_api_cria_aluno_gravando_na_coluna_plano(client, monkeypatch):
    _login_personal(client)
    gravados = []
    monkeypatch.setattr(
        app_module, "_insert_raw",
        lambda t, p: gravados.append(dict(p)) or {"ok": True, "data": [p], "error": None},
    )

    client.post("/api/alunos", json={"nome": "Ana", "email": "ana@x", "plano_id": "plano-1"})

    assert gravados, "a criacao tem que chegar no banco"
    assert gravados[0]["plano"] == "plano-1"
    assert "plano_id" not in gravados[0]


def test_api_edita_aluno_gravando_na_coluna_plano(client, monkeypatch):
    _login_personal(client)
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: {"id": i})
    gravados = []
    monkeypatch.setattr(
        app_module, "_update",
        lambda t, i, p: gravados.append(dict(p)) or {"ok": True, "data": [p], "error": None},
    )

    client.put("/api/alunos/aluno-1", json={"plano_id": "plano-2"})

    assert gravados[0]["plano"] == "plano-2"
    assert "plano_id" not in gravados[0]
