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


from datetime import datetime

import pytest

import app as app_module


def _execucoes_fake(monkeypatch, rows):

    def _fake_load_rows(table, filters=None, order=None, desc=False):
        selecionadas = rows
        for chave, valor in (filters or {}).items():
            selecionadas = [r for r in selecionadas if str(r.get(chave, "")) == str(valor)]
        return selecionadas

    monkeypatch.setattr(app_module, "_load_rows", _fake_load_rows)


def _congelar_agora(monkeypatch, dt):
    monkeypatch.setattr(app_module, "_agora_local", lambda: dt)


@pytest.mark.parametrize("entrada", [True, "true", "True", "t", "T", "1", "sim", "Sim", "yes", "y", 1, 2, 1.5])
def test_as_bool_verdadeiros(entrada):
    assert app_module._as_bool(entrada) is True


@pytest.mark.parametrize("entrada", [False, None, "", "false", "f", "0", "nao", "qualquer", 0, 0.0])
def test_as_bool_falsos(entrada):
    assert app_module._as_bool(entrada) is False


def test_minutos_numero_puro():
    assert app_module._minutos_para_segundos("45") == 2700


def test_minutos_com_sufixo_min():
    assert app_module._minutos_para_segundos("45 min") == 2700


def test_minutos_formato_mm_ss():
    assert app_module._minutos_para_segundos("1:30") == 90


def test_minutos_vazio_vira_none():
    assert app_module._minutos_para_segundos("") is None
    assert app_module._minutos_para_segundos(None) is None


def test_minutos_negativo_vira_none():
    assert app_module._minutos_para_segundos("-5") is None


def test_minutos_acima_de_24h_vira_none():

    assert app_module._minutos_para_segundos("2000") is None


def test_minutos_com_segundos_extra_em_campo_separado():
    assert app_module._minutos_para_segundos("1", "30") == 90


def test_minutos_texto_invalido_vira_none():
    assert app_module._minutos_para_segundos("abc") is None


def test_minutos_exatamente_24h_e_aceito():

    assert app_module._minutos_para_segundos("1440") == 86400


def test_find_live_pega_a_mais_recente_em_andamento(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 9, 1, 10, 30, 0))
    _execucoes_fake(monkeypatch, [
        {"id": "exc-antiga", "aluno_id": "a1", "treino_id": "t1", "status": "em_andamento", "iniciado_em": "2026-09-01T08:00:00"},
        {"id": "exc-nova", "aluno_id": "a1", "treino_id": "t1", "status": "em_andamento", "iniciado_em": "2026-09-01T10:00:00"},
        {"id": "exc-conc", "aluno_id": "a1", "treino_id": "t1", "status": "concluido", "iniciado_em": "2026-09-01T11:00:00"},
    ])
    row = app_module._find_live_execucao("a1", "t1")
    assert row is not None
    assert row["id"] == "exc-nova"


def test_find_live_ignora_sessao_abandonada(monkeypatch):


    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 10, 0, 0))
    _execucoes_fake(monkeypatch, [
        {"id": "velha", "aluno_id": "a1", "treino_id": "t1", "status": "em_andamento", "iniciado_em": "2026-10-12T20:00:00"},
    ])
    assert app_module._find_live_execucao("a1", "t1") is None


def test_find_live_sem_aberta_retorna_none(monkeypatch):
    _execucoes_fake(monkeypatch, [
        {"id": "exc-conc", "aluno_id": "a1", "treino_id": "t1", "status": "concluido"},
    ])
    assert app_module._find_live_execucao("a1", "t1") is None


def test_find_live_ids_vazios_retorna_none_sem_consultar(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("nao pode consultar o banco com ids vazios")

    monkeypatch.setattr(app_module, "_load_rows", _boom)
    assert app_module._find_live_execucao("", "t1") is None
    assert app_module._find_live_execucao("a1", "") is None


def test_elapsed_calcula_segundos_desde_o_inicio(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 10, 0, 0))
    row = {"iniciado_em": "2026-10-13T09:30:00"}
    assert app_module._elapsed_execucao_ao_vivo(row) == 1800


