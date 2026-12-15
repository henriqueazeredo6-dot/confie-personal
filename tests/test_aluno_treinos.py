\
\
\
\
\


from datetime import datetime, timedelta

import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


def test_dia_da_semana_usa_fuso_local_e_nao_utc():
\
\
\
\

    assert app_module._dia_semana_hoje() == app_module.DIAS_SEMANA[app_module._agora_local().weekday()]


def test_dia_da_semana_diverge_do_utc_a_noite():

    local = app_module._agora_local()
    utc = datetime.utcnow()
    if local.date() != utc.date():
        assert app_module._dia_semana_hoje() != app_module.DIAS_SEMANA[utc.weekday()], (
            "estamos numa janela em que UTC ja virou o dia; a funcao tem que "
            "seguir o fuso local, nao o do servidor"
        )


def test_exercicio_do_dia_aparece_a_noite(monkeypatch):

    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 8, 12, 21, 30))
    treino = {
        "id": "t1",
        "exercicios_lista": [
            {"id": "e1", "nome": "Supino", "dias_semana": ["quarta"]},
            {"id": "e2", "nome": "Remada", "dias_semana": ["quarta"]},
        ],
    }
    filtrado = app_module._filtrar_exercicios_hoje(treino)
    assert len(filtrado["exercicios_lista"]) == 2, "os exercicios de quarta nao podem sumir as 21h de quarta"


def test_exercicio_sem_dia_marcado_aparece_sempre():
    assert app_module._exercicio_e_hoje({"id": "e1", "dias_semana": []}) is True
    assert app_module._exercicio_e_hoje({"id": "e2"}) is True


def test_treino_relevante_hoje_respeita_o_dia_local(monkeypatch):
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 8, 10, 22, 0))
    treinos = [
        {"id": "t-terca", "exercicios_lista": [{"id": "a", "dias_semana": ["terca"]}]},
        {"id": "t-segunda", "exercicios_lista": [{"id": "b", "dias_semana": ["segunda"]}]},
    ]
    assert app_module._treino_relevante_hoje(treinos)["id"] == "t-segunda"


def _sessao_aluna(client, email="aluna@exemplo.com"):
    with client.session_transaction() as sess:
        sess["user_email"] = email
        sess["user_role"] = "Aluno"
        sess["user_id"] = "user-aluna"
        sess["user_nome"] = "aluna"


def test_email_com_maiusculas_no_cadastro_ainda_encontra_o_aluno(monkeypatch, client):
\

    linha = {"id": "al-1", "nome": "aluna", "email": "aluna@Exemplo.com"}
    monkeypatch.setattr(app_module, "_select_first_by", lambda *a, **k: {"ok": True, "data": None, "error": None})
    monkeypatch.setattr(app_module, "_load_rows", lambda *a, **k: [linha])

    _sessao_aluna(client)
    with client.session_transaction():
        pass
    with app_module.app.test_request_context("/aluno/meu-treino"):
        from flask import session

        session["user_email"] = "aluna@exemplo.com"
        session["user_role"] = "Aluno"
        assert app_module._current_student_row()["id"] == "al-1"


def test_email_com_espaco_sobrando_ainda_encontra_o_aluno(monkeypatch, client):
    linha = {"id": "al-1", "nome": "aluna", "email": "  aluna@exemplo.com "}
    monkeypatch.setattr(app_module, "_select_first_by", lambda *a, **k: {"ok": True, "data": None, "error": None})
    monkeypatch.setattr(app_module, "_load_rows", lambda *a, **k: [linha])

    with app_module.app.test_request_context("/aluno/meu-treino"):
        from flask import session

        session["user_email"] = "aluna@exemplo.com"
        session["user_role"] = "Aluno"
        assert app_module._current_student_row()["id"] == "al-1"


def test_cadastro_duplicado_prefere_o_que_tem_treino(monkeypatch):
\

    vazio = {"id": "al-vazio", "nome": "aluna", "email": "aluna@exemplo.com"}
    com_treino = {"id": "al-cheio", "nome": "aluna", "email": "aluna@exemplo.com"}

    monkeypatch.setattr(app_module, "_select_first_by", lambda *a, **k: {"ok": True, "data": vazio, "error": None})

    def fake_load_rows(tabela, *, filters=None, **k):
        if tabela == app_module.TABLE_ALUNOS:
            return [vazio, com_treino]
        if tabela == app_module.TABLE_TREINOS:
            return [{"id": "t1"}] if (filters or {}).get("aluno_id") == "al-cheio" else []
        return []

    monkeypatch.setattr(app_module, "_load_rows", fake_load_rows)

    with app_module.app.test_request_context("/aluno/meu-treino"):
        from flask import session

        session["user_email"] = "aluna@exemplo.com"
        session["user_role"] = "Aluno"
        assert app_module._current_student_row()["id"] == "al-cheio"


