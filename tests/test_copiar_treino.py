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


def _sessao_personal(client):
    with client.session_transaction() as sess:
        sess["user_id"] = "personal-1"
        sess["user_email"] = "personal@exemplo.com"
        sess["user_nome"] = "Personal de Teste"
        sess["user_role"] = "Personal Trainer"
        sess["_csrf_token"] = "csrf-de-teste"
    return "csrf-de-teste"


ANA = {"id": "al-ana", "nome": "Ana", "email": "ana@exemplo.com", "status": "Ativo"}
BRUNO = {"id": "al-bruno", "nome": "Bruno", "email": "bruno@exemplo.com", "status": "Ativo"}

LINHAS = [
    "Supino reto - 4x12 :: 20kg :: 60s :: segunda",
    "Agachamento - 3x10 :: 40kg :: 90s",
]
TREINO_ANA = {
    "id": "t-ana",
    "nome": "Treino A",
    "aluno_id": "al-ana",
    "aluno_nome": "Ana",
    "observacoes": "Aquecer 10 min antes",
    "dias_semana": ["segunda", "quarta"],
    "exercicios_raw": "\n".join(LINHAS),
    "exercicios_lista": [{"id": "ex-1"}, {"id": "ex-2"}],
    "status": "Ativo",
}


@pytest.fixture
def ambiente(monkeypatch):

    gravados, emails = [], []
    alunos = {ANA["id"]: ANA, BRUNO["id"]: BRUNO}

    def _fake_insert(table, payload):
        gravados.append({"table": table, "payload": dict(payload)})
        return {"ok": True, "data": [{**payload, "id": "t-nova"}], "error": None}

    def _fake_update(*args, **kwargs):
        raise AssertionError("copiar nao pode alterar o treino original")

    monkeypatch.setattr(app_module, "_insert", _fake_insert)
    monkeypatch.setattr(app_module, "_update", _fake_update)
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda aluno_id: alunos.get(str(aluno_id or "")))
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [TREINO_ANA] if aluno_id in (None, "al-ana") else [])
    monkeypatch.setattr(app_module, "_deliver_email", lambda *args, **kwargs: emails.append(args))
    return {"gravados": gravados, "emails": emails}


def test_rota_de_copiar_treino_existe():
    metodos = {
        str(regra.rule): regra.methods
        for regra in app_module.app.url_map.iter_rules()
        if str(regra.rule) == "/treinos/copiar/<treino_id>"
    }
    assert metodos, "o personal precisa de uma rota para copiar treino"
    assert "POST" in metodos["/treinos/copiar/<treino_id>"]


def test_copia_cria_treino_novo_no_aluno_de_destino(client, ambiente):
    token = _sessao_personal(client)

    resposta = client.post(
        "/treinos/copiar/t-ana",
        data={"aluno_id": "al-ana", "aluno_destino_id": "al-bruno", "nome": "", "csrf_token": token},
    )

    assert resposta.status_code == 302
    assert "aluno_id=al-bruno" in resposta.headers["Location"], "depois de copiar, abre os treinos do aluno de destino"
    assert len(ambiente["gravados"]) == 1
    gravado = ambiente["gravados"][0]
    payload = gravado["payload"]
    assert gravado["table"] == app_module.TABLE_TREINOS
    assert payload["aluno_id"] == "al-bruno"
    assert "id" not in payload, "a copia e um registro novo, nao reaproveita o id do original"
    assert payload["nome"] == "Treino A", "sem nome novo, mantem o nome do original"
    assert payload["observacoes"] == "Aquecer 10 min antes"
    assert payload["dias_semana"] == ["segunda", "quarta"]
    assert payload["exercicios"] == LINHAS, "series, carga, descanso e dias de cada exercicio vao junto"
    assert payload["exercicios_raw"] == "\n".join(LINHAS)
    assert ambiente["emails"] == [], "copiar treino nao envia e-mail ao aluno"