def test_elapsed_sem_inicio_e_zero(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 10, 0, 0))
    assert app_module._elapsed_execucao_ao_vivo({}) == 0


def test_elapsed_nunca_negativo(monkeypatch):

    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 10, 0, 0))
    row = {"iniciado_em": "2026-10-13T10:05:00"}
    assert app_module._elapsed_execucao_ao_vivo(row) == 0


def test_concluida_recentemente_dentro_da_janela(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 12, 0, 0))
    _execucoes_fake(monkeypatch, [
        {"id": "r1", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": False, "concluido_em": "2026-10-13T11:00:00"},
    ])
    row = app_module._execucao_concluida_recentemente("a1", "t1", horas=6)
    assert row is not None and row["id"] == "r1"


def test_concluida_fora_da_janela_e_ignorada(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 12, 0, 0))
    _execucoes_fake(monkeypatch, [
        {"id": "r1", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": False, "concluido_em": "2026-10-13T01:00:00"},
    ])
    assert app_module._execucao_concluida_recentemente("a1", "t1", horas=6) is None


def test_serie_marcada_nao_conta_como_conclusao_recente(monkeypatch):

    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 12, 0, 0))
    _execucoes_fake(monkeypatch, [
        {"id": "r1", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": True, "concluido_em": "2026-10-13T11:30:00"},
    ])
    assert app_module._execucao_concluida_recentemente("a1", "t1") is None


def test_concluida_recentemente_pega_a_mais_recente(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 12, 0, 0))
    _execucoes_fake(monkeypatch, [
        {"id": "antiga", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": False, "concluido_em": "2026-10-13T09:00:00"},
        {"id": "nova", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": False, "concluido_em": "2026-10-13T11:00:00"},
    ])
    row = app_module._execucao_concluida_recentemente("a1", "t1")
    assert row["id"] == "nova"


def test_abrir_quando_ja_existe_nao_insere(monkeypatch):
    existente = {"id": "exc-aberta", "status": "em_andamento"}
    monkeypatch.setattr(app_module, "_find_live_execucao", lambda a, t: existente)

    def _nao_insere(payload):
        raise AssertionError("nao pode inserir quando ja ha linha em andamento")

    monkeypatch.setattr(app_module, "_insert_execucao_defensivo", _nao_insere)

    result = app_module._abrir_execucao_ao_vivo("a1", "t1")
    assert result["ja_existia"] is True
    assert result["ok"] is True
    assert result["data"] is existente


def test_abrir_quando_nao_existe_insere(monkeypatch):
    monkeypatch.setattr(app_module, "_find_live_execucao", lambda a, t: None)
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 8, 0, 0))
    capturado = {}

    def _fake_insert(payload):
        capturado.update(payload)
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_insert_execucao_defensivo", _fake_insert)

    result = app_module._abrir_execucao_ao_vivo("a1", "t1", registrado_por="personal-1")
    assert result["ja_existia"] is False
    assert result["ok"] is True
    assert capturado["aluno_id"] == "a1"
    assert capturado["treino_id"] == "t1"
    assert capturado["status"] == "em_andamento"
    assert capturado["serie_registrada"] is False
    assert capturado["registrado_por"] == "personal-1"
    assert capturado["iniciado_em"] == "2026-10-13T08:00:00"


def test_abrir_sem_registrado_por_nao_grava_a_coluna(monkeypatch):
    monkeypatch.setattr(app_module, "_find_live_execucao", lambda a, t: None)
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 8, 0, 0))
    capturado = {}

    def _fake_insert(payload):
        capturado.update(payload)
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_insert_execucao_defensivo", _fake_insert)
    app_module._abrir_execucao_ao_vivo("a1", "t1")
    assert "registrado_por" not in capturado


