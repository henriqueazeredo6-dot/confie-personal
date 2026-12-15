\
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


def test_troca_series_e_reps_preservando_carga_descanso_e_dias():
    raw = "Supino - 4x12 :: 20kg :: 60s :: segunda,quarta\nRemada - 3x10"
    alterado = app_module._definir_series_reps_exercicio(raw, "ex-1", "5", "8")
    assert alterado["linhas"][0] == "Supino - 5x8 :: 20kg :: 60s :: segunda,quarta"
    assert alterado["linhas"][1] == "Remada - 3x10"
    ex = app_module._parse_exercises(alterado["linhas"])[0]
    assert (ex["series"], ex["repeticoes"], ex["carga"], ex["descanso"]) == ("5", "8", "20kg", "60s")
    assert ex["dias_semana"] == ["segunda", "quarta"]


def test_troca_faixa_de_reps_inteira():
    alterado = app_module._definir_series_reps_exercicio("Agachamento - 4x10-12", "ex-1", 3, 15)
    assert alterado["linhas"][0] == "Agachamento - 3x15"


def test_mantem_o_resto_da_prescricao():
    alterado = app_module._definir_series_reps_exercicio("Prancha - 3 de 15 cadencia lenta", "ex-1", 4, 20)
    assert alterado["linhas"][0] == "Prancha - 4x20 cadencia lenta"


def test_exercicio_sem_series_ganha_series():
    alterado = app_module._definir_series_reps_exercicio("Abdominal :: 5kg", "ex-1", 3, 15)
    assert alterado["linhas"][0] == "Abdominal - 3x15 :: 5kg"
    assert app_module._parse_exercises(alterado["linhas"])[0]["series"] == "3"


def test_formato_sem_hifen_tambem_funciona():
    alterado = app_module._definir_series_reps_exercicio("Rosca direta 3x12", "ex-1", 4, 10)
    ex = app_module._parse_exercises(alterado["linhas"])[0]
    assert (ex["nome"], ex["series"], ex["repeticoes"]) == ("Rosca direta", "4", "10")


@pytest.mark.parametrize("series,reps", [("0", "10"), ("21", "10"), ("3", "0"), ("3", "101"), ("", "10"), ("a", "b"), ("3;x", "10")])
def test_valores_invalidos_sao_recusados(series, reps):
    assert app_module._definir_series_reps_exercicio("Supino - 4x12", "ex-1", series, reps) is None


def test_exercicio_inexistente_e_recusado():
    assert app_module._definir_series_reps_exercicio("Supino - 4x12", "ex-9", 3, 10) is None
    assert app_module._definir_series_reps_exercicio("Supino - 4x12", "qualquer", 3, 10) is None


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


def _sessao(client, role, user_id):
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["user_email"] = f"{user_id}@exemplo.com"
        sess["user_nome"] = "Teste"
        sess["user_role"] = role
        sess["_csrf_token"] = "csrf-de-teste"
    return "csrf-de-teste"


def test_aluno_salva_series_pela_rota(client, monkeypatch):
    token = _sessao(client, "Aluno", "u-aluno")
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "a1"})
    monkeypatch.setattr(app_module, "_student_training_or_none",
                        lambda treino_id, aluno: {"id": "t1", "exercicios_raw": "Supino - 4x12 :: 20kg"})
    gravado = {}
    monkeypatch.setattr(app_module, "_update",
                        lambda table, row_id, payload: gravado.update(table=table, row_id=row_id, payload=dict(payload))
                        or {"ok": True, "data": [payload], "error": None})

    resp = client.post("/aluno/treino/t1/series",
                       data={"csrf_token": token, "exercicio_id": "ex-1", "series": "3", "repeticoes": "15"})
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "series": "3", "repeticoes": "15"}
    assert gravado["table"] == app_module.TABLE_TREINOS
    assert gravado["payload"]["exercicios_raw"] == "Supino - 3x15 :: 20kg"