def test_copia_permite_renomear_o_treino(client, ambiente):
    token = _sessao_personal(client)

    client.post(
        "/treinos/copiar/t-ana",
        data={"aluno_id": "al-ana", "aluno_destino_id": "al-bruno", "nome": "Treino A - Bruno", "csrf_token": token},
    )

    assert ambiente["gravados"][0]["payload"]["nome"] == "Treino A - Bruno"


def test_nao_copia_para_aluno_de_outro_personal(client, ambiente):
    token = _sessao_personal(client)

    resposta = client.post(
        "/treinos/copiar/t-ana",
        data={"aluno_id": "al-ana", "aluno_destino_id": "al-de-outro-personal", "csrf_token": token},
    )

    assert resposta.status_code == 302
    assert ambiente["gravados"] == []
    assert ambiente["emails"] == []


def test_nao_copia_treino_que_o_personal_nao_enxerga(client, ambiente):
    token = _sessao_personal(client)

    client.post(
        "/treinos/copiar/t-inexistente",
        data={"aluno_id": "al-ana", "aluno_destino_id": "al-bruno", "csrf_token": token},
    )

    assert ambiente["gravados"] == []


def test_copia_exige_csrf(client, ambiente):
    _sessao_personal(client)

    client.post("/treinos/copiar/t-ana", data={"aluno_id": "al-ana", "aluno_destino_id": "al-bruno"})

    assert ambiente["gravados"] == []


def test_banco_sem_coluna_dias_semana_ainda_copia(client, ambiente, monkeypatch):
    token = _sessao_personal(client)
    tentativas = []

    def _insert_sem_dias(table, payload):
        tentativas.append(dict(payload))
        if "dias_semana" in payload:
            return {"ok": False, "data": None, "error": "Could not find the 'dias_semana' column of 'tb_treino'"}
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_insert", _insert_sem_dias)

    client.post(
        "/treinos/copiar/t-ana",
        data={"aluno_id": "al-ana", "aluno_destino_id": "al-bruno", "csrf_token": token},
    )

    assert len(tentativas) == 2
    assert "dias_semana" not in tentativas[-1]
    assert tentativas[-1]["exercicios"] == LINHAS


def test_tela_de_treinos_mostra_botao_e_modal_de_copia(client, monkeypatch):
    _sessao_personal(client)
    monkeypatch.setattr(app_module, "_students", lambda: [ANA, BRUNO])
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [dict(TREINO_ANA)])
    monkeypatch.setattr(app_module, "_exercicios_concluidos", lambda aluno_id, treino_id: set())
    monkeypatch.setattr(app_module, "_exercises", lambda: [])
    monkeypatch.setattr(app_module, "_treino_history", lambda aluno_id=None: [])
    monkeypatch.setattr(app_module, "_load_rows", lambda *args, **kwargs: [])

    resposta = client.get("/treinos?aluno_id=al-ana&copiar_treino_id=t-ana")

    assert resposta.status_code == 200
    html = resposta.get_data(as_text=True)
    assert "Copiar para outro aluno" in html
    assert 'id="copiar-treino-modal"' in html
    assert 'action="/treinos/copiar/t-ana"' in html
    modal = html.split('id="copiar-treino-modal"', 1)[1]
    assert '<option value="al-bruno">Bruno</option>' in modal
    assert '<option value="al-ana">' not in modal, "o aluno dono do treino nao aparece como destino"


def test_criar_treino_nao_envia_email_ao_aluno(client, ambiente):
    token = _sessao_personal(client)

    resposta = client.post(
        "/treinos/novo",
        data={"aluno_id": "al-bruno", "nome": "Treino B", "exercicios_raw": LINHAS[0], "csrf_token": token},
    )

    assert resposta.status_code == 302
    assert len(ambiente["gravados"]) == 1
    assert ambiente["emails"] == [], "treino novo nao envia mais e-mail ao aluno"