def test_live_sessions_monta_painel_do_personal(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 10, 0, 0))
    monkeypatch.setattr(app_module, "_students", lambda: [
        {"id": "a1", "nome": "Ana", "avatar_iniciais": "AN"},
        {"id": "a2", "nome": "Bia", "avatar_iniciais": "BI"},
    ])
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [
        {"id": "t1", "nome": "Treino A"},
    ])
    _execucoes_fake(monkeypatch, [
        {"id": "e1", "aluno_id": "a1", "treino_id": "t1", "status": "em_andamento", "iniciado_em": "2026-10-13T09:30:00"},
        {"id": "e2", "aluno_id": "a1", "treino_id": "t1", "status": "concluido", "iniciado_em": "2026-10-13T08:00:00"},
        {"id": "e3", "aluno_id": "desconhecido", "treino_id": "t1", "status": "em_andamento", "iniciado_em": "2026-10-13T09:00:00"},
    ])
    sessoes = app_module._live_training_sessions()
    assert len(sessoes) == 1, "so a linha em_andamento de aluno conhecido entra"
    s = sessoes[0]
    assert s["aluno_nome"] == "Ana"
    assert s["treino_nome"] == "Treino A"
    assert s["elapsed"] == 1800
    assert s["iniciado_hora"] == "09:30"


def test_live_sessions_sem_alunos_retorna_vazio(monkeypatch):
    monkeypatch.setattr(app_module, "_students", lambda: [])

    _execucoes_fake(monkeypatch, [])
    assert app_module._live_training_sessions() == []