def test_aluno_series_invalidas_nao_grava(client, monkeypatch):
    token = _sessao(client, "Aluno", "u-aluno")
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "a1"})
    monkeypatch.setattr(app_module, "_student_training_or_none",
                        lambda treino_id, aluno: {"id": "t1", "exercicios_raw": "Supino - 4x12"})
    chamadas = []
    monkeypatch.setattr(app_module, "_update", lambda *a: chamadas.append(a) or {"ok": True, "data": [], "error": None})
    resp = client.post("/aluno/treino/t1/series",
                       data={"csrf_token": token, "exercicio_id": "ex-1", "series": "99", "repeticoes": "15"})
    assert resp.status_code == 400
    assert chamadas == []


def _checkin(monkeypatch, row):
    monkeypatch.setattr(app_module, "_owned_execucao_or_none", lambda execucao_id: row)
    updates = []
    monkeypatch.setattr(app_module, "_update_execucao_defensivo",
                        lambda row_id, payload: updates.append(dict(payload)) or {"ok": True, "data": [payload], "error": None})
    return updates


CONCLUIDO = {
    "id": "e1", "status": "concluido", "serie_registrada": False,
    "iniciado_em": "2026-10-28T09:00:00", "concluido_em": "2026-10-28T10:00:00", "duracao_segundos": 3600,
}


def test_personal_corrige_so_o_horario(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 10, 28, 15, 0))
    updates = _checkin(monkeypatch, dict(CONCLUIDO))
    client.post("/agenda/treino/e1/ajustar", data={"csrf_token": token, "hora": "08:30"})
    assert updates == [{"concluido_em": "2026-10-28T08:30:00", "iniciado_em": "2026-10-28T07:30:00"}]


def test_personal_corrige_tempo_e_horario_juntos(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 10, 28, 15, 0))
    updates = _checkin(monkeypatch, dict(CONCLUIDO))
    client.post("/agenda/treino/e1/ajustar", data={"csrf_token": token, "minutos": "45", "hora": "11:00"})
    assert updates == [{
        "duracao_segundos": 2700,
        "concluido_em": "2026-10-28T11:00:00",
        "iniciado_em": "2026-10-28T10:15:00",
    }]


def test_tempo_sem_mudar_hora_mantem_o_fim(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 10, 28, 15, 0))
    updates = _checkin(monkeypatch, dict(CONCLUIDO))

    client.post("/agenda/treino/e1/ajustar", data={"csrf_token": token, "minutos": "30", "hora": "10:00"})
    assert updates == [{"duracao_segundos": 1800, "iniciado_em": "2026-10-28T09:30:00"}]


def test_horario_no_futuro_e_recusado(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 10, 28, 12, 0))
    updates = _checkin(monkeypatch, dict(CONCLUIDO))
    client.post("/agenda/treino/e1/ajustar", data={"csrf_token": token, "hora": "18:00"})
    assert updates == []


@pytest.mark.parametrize("dados", [{}, {"minutos": "abc"}, {"hora": "25:00"}])
def test_ajuste_vazio_ou_invalido_nao_grava(client, monkeypatch, dados):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 10, 28, 15, 0))
    updates = _checkin(monkeypatch, dict(CONCLUIDO))
    client.post("/agenda/treino/e1/ajustar", data={"csrf_token": token, **dados})
    assert updates == []


