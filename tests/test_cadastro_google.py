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


SUB_DO_GOOGLE = "100000000000000000001"
UM_UUID = "44444444-4444-4444-8444-444444444444"


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


def _capturar_insert(monkeypatch):
    gravados = []

    def _insert(tabela, payload):

        valor = payload.get("auth_user_id")
        if valor is not None and not app_module._is_uuid(valor):
            return {
                "ok": False, "data": None,
                "error": f'invalid input syntax for type uuid: "{valor}"',
            }
        gravados.append((tabela, payload))
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_insert", _insert)
    monkeypatch.setattr(app_module, "_insert_raw", _insert)
    return gravados


def test_sub_do_google_nao_vira_auth_user_id():
    assert app_module._auth_user_id_para_banco(SUB_DO_GOOGLE) is None


def test_uuid_de_verdade_passa():
    assert app_module._auth_user_id_para_banco(UM_UUID) == UM_UUID


def test_vazio_vira_nada():
    assert app_module._auth_user_id_para_banco("") is None
    assert app_module._auth_user_id_para_banco(None) is None


def test_cadastro_por_google_conclui_com_email_novo(client, monkeypatch):
    google_user = {"sub": SUB_DO_GOOGLE, "email": "novo@example.org", "nome": "Personal Novo", "picture": ""}
    with client.session_transaction() as sess:
        sess["google_signup_user"] = google_user
        sess["_csrf_token"] = "test-token"

    monkeypatch.setattr(app_module, "_ready", lambda: True)
    monkeypatch.setattr(app_module, "_find_user_by_email", lambda e: {"ok": True, "data": None, "error": None})
    monkeypatch.setattr(app_module, "_table_has_local_passwords", lambda: True)
    gravados = _capturar_insert(monkeypatch)

    resposta = client.post("/cadastro/google/completar", data={
        "csrf_token": "test-token", "nome": "Personal Novo", "tipo-conta": "Personal Trainer",
    }, follow_redirects=True)

    assert resposta.status_code == 200
    assert len(gravados) == 1, "o cadastro tem que gravar a conta"
    assert gravados[0][1]["email"] == "novo@example.org"
    assert "auth_user_id" not in gravados[0][1]


def test_login_com_google_cria_conta_sem_quebrar(client, monkeypatch):

    monkeypatch.setattr(app_module, "_ready", lambda: True)
    monkeypatch.setattr(app_module, "GOOGLE_LOGIN_AUTO_CREATE", True)
    monkeypatch.setattr(app_module, "_find_user_by_email", lambda e: {"ok": True, "data": None, "error": None})
    monkeypatch.setattr(app_module, "_select_first_by", lambda t, c, v: {"ok": True, "data": None, "error": None})
    monkeypatch.setattr(app_module, "_can_access_personal_area", lambda row: True)
    gravados = _capturar_insert(monkeypatch)

    with app_module.app.test_request_context("/"):
        resultado = app_module._google_login_session_payload(
            {"sub": SUB_DO_GOOGLE, "email": "outro@example.org", "nome": "Alguem"}
        )

    assert resultado["ok"] is True, resultado.get("error")
    assert len(gravados) == 1
    assert "auth_user_id" not in gravados[0][1]


def test_sub_continua_na_sessao_mesmo_sem_ir_para_o_banco():

    google_user = {"sub": SUB_DO_GOOGLE, "email": "x@example.org", "nome": "X"}

    payload = app_module._session_payload_from_user_row({"id": "u1", "email": "x@example.org"}, google_user)

    assert payload["auth_user_id"] == SUB_DO_GOOGLE


def test_api_de_aluno_recusa_auth_user_id_que_nao_e_uuid(client, monkeypatch):
    with client.session_transaction() as sess:
        sess["user_email"] = "demo@example.org"
        sess["user_role"] = "Personal Trainer"
        sess["user_id"] = "11111111-1111-4111-8111-111111111111"
        sess["_csrf_token"] = "test-token"
    gravados = _capturar_insert(monkeypatch)

    client.post("/api/alunos", json={
        "nome": "Ana", "email": "ana@x", "auth_user_id": SUB_DO_GOOGLE,
    })

    assert len(gravados) == 1
    assert gravados[0][1]["auth_user_id"] is None