def test_recent_concluded_so_pega_concluidos_de_hoje(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 20, 0, 0))
    monkeypatch.setattr(app_module, "_students", lambda: [
        {"id": "a1", "nome": "Ana", "avatar_iniciais": "AN"},
    ])
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [
        {"id": "t1", "nome": "Treino A"},
    ])
    _execucoes_fake(monkeypatch, [
        {"id": "hoje-personal", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": False, "concluido_em": "2026-10-13T18:00:00",
         "duracao_segundos": 2700, "registrado_por": "personal-1"},
        {"id": "hoje-aluno", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": False, "concluido_em": "2026-10-13T07:00:00",
         "duracao_segundos": 1800},
        {"id": "ontem", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": False, "concluido_em": "2026-10-12T18:00:00"},
        {"id": "serie", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": True, "concluido_em": "2026-10-13T17:00:00"},
    ])
    itens = app_module._recent_concluded_sessions()
    ids = {i["id"] for i in itens}
    assert ids == {"hoje-personal", "hoje-aluno"}, "so conclusoes de treino de hoje"
    por_id = {i["id"]: i for i in itens}
    assert por_id["hoje-personal"]["origem"] == "Check-in do personal"
    assert por_id["hoje-aluno"]["origem"] == "Check-in do aluno"
    assert por_id["hoje-personal"]["duracao_minutos"] == 45


def test_aluno_row_by_email_normaliza_e_consulta(monkeypatch):
    chamadas = []

    def _fake_select_first(table, field, value):
        chamadas.append((table, field, value))
        return {"ok": True, "data": {"id": "a1", "email": value}, "error": None}

    monkeypatch.setattr(app_module, "_select_first_by", _fake_select_first)
    row = app_module._aluno_row_by_email("  ALUNO@Exemplo.com ")
    assert row["id"] == "a1"
    assert chamadas == [(app_module.TABLE_ALUNOS, "email", "aluno@exemplo.com")]


def test_aluno_row_by_email_vazio_nao_consulta(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("nao consultar com e-mail vazio")

    monkeypatch.setattr(app_module, "_select_first_by", _boom)
    assert app_module._aluno_row_by_email("") is None
    assert app_module._aluno_row_by_email(None) is None


def test_aluno_row_by_email_sem_resultado_retorna_none(monkeypatch):
    monkeypatch.setattr(
        app_module, "_select_first_by",
        lambda table, field, value: {"ok": True, "data": None, "error": None},
    )
    monkeypatch.setattr(app_module, "_load_rows", lambda table, **k: [])
    assert app_module._aluno_row_by_email("x@y.com") is None


def test_aluno_row_by_email_fallback_case_insensitive(monkeypatch):


    monkeypatch.setattr(
        app_module, "_select_first_by",
        lambda table, field, value: {"ok": True, "data": None, "error": None},
    )
    monkeypatch.setattr(app_module, "_load_rows", lambda table, **k: [
        {"id": "a1", "email": "Fulana@example.org", "acesso_bloqueado": True},
        {"id": "a2", "email": "outro@x.com"},
    ])
    row = app_module._aluno_row_by_email("fulana@example.org")
    assert row is not None and row["id"] == "a1"


def test_students_expoe_acesso_bloqueado_como_bool(monkeypatch):
    monkeypatch.setattr(app_module, "_student_visible_to_current_personal", lambda row: True)
    monkeypatch.setattr(app_module, "_optional_rows", lambda table, **k: [])
    monkeypatch.setattr(app_module, "_load_rows", lambda table, filters=None, order=None, desc=False: [
        {"id": "a1", "nome": "Ana", "acesso_bloqueado": "true"},
        {"id": "a2", "nome": "Bia", "acesso_bloqueado": False},
        {"id": "a3", "nome": "Cida"},
    ])
    por_id = {a["id"]: a for a in app_module._students()}
    assert por_id["a1"]["acesso_bloqueado"] is True
    assert por_id["a2"]["acesso_bloqueado"] is False
    assert por_id["a3"]["acesso_bloqueado"] is False


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


def _sessao_personal(client, personal_id="personal-1"):
    with client.session_transaction() as sess:
        sess["user_id"] = personal_id
        sess["user_email"] = "personal@exemplo.com"
        sess["user_nome"] = "Personal de Teste"
        sess["user_role"] = "Personal Trainer"
        sess["_csrf_token"] = "csrf-de-teste"
    return "csrf-de-teste"


def _sessao_aluno(client, user_id="u-aluno"):
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["user_email"] = "aluno@exemplo.com"
        sess["user_nome"] = "Aluno de Teste"
        sess["user_role"] = "Aluno"
        sess["_csrf_token"] = "csrf-de-teste"
    return "csrf-de-teste"


def test_rota_bloquear_acesso_existe():
    regras = {
        str(r.rule): r.methods
        for r in app_module.app.url_map.iter_rules()
        if str(r.rule) == "/alunos/<aluno_id>/bloquear-acesso"
    }
    assert regras, "falta a rota de bloqueio de acesso do aluno"
    assert "POST" in regras["/alunos/<aluno_id>/bloquear-acesso"]


def test_bloquear_acesso_de_aluno_liberado_passa_a_bloquear(client, monkeypatch):
    token = _sessao_personal(client)
    monkeypatch.setattr(app_module, "_owned_student_or_none",
                        lambda aluno_id: {"id": "a1", "nome": "Ana", "acesso_bloqueado": False})
    capturado = {}

    def _fake_update(table, row_id, payload):
        capturado["table"] = table
        capturado["row_id"] = row_id
        capturado["payload"] = dict(payload)
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_update", _fake_update)

    resp = client.post("/alunos/a1/bloquear-acesso", data={"csrf_token": token})
    assert resp.status_code == 302
    assert capturado["table"] == app_module.TABLE_ALUNOS
    assert capturado["row_id"] == "a1"
    assert capturado["payload"] == {"acesso_bloqueado": True}


def test_desbloquear_acesso_de_aluno_bloqueado(client, monkeypatch):
    token = _sessao_personal(client)
    monkeypatch.setattr(app_module, "_owned_student_or_none",
                        lambda aluno_id: {"id": "a1", "nome": "Ana", "acesso_bloqueado": "true"})
    capturado = {}

    def _fake_update(table, row_id, payload):
        capturado["payload"] = dict(payload)
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_update", _fake_update)
    resp = client.post("/alunos/a1/bloquear-acesso", data={"csrf_token": token})
    assert resp.status_code == 302
    assert capturado["payload"] == {"acesso_bloqueado": False}


def test_bloquear_acesso_de_aluno_de_outro_personal_nao_grava(client, monkeypatch):
    token = _sessao_personal(client)
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda aluno_id: None)
    chamadas = []
    monkeypatch.setattr(app_module, "_update",
                        lambda *a, **k: chamadas.append(a) or {"ok": True, "data": [], "error": None})
    resp = client.post("/alunos/a-de-outro/bloquear-acesso", data={"csrf_token": token})
    assert resp.status_code == 302
    assert chamadas == [], "nao pode mexer no acesso de aluno que nao e seu"


def test_bloquear_acesso_sem_csrf_nao_grava(client, monkeypatch):
    _sessao_personal(client)
    monkeypatch.setattr(app_module, "_owned_student_or_none",
                        lambda aluno_id: {"id": "a1", "nome": "Ana", "acesso_bloqueado": False})
    chamadas = []
    monkeypatch.setattr(app_module, "_update",
                        lambda *a, **k: chamadas.append(a) or {"ok": True, "data": [], "error": None})
    resp = client.post("/alunos/a1/bloquear-acesso", data={})
    assert resp.status_code == 302
    assert chamadas == [], "sem CSRF nao pode gravar"


def test_concluir_atualiza_linha_em_andamento_sem_inserir(client, monkeypatch):
    token = _sessao_aluno(client)
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "a1"})
    monkeypatch.setattr(app_module, "_find_live_execucao",
                        lambda aluno_id, treino_id: {"id": "exc-aberta", "iniciado_em": "2026-10-13T09:00:00"})
    updates = []
    inserts = []
    monkeypatch.setattr(app_module, "_update_execucao_defensivo",
                        lambda row_id, payload: updates.append((row_id, dict(payload))) or {"ok": True, "data": [payload], "error": None})
    monkeypatch.setattr(app_module, "_insert_execucao_defensivo",
                        lambda payload: inserts.append(dict(payload)) or {"ok": True, "data": [payload], "error": None})

    resp = client.post("/aluno/treino/t1/concluir", data={"csrf_token": token})
    assert resp.status_code == 302
    assert len(updates) == 1, "deve atualizar a linha aberta"
    assert updates[0][0] == "exc-aberta"
    assert updates[0][1]["status"] == "concluido"
    assert inserts == [], "nao pode inserir duplicata quando ha linha em andamento"