def test_personal_remove_checkin(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_owned_execucao_or_none", lambda execucao_id: dict(CONCLUIDO))
    apagados = []
    monkeypatch.setattr(app_module, "_delete",
                        lambda table, row_id: apagados.append((table, row_id)) or {"ok": True, "data": [], "error": None})
    resp = client.post("/agenda/treino/e1/remover", data={"csrf_token": token})
    assert resp.status_code == 302
    assert apagados == [(app_module.TABLE_EXECUCOES, "e1")]


def test_remover_nao_apaga_marcacao_de_serie(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_owned_execucao_or_none",
                        lambda execucao_id: {"id": "s1", "serie_registrada": True, "exercicio_id": "ex-1"})
    apagados = []
    monkeypatch.setattr(app_module, "_delete", lambda *a: apagados.append(a) or {"ok": True, "data": [], "error": None})
    client.post("/agenda/treino/s1/remover", data={"csrf_token": token})
    assert apagados == []


def test_remover_de_aluno_alheio_ou_sem_csrf_nao_apaga(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    apagados = []
    monkeypatch.setattr(app_module, "_delete", lambda *a: apagados.append(a) or {"ok": True, "data": [], "error": None})
    monkeypatch.setattr(app_module, "_owned_execucao_or_none", lambda execucao_id: None)
    client.post("/agenda/treino/e1/remover", data={"csrf_token": token})
    monkeypatch.setattr(app_module, "_owned_execucao_or_none", lambda execucao_id: dict(CONCLUIDO))
    client.post("/agenda/treino/e1/remover", data={})
    assert apagados == []


def test_checkin_pela_tela_de_treinos_aceita_tempo(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 10, 28, 10, 0))
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda aluno_id: {"id": "a1"})
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [{"id": "t1", "nome": "A", "aluno_nome": "Ana"}])
    monkeypatch.setattr(app_module, "_current_personal_id", lambda: "p1")
    inserts = []
    monkeypatch.setattr(app_module, "_insert_execucao_defensivo",
                        lambda payload: inserts.append(dict(payload)) or {"ok": True, "data": [payload], "error": None})
    client.post("/treinos/t1/checkin", data={"csrf_token": token, "aluno_id": "a1", "minutos": "50"})
    assert inserts[0]["duracao_segundos"] == 3000
    assert inserts[0]["iniciado_em"] == "2026-10-28T09:10:00"
    assert inserts[0]["concluido_em"] == "2026-10-28T10:00:00"


def _checkin_treinos(monkeypatch, agora):
    monkeypatch.setattr(app_module, "_agora_local", lambda: agora)
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda aluno_id: {"id": "a1", "nome": "Ana"})
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [{"id": "t1", "nome": "A", "aluno_nome": "Ana"}])
    monkeypatch.setattr(app_module, "_current_personal_id", lambda: "p1")
    inserts = []
    monkeypatch.setattr(app_module, "_insert_execucao_defensivo",
                        lambda payload: inserts.append(dict(payload)) or {"ok": True, "data": [payload], "error": None})
    return inserts