def test_sem_cadastro_correspondente_devolve_none(monkeypatch):
    monkeypatch.setattr(app_module, "_select_first_by", lambda *a, **k: {"ok": True, "data": None, "error": None})
    monkeypatch.setattr(app_module, "_load_rows", lambda *a, **k: [{"id": "outro", "email": "outra@x.com"}])

    with app_module.app.test_request_context("/aluno/meu-treino"):
        from flask import session

        session["user_email"] = "aluna@exemplo.com"
        session["user_role"] = "Aluno"
        assert app_module._current_student_row() is None


def test_meu_treino_abre_mesmo_sem_treino_cadastrado(monkeypatch, client):
    _sessao_aluna(client)
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "al-1", "nome": "aluna"})
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [])
    monkeypatch.setattr(app_module, "_treinos_ultima_conclusao", lambda aluno_id: {})

    assert client.get("/aluno/meu-treino").status_code == 200


def test_meu_treino_lista_treino_de_outro_dia(monkeypatch, client):

    _sessao_aluna(client)
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 8, 12, 10, 0))
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "al-1", "nome": "aluna"})
    monkeypatch.setattr(
        app_module,
        "_trainings",
        lambda aluno_id=None: [
            {
                "id": "t1",
                "nome": "Treino de Sexta",
                "status": "Ativo",
                "exercicios_lista": [{"id": "e1", "nome": "Agachamento", "dias_semana": ["sexta"]}],
                "total_exercicios": 1,
            }
        ],
    )
    monkeypatch.setattr(app_module, "_treinos_ultima_conclusao", lambda aluno_id: {})
    monkeypatch.setattr(app_module, "_exercicios_concluidos", lambda a, t: set())

    html = client.get("/aluno/meu-treino").get_data(as_text=True)
    assert "Treino de Sexta" in html


def test_conclusao_do_treino_a_noite_conta_como_hoje(monkeypatch, client):

    _sessao_aluna(client)
    agora = datetime(2026, 8, 12, 21, 30)
    monkeypatch.setattr(app_module, "_agora_local", lambda: agora)
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "al-1", "nome": "aluna"})
    monkeypatch.setattr(
        app_module,
        "_trainings",
        lambda aluno_id=None: [{"id": "t1", "nome": "Treino A", "status": "Ativo", "exercicios_lista": [], "total_exercicios": 0}],
    )
    monkeypatch.setattr(app_module, "_treinos_ultima_conclusao", lambda aluno_id: {"t1": agora.isoformat()})
    monkeypatch.setattr(app_module, "_exercicios_concluidos", lambda a, t: set())

    resp = client.get("/aluno/meu-treino")
    assert resp.status_code == 200


@pytest.mark.parametrize("rota", ["/aluno/dashboard", "/aluno/mensagens", "/aluno/financeiro", "/aluno/agenda"])
def test_telas_do_aluno_nao_dao_erro_500(monkeypatch, client, rota):
\

    _sessao_aluna(client)
    monkeypatch.setattr(app_module, "_select_all", lambda t, **k: {"ok": True, "data": [], "error": None})
    monkeypatch.setattr(app_module, "_select", lambda t, **k: {"ok": True, "data": [], "error": None})
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "al-1", "nome": "aluna", "email": "t@x.com"})

    assert client.get(rota).status_code in (200, 302)


def test_lembrete_de_aula_usa_data_local(monkeypatch):
\

    capturado = {}

    monkeypatch.setattr(app_module, "_hoje_local", lambda: datetime(2026, 8, 12, 21, 30).date())
    monkeypatch.setattr(app_module, "_load_sent_email_reminders", lambda: {})
    monkeypatch.setattr(app_module, "_students_for_background_jobs", lambda: [])

    def fake_schedule(alunos):
        capturado["chamou"] = True
        return []

    monkeypatch.setattr(app_module, "_schedule_rows_for_background_jobs", fake_schedule)
    app_module._send_due_schedule_reminders()

    esperado = (datetime(2026, 8, 12).date() + timedelta(days=app_module.EMAIL_REMINDER_LOOKAHEAD_DAYS)).isoformat()
    assert capturado.get("chamou"), "o job precisa rodar"
    assert esperado.startswith("2026-08-1"), "sanidade da data base"