def test_concluir_quando_personal_ja_fechou_nao_grava(client, monkeypatch):
    token = _sessao_aluno(client)
    with client.session_transaction() as sess:
        sess["execucao_inicio"] = {"t1": "2026-10-13T09:00:00"}
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "a1"})
    monkeypatch.setattr(app_module, "_find_live_execucao", lambda aluno_id, treino_id: None)
    recebido = {}

    def _fake_recente(aluno_id, treino_id, *a, **k):
        recebido.update(k)
        return {"id": "ja-fechado"}

    monkeypatch.setattr(app_module, "_execucao_concluida_recentemente", _fake_recente)
    updates = []
    inserts = []
    monkeypatch.setattr(app_module, "_update_execucao_defensivo",
                        lambda row_id, payload: updates.append(row_id) or {"ok": True, "data": [payload], "error": None})
    monkeypatch.setattr(app_module, "_insert_execucao_defensivo",
                        lambda payload: inserts.append(payload) or {"ok": True, "data": [payload], "error": None})

    resp = client.post("/aluno/treino/t1/concluir", data={"csrf_token": token})
    assert resp.status_code == 302
    assert updates == [] and inserts == [], "dedup: nao grava de novo o que o personal ja fechou"

    assert recebido.get("desde") == datetime(2026, 10, 13, 9, 0, 0)


def test_concluir_sem_linha_aberta_insere_conclusao(client, monkeypatch):
    token = _sessao_aluno(client)
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "a1"})
    monkeypatch.setattr(app_module, "_find_live_execucao", lambda aluno_id, treino_id: None)
    monkeypatch.setattr(app_module, "_execucao_concluida_recentemente", lambda aluno_id, treino_id, *a, **k: None)
    inserts = []
    monkeypatch.setattr(app_module, "_insert_execucao_defensivo",
                        lambda payload: inserts.append(dict(payload)) or {"ok": True, "data": [payload], "error": None})
    monkeypatch.setattr(app_module, "_update_execucao_defensivo",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("nao deveria atualizar")))

    resp = client.post("/aluno/treino/t1/concluir", data={"csrf_token": token})
    assert resp.status_code == 302
    assert len(inserts) == 1
    assert inserts[0]["status"] == "concluido"
    assert inserts[0]["serie_registrada"] is False
    assert inserts[0]["treino_id"] == "t1"
    assert inserts[0]["aluno_id"] == "a1"


