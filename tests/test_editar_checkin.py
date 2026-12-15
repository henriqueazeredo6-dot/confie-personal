\
\
\
\
\
\
\


from datetime import datetime

import pytest

import app as app_module


CHECKIN_DO_ALUNO = {
    "id": "e1", "aluno_id": "al-1", "treino_id": "t1", "status": "concluido", "serie_registrada": False,
    "iniciado_em": "2026-10-20T09:00:00", "concluido_em": "2026-10-20T10:00:00", "duracao_segundos": 3600,
}
CHECKIN_DO_PERSONAL = {**CHECKIN_DO_ALUNO, "id": "e2", "registrado_por": "p1"}


@pytest.fixture
def aluno(monkeypatch):
    app_module.app.config["TESTING"] = True
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "al-1", "nome": "aluna"})
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 11, 16, 12, 0))
    with app_module.app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_email"] = "aluna@exemplo.com"
            sess["user_role"] = "Aluno"
            sess["user_id"] = "user-aluna"
            sess["_csrf_token"] = "tok"
        yield client


@pytest.fixture
def personal(monkeypatch):
    app_module.app.config["TESTING"] = True
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 11, 16, 12, 0))
    with app_module.app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = "p1"
            sess["user_email"] = "personal@teste.com"
            sess["user_role"] = "Personal Trainer"
            sess["_csrf_token"] = "tok"
        yield client


def _banco(monkeypatch, rows):
    por_id = {r["id"]: r for r in rows}
    monkeypatch.setattr(app_module, "_load_rows",
                        lambda tabela, filters=None, **kw: [por_id[filters["id"]]] if filters and filters.get("id") in por_id else [])
    gravados = []
    monkeypatch.setattr(app_module, "_update_execucao_defensivo",
                        lambda row_id, payload: gravados.append((row_id, dict(payload))) or {"ok": True, "data": [], "error": None})
    return gravados


@pytest.mark.parametrize("row", [CHECKIN_DO_ALUNO, CHECKIN_DO_PERSONAL])
def test_aluno_edita_check_in_feito_por_ele_ou_pelo_personal(aluno, monkeypatch, row):
    gravados = _banco(monkeypatch, [row])
    resp = aluno.post(f"/aluno/checkin/{row['id']}/ajustar",
                      data={"csrf_token": "tok", "minutos": "50", "data": "2026-10-19", "hora": "08:30"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/aluno/checkins")
    assert gravados == [(row["id"], {
        "duracao_segundos": 3000,
        "concluido_em": "2026-10-19T08:30:00",
        "iniciado_em": "2026-10-19T07:40:00",
    })]


def test_aluno_nao_edita_check_in_de_outro_aluno(aluno, monkeypatch):
    gravados = _banco(monkeypatch, [{**CHECKIN_DO_ALUNO, "aluno_id": "outro"}])
    aluno.post("/aluno/checkin/e1/ajustar", data={"csrf_token": "tok", "minutos": "50"})
    assert gravados == []


def test_aluno_nao_edita_marcacao_de_serie(aluno, monkeypatch):
    gravados = _banco(monkeypatch, [{**CHECKIN_DO_ALUNO, "serie_registrada": True}])
    aluno.post("/aluno/checkin/e1/ajustar", data={"csrf_token": "tok", "minutos": "50"})
    assert gravados == []


def test_aluno_sem_csrf_nao_grava(aluno, monkeypatch):
    gravados = _banco(monkeypatch, [CHECKIN_DO_ALUNO])
    aluno.post("/aluno/checkin/e1/ajustar", data={"minutos": "50"})
    assert gravados == []


def test_personal_edita_check_in_antigo_feito_pelo_aluno_e_volta_ao_historico(personal, monkeypatch):
    monkeypatch.setattr(app_module, "_owned_execucao_or_none", lambda execucao_id: CHECKIN_DO_ALUNO)
    gravados = _banco(monkeypatch, [CHECKIN_DO_ALUNO])
    resp = personal.post("/agenda/treino/e1/ajustar",
                         data={"csrf_token": "tok", "minutos": "40", "voltar": "/treinos?aluno_id=al-1"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/treinos?aluno_id=al-1")
    assert gravados and gravados[0][1]["duracao_segundos"] == 2400


def test_voltar_externo_e_ignorado(personal, monkeypatch):
    monkeypatch.setattr(app_module, "_owned_execucao_or_none", lambda execucao_id: CHECKIN_DO_ALUNO)
    _banco(monkeypatch, [CHECKIN_DO_ALUNO])
    resp = personal.post("/agenda/treino/e1/ajustar",
                         data={"csrf_token": "tok", "minutos": "40", "voltar": "//evil.example/x"})
    assert "evil.example" not in resp.headers["Location"]
    assert "/agenda" in resp.headers["Location"]


def test_personal_exclui_apenas_o_checkin_escolhido_e_volta_ao_historico(personal, monkeypatch):
    checkins = {
        "e1": CHECKIN_DO_ALUNO,
        "e2": {**CHECKIN_DO_ALUNO, "id": "e2"},
    }
    monkeypatch.setattr(app_module, "_owned_execucao_or_none", checkins.get)

    def excluir(tabela, registro_id):
        assert tabela == app_module.TABLE_EXECUCOES
        checkins.pop(registro_id)
        return {"ok": True, "data": [], "error": None}

    monkeypatch.setattr(app_module, "_delete", excluir)
    destino = "/treinos?aluno_id=al-1&historico=1"
    resp = personal.post("/agenda/treino/e2/remover", data={"csrf_token": "tok", "voltar": destino})

    assert resp.status_code == 302
    assert resp.headers["Location"] == destino
    assert checkins == {"e1": CHECKIN_DO_ALUNO}


def test_historico_traz_dados_para_o_formulario_de_edicao(monkeypatch):
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [{"id": "t1", "nome": "Treino A"}])
    monkeypatch.setattr(app_module, "_load_rows", lambda tabela, filters=None, **kw: [CHECKIN_DO_ALUNO, CHECKIN_DO_PERSONAL])
    monkeypatch.setattr(app_module, "_schedule_rows", lambda *a, **kw: [])
    historico = app_module._treino_history("al-1")
    assert {h["execucao_id"] for h in historico} == {"e1", "e2"}
    for h in historico:
        assert (h["fim_data"], h["fim_hora"], h["duracao_minutos"]) == ("2026-10-20", "10:00", 60)