def test_checkin_pela_tela_de_treinos_em_dia_anterior(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    inserts = _checkin_treinos(monkeypatch, datetime(2026, 10, 28, 10, 0))
    client.post("/treinos/t1/checkin", data={
        "csrf_token": token, "aluno_id": "a1", "data": "2026-10-26", "hora": "07:30", "minutos": "45",
    })
    assert inserts[0]["concluido_em"] == "2026-10-26T07:30:00"
    assert inserts[0]["iniciado_em"] == "2026-10-26T06:45:00"
    assert inserts[0]["duracao_segundos"] == 2700
    assert inserts[0]["registrado_por"] == "p1"

    assert inserts[0]["created_at"] == "2026-10-28T10:00:00"


@pytest.mark.parametrize("dados", [
    {"data": "2026-10-29", "hora": "08:00"},
    {"data": "2026-10-28", "hora": "18:00"},
    {"data": "2024-01-01", "hora": "08:00"},
    {"data": "31/02/2026", "hora": "08:00"},
    {"data": "2026-10-27", "hora": "25:00"},
])
def test_checkin_retroativo_invalido_nao_grava(client, monkeypatch, dados):
    token = _sessao(client, "Personal Trainer", "p1")
    inserts = _checkin_treinos(monkeypatch, datetime(2026, 10, 28, 10, 0))
    client.post("/treinos/t1/checkin", data={"csrf_token": token, "aluno_id": "a1", **dados})
    assert inserts == []


def test_agenda_registra_treino_ja_feito_em_outro_dia(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    inserts = _checkin_treinos(monkeypatch, datetime(2026, 10, 28, 10, 0))
    resp = client.post("/agenda/treino/registrar", data={
        "csrf_token": token, "aluno_id": "a1", "treino_id": "t1", "data": "27/10/2026", "hora": "19:15",
    })
    assert resp.status_code == 302
    assert inserts[0]["status"] == "concluido"
    assert inserts[0]["concluido_em"] == "2026-10-27T19:15:00"
    assert inserts[0]["duracao_segundos"] == 0


def test_agenda_registrar_exige_dia_e_treino_do_aluno(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    inserts = _checkin_treinos(monkeypatch, datetime(2026, 10, 28, 10, 0))
    client.post("/agenda/treino/registrar", data={"csrf_token": token, "aluno_id": "a1", "treino_id": "t1", "hora": "08:00"})
    client.post("/agenda/treino/registrar", data={"csrf_token": token, "aluno_id": "a1", "treino_id": "t9", "data": "2026-10-27"})
    client.post("/agenda/treino/registrar", data={"aluno_id": "a1", "treino_id": "t1", "data": "2026-10-27"})
    assert inserts == []


def test_personal_muda_o_dia_do_checkin(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 10, 28, 15, 0))
    updates = _checkin(monkeypatch, dict(CONCLUIDO))
    client.post("/agenda/treino/e1/ajustar", data={"csrf_token": token, "data": "2026-10-27", "hora": "10:00", "minutos": "60"})
    assert updates == [{
        "duracao_segundos": 3600,
        "concluido_em": "2026-10-27T10:00:00",
        "iniciado_em": "2026-10-27T09:00:00",
    }]


def test_mudar_o_dia_para_o_futuro_e_recusado(client, monkeypatch):
    token = _sessao(client, "Personal Trainer", "p1")
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 10, 28, 15, 0))
    updates = _checkin(monkeypatch, dict(CONCLUIDO))
    client.post("/agenda/treino/e1/ajustar", data={"csrf_token": token, "data": "2026-10-29", "hora": "10:00"})
    assert updates == []


def test_checkin_de_ontem_lancado_hoje_aparece_para_corrigir(monkeypatch):
    monkeypatch.setattr(app_module, "_agora_local", lambda: datetime(2026, 10, 28, 15, 0))
    monkeypatch.setattr(app_module, "_students", lambda: [{"id": "a1", "nome": "Ana", "avatar_iniciais": "AN"}])
    monkeypatch.setattr(app_module, "_treinos_visiveis_por_id", lambda: {"t1": {"id": "t1", "nome": "Treino A"}})
    rows = [
        {"id": "ontem-lancado-hoje", "aluno_id": "a1", "treino_id": "t1", "status": "concluido", "serie_registrada": False,
         "concluido_em": "2026-10-27T19:00:00", "created_at": "2026-10-28T14:00:00", "registrado_por": "p1"},
        {"id": "ontem-antigo", "aluno_id": "a1", "treino_id": "t1", "status": "concluido", "serie_registrada": False,
         "concluido_em": "2026-10-27T19:00:00", "created_at": "2026-10-27T19:00:00", "registrado_por": "p1"},
        {"id": "ontem-do-aluno", "aluno_id": "a1", "treino_id": "t1", "status": "concluido", "serie_registrada": False,
         "concluido_em": "2026-10-27T19:00:00", "created_at": "2026-10-28T14:00:00"},
    ]
    monkeypatch.setattr(app_module, "_load_rows", lambda table, filters=None, **kw: rows)
    itens = app_module._recent_concluded_sessions()
    assert [i["id"] for i in itens] == ["ontem-lancado-hoje"]
    assert itens[0]["dia_label"] == "ontem"
    assert itens[0]["data"] == "2026-10-27"