def test_concluida_com_desde_ignora_conclusao_anterior_ao_inicio(monkeypatch):


    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 15, 0, 0))
    _execucoes_fake(monkeypatch, [
        {"id": "manha", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": False, "concluido_em": "2026-10-13T10:00:00"},
    ])
    inicio_da_tarde = datetime(2026, 10, 13, 14, 0, 0)
    assert app_module._execucao_concluida_recentemente("a1", "t1", desde=inicio_da_tarde) is None


def test_concluida_com_desde_acha_fechamento_do_personal_desta_sessao(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 15, 0, 0))
    _execucoes_fake(monkeypatch, [
        {"id": "checkout-personal", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
         "serie_registrada": False, "concluido_em": "2026-10-13T14:50:00", "registrado_por": "p1"},
    ])
    row = app_module._execucao_concluida_recentemente("a1", "t1", desde=datetime(2026, 10, 13, 14, 0, 0))
    assert row is not None and row["id"] == "checkout-personal"


def test_ajustar_tempo_de_concluido_mantem_fim_e_recalcula_inicio(client, monkeypatch):
    token = _sessao_personal(client)
    monkeypatch.setattr(app_module, "_owned_execucao_or_none", lambda execucao_id: {
        "id": "c1", "aluno_id": "a1", "status": "concluido",

        "iniciado_em": "2026-10-13T18:00:00", "concluido_em": "2026-10-13T18:00:00",
    })
    gravado = {}
    monkeypatch.setattr(app_module, "_update_execucao_defensivo",
                        lambda row_id, payload: gravado.update(payload) or {"ok": True, "data": [], "error": None})

    resp = client.post("/agenda/treino/c1/ajustar", data={"csrf_token": token, "minutos": "45"})
    assert resp.status_code == 302
    assert gravado["duracao_segundos"] == 2700
    assert "concluido_em" not in gravado, "o fim do treino nao pode ir para o futuro"
    assert gravado["iniciado_em"] == "2026-10-13T17:15:00"


def test_paineis_da_agenda_leem_os_treinos_uma_vez_so(monkeypatch):
    _congelar_agora(monkeypatch, datetime(2026, 10, 13, 10, 0, 0))
    monkeypatch.setattr(app_module, "_students", lambda: [
        {"id": "a1", "nome": "Ana"}, {"id": "a2", "nome": "Bia"}, {"id": "a3", "nome": "Cida"},
    ])
    chamadas = []

    def _fake_trainings(aluno_id=None):
        chamadas.append(aluno_id)
        return [{"id": "t1", "nome": "Treino A", "aluno_id": "a1"},
                {"id": "t2", "nome": "Treino B", "aluno_id": "a2"},
                {"id": "t3", "nome": "Treino C", "aluno_id": "a3"}]

    monkeypatch.setattr(app_module, "_trainings", _fake_trainings)
    _execucoes_fake(monkeypatch, [
        {"id": "e1", "aluno_id": "a1", "treino_id": "t1", "status": "em_andamento", "iniciado_em": "2026-10-13T09:40:00"},
        {"id": "e2", "aluno_id": "a2", "treino_id": "t2", "status": "em_andamento", "iniciado_em": "2026-10-13T09:50:00"},
        {"id": "e3", "aluno_id": "a3", "treino_id": "t3", "status": "em_andamento", "iniciado_em": "2026-10-13T09:55:00"},
    ])
    sessoes = app_module._live_training_sessions()
    assert {s["treino_nome"] for s in sessoes} == {"Treino A", "Treino B", "Treino C"}
    assert chamadas == [None], "uma leitura de treinos para o painel inteiro, nao uma por aluno"
