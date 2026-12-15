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
        assert table == app_module.TABLE_EXECUCOES
        selecionadas = rows
        for chave, valor in (filters or {}).items():
            selecionadas = [row for row in selecionadas if str(row.get(chave, "")) == str(valor)]
        return selecionadas

    monkeypatch.setattr(app_module, "_load_rows", _fake_load_rows)


def test_series_marcadas_antes_da_conclusao_nao_voltam_marcadas(monkeypatch):

    _execucoes_fake(monkeypatch, [
        {"aluno_id": "a1", "treino_id": "t1", "exercicio_id": "ex-1", "serie_registrada": True, "created_at": "2026-09-01T10:00:00"},
        {"aluno_id": "a1", "treino_id": "t1", "exercicio_id": "ex-2", "serie_registrada": True, "created_at": "2026-09-01T10:20:00"},
        {"aluno_id": "a1", "treino_id": "t1", "status": "concluido", "serie_registrada": False, "concluido_em": "2026-09-01T10:40:00", "created_at": "2026-09-01T10:40:00"},
    ])
    assert app_module._exercicios_concluidos("a1", "t1") == set(), (
        "depois de concluir o treino as series tem que ficar em branco"
    )


def test_series_da_rodada_atual_continuam_marcadas(monkeypatch):

    _execucoes_fake(monkeypatch, [
        {"aluno_id": "a1", "treino_id": "t1", "exercicio_id": "ex-1", "serie_registrada": True, "created_at": "2026-09-01T10:00:00"},
        {"aluno_id": "a1", "treino_id": "t1", "status": "concluido", "serie_registrada": False, "concluido_em": "2026-09-01T10:40:00", "created_at": "2026-09-01T10:40:00"},
        {"aluno_id": "a1", "treino_id": "t1", "exercicio_id": "ex-2", "serie_registrada": True, "created_at": "2026-09-02T08:10:00"},
    ])
    assert app_module._exercicios_concluidos("a1", "t1") == {"ex-2"}


def test_sem_conclusao_as_marcacoes_seguem_valendo(monkeypatch):

    _execucoes_fake(monkeypatch, [
        {"aluno_id": "a1", "treino_id": "t1", "exercicio_id": "ex-1", "serie_registrada": True, "created_at": "2026-09-02T08:00:00"},
        {"aluno_id": "a1", "treino_id": "t1", "exercicio_id": "ex-2", "serie_registrada": True, "created_at": "2026-09-02T08:05:00"},
    ])
    assert app_module._exercicios_concluidos("a1", "t1") == {"ex-1", "ex-2"}


def test_serie_marcada_nao_conta_como_treino_concluido():
\
\
\
\

    serie = {"status": "concluido", "serie_registrada": True, "exercicio_id": "ex-1"}
    conclusao = {"status": "concluido", "serie_registrada": False}
    assert app_module._e_conclusao_de_treino(serie) is False
    assert app_module._e_conclusao_de_treino(conclusao) is True


def test_aluno_altera_carga_preservando_o_resto_da_linha():
    raw = "Supino reto - 4x12 :: 20kg :: 60s :: segunda\nRemada - 3x15 :: 30kg :: 45s"
    alterado = app_module._definir_carga_exercicio(raw, "ex-1", "25kg")
    assert alterado["carga"] == "25kg"
    assert alterado["linhas"][0] == "Supino reto - 4x12 :: 25kg :: 60s :: segunda"
    assert alterado["linhas"][1] == "Remada - 3x15 :: 30kg :: 45s", "o outro exercicio nao pode ser tocado"


def test_carga_alterada_e_a_mesma_que_o_personal_le():

    raw = "Supino reto - 4x12 :: 20kg :: 60s"
    alterado = app_module._definir_carga_exercicio(raw, "ex-1", "32,5 kg")
    exercicios = app_module._parse_exercises("\n".join(alterado["linhas"]))
    assert exercicios[0]["carga"] == "32,5 kg"
    assert exercicios[0]["nome"] == "Supino reto"
    assert exercicios[0]["prescricao"] == "4x12"
    assert exercicios[0]["descanso"] == "60s"


def test_carga_em_exercicio_que_ainda_nao_tinha_carga():
    raw = "Agachamento - 3x10"
    alterado = app_module._definir_carga_exercicio(raw, "ex-1", "40kg")
    assert alterado["linhas"][0] == "Agachamento - 3x10 :: 40kg"
    assert app_module._parse_exercises(alterado["linhas"][0])[0]["carga"] == "40kg"


def test_limpar_a_carga_nao_deixa_separador_sobrando():
    raw = "Agachamento - 3x10 :: 40kg"
    alterado = app_module._definir_carga_exercicio(raw, "ex-1", "")
    assert alterado["linhas"][0] == "Agachamento - 3x10"


def test_limpar_carga_preserva_descanso_e_dias():
    raw = "Agachamento - 3x10 :: 40kg :: 60s :: segunda"
    alterado = app_module._definir_carga_exercicio(raw, "ex-1", "")
    assert alterado["linhas"][0] == "Agachamento - 3x10 ::  :: 60s :: segunda"
    parsed = app_module._parse_exercises(alterado["linhas"][0])[0]
    assert parsed["carga"] == ""
    assert parsed["descanso"] == "60s"
    assert parsed["dias_semana"] == ["segunda"]


@pytest.mark.parametrize("entrada", ["20kg :: 999", "20kg; Exercicio fantasma", "20kg | Outro", "20kg\nOutro"])
def test_aluno_nao_injeta_exercicio_pela_carga(entrada):

    raw = "Supino - 4x12 :: 20kg"
    alterado = app_module._definir_carga_exercicio(raw, "ex-1", entrada)
    assert len(alterado["linhas"]) == 1
    assert len(app_module._parse_exercises("\n".join(alterado["linhas"]))) == 1


def test_reenviar_a_mesma_carga_e_idempotente():
\
\
\
\
\

    raw = "Supino reto - 4x12 :: 20kg :: 60s :: segunda"
    primeira = app_module._definir_carga_exercicio(raw, "ex-1", "27,5kg")
    segunda = app_module._definir_carga_exercicio(
        "\n".join(primeira["linhas"]), "ex-1", "27,5kg"
    )
    assert segunda["linhas"] == primeira["linhas"]
    assert segunda["carga"] == "27,5kg"
    assert primeira["linhas"][0] == "Supino reto - 4x12 :: 27,5kg :: 60s :: segunda"


def test_carga_de_exercicio_inexistente_e_recusada():
    raw = "Supino - 4x12"
    assert app_module._definir_carga_exercicio(raw, "ex-9", "20kg") is None
    assert app_module._definir_carga_exercicio(raw, "", "20kg") is None
    assert app_module._definir_carga_exercicio(raw, "../etc", "20kg") is None


def test_treino_legado_em_dicionario_nao_e_reescrito():

    raw = [{"nome": "Supino", "carga": "20kg"}]
    assert app_module._definir_carga_exercicio(raw, "ex-1", "25kg") is None


def test_id_do_exercicio_bate_com_a_posicao_na_lista():

    raw = "A - 1x1\nB - 2x2\nC - 3x3"
    exercicios = app_module._parse_exercises(raw)
    assert [ex["id"] for ex in exercicios] == ["ex-1", "ex-2", "ex-3"]
    alterado = app_module._definir_carga_exercicio(raw, "ex-3", "10kg")
    assert alterado["linhas"][2] == "C - 3x3 :: 10kg"
    assert alterado["linhas"][0] == "A - 1x1"


def test_rota_de_checkin_do_personal_existe():
    regras = {
        str(regra.rule): regra.methods
        for regra in app_module.app.url_map.iter_rules()
        if str(regra.rule) == "/treinos/<treino_id>/checkin"
    }
    assert regras, "o personal precisa de uma rota para registrar o check-in do treino"
    assert "POST" in regras["/treinos/<treino_id>/checkin"]


def test_rota_de_carga_do_aluno_existe():
    regras = {
        str(regra.rule): regra.methods
        for regra in app_module.app.url_map.iter_rules()
        if str(regra.rule) == "/aluno/treino/<treino_id>/carga"
    }
    assert regras, "o aluno precisa de uma rota para alterar a propria carga"
    assert "POST" in regras["/aluno/treino/<treino_id>/carga"]


def test_historico_credita_o_checkin_a_quem_registrou(monkeypatch):
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [{"id": "t1", "nome": "Treino A"}])
    monkeypatch.setattr(app_module, "_schedule_rows", lambda: [])
    monkeypatch.setattr(app_module, "_load_rows", lambda table, filters=None, order=None, desc=False: [
        {
            "aluno_id": "a1", "treino_id": "t1", "status": "concluido", "serie_registrada": False,
            "concluido_em": "2026-09-01T10:40:00", "created_at": "2026-09-01T10:40:00",
            "registrado_por": "personal-1",
        },
        {
            "aluno_id": "a1", "treino_id": "t1", "status": "concluido", "serie_registrada": False,
            "concluido_em": "2026-09-02T09:00:00", "created_at": "2026-09-02T09:00:00",
            "iniciado_em": "2026-09-02T08:00:00", "duracao_segundos": 3600,
        },
    ])

    historico = app_module._treino_history("a1")
    por_origem = {item["origem_slug"]: item for item in historico}
    assert por_origem["personal"]["origem"] == "Check-in do personal"
    assert por_origem["personal"]["duracao_medida"] is False, (
        "check-in do personal nao passa pelo cronometro do aluno"
    )
    assert por_origem["aluno"]["origem"] == "Check-in do aluno"
    assert por_origem["aluno"]["duracao_medida"] is True


def test_serie_marcada_nao_entra_no_historico(monkeypatch):
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [{"id": "t1", "nome": "Treino A"}])
    monkeypatch.setattr(app_module, "_schedule_rows", lambda: [])
    monkeypatch.setattr(app_module, "_load_rows", lambda table, filters=None, order=None, desc=False: [
        {"aluno_id": "a1", "treino_id": "t1", "exercicio_id": "ex-1", "serie_registrada": True, "status": "concluido", "created_at": "2026-09-01T10:00:00"},
    ])
    assert app_module._treino_history("a1") == [], (
        "uma serie marcada nao e um treino concluido"
    )


def test_registrado_por_e_derrubada_quando_a_coluna_nao_existe(monkeypatch):

    tentativas = []

    def _fake_insert(table, payload):
        tentativas.append(dict(payload))
        if "registrado_por" in payload:
            return {"ok": False, "data": None, "error": "Could not find the 'registrado_por' column of 'tb_execucao_treino' in the schema cache"}
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_insert", _fake_insert)
    agora = datetime(2026, 9, 2, 10, 0, 0)
    result = app_module._insert_execucao_defensivo({
        "aluno_id": "a1",
        "treino_id": "t1",
        "status": "concluido",
        "serie_registrada": False,
        "registrado_por": "personal-1",
        "created_at": agora.isoformat(),
    })
    assert result["ok"], "sem a coluna, o check-in ainda precisa ser gravado"
    assert "registrado_por" not in tentativas[-1]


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


def _capturar_insert(monkeypatch):

    gravados = []

    def _fake_insert(table, payload):
        gravados.append({"table": table, "payload": dict(payload)})
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_insert", _fake_insert)
    return gravados


def test_checkin_do_personal_grava_conclusao_com_autor(client, monkeypatch):
    token = _sessao_personal(client)
    gravados = _capturar_insert(monkeypatch)
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda aluno_id: {"id": "al-1", "nome": "Aluno Teste"})
    monkeypatch.setattr(
        app_module, "_trainings",
        lambda aluno_id=None: [{"id": "t1", "nome": "Treino A", "aluno_nome": "Aluno Teste"}],
    )

    resposta = client.post("/treinos/t1/checkin", data={"aluno_id": "al-1", "csrf_token": token})

    assert resposta.status_code == 302
    assert len(gravados) == 1, "o check-in do personal precisa gravar exatamente uma linha"
    payload = gravados[0]["payload"]
    assert gravados[0]["table"] == app_module.TABLE_EXECUCOES
    assert payload["aluno_id"] == "al-1"
    assert payload["treino_id"] == "t1"
    assert payload["status"] == "concluido"
    assert payload["serie_registrada"] is False, "conclusao de treino nao e' marcacao de serie"
    assert payload["registrado_por"] == "personal-1", (
        "sem isso o historico credita ao aluno um check-in lancado pelo personal"
    )


def test_personal_nao_da_checkin_em_aluno_de_outro_personal(client, monkeypatch):

    token = _sessao_personal(client)
    gravados = _capturar_insert(monkeypatch)

    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda aluno_id: None)

    resposta = client.post("/treinos/t1/checkin", data={"aluno_id": "al-de-outro", "csrf_token": token})

    assert resposta.status_code == 302
    assert gravados == [], "nao pode gravar check-in para aluno que nao e' seu"


def test_checkin_recusa_treino_que_nao_e_do_aluno(client, monkeypatch):

    token = _sessao_personal(client)
    gravados = _capturar_insert(monkeypatch)
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda aluno_id: {"id": "al-1", "nome": "Aluno Teste"})
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [{"id": "outro-treino", "nome": "Treino B"}])

    resposta = client.post("/treinos/t1/checkin", data={"aluno_id": "al-1", "csrf_token": token})

    assert resposta.status_code == 302
    assert gravados == []


def test_checkin_sem_csrf_nao_grava(client, monkeypatch):
    _sessao_personal(client)
    gravados = _capturar_insert(monkeypatch)
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda aluno_id: {"id": "al-1"})
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [{"id": "t1", "nome": "Treino A"}])

    resposta = client.post("/treinos/t1/checkin", data={"aluno_id": "al-1"})

    assert resposta.status_code == 302
    assert gravados == [], "requisicao sem token CSRF nao pode gravar"


def test_aluno_nao_usa_a_rota_de_checkin_do_personal(client, monkeypatch):

    gravados = _capturar_insert(monkeypatch)
    with client.session_transaction() as sess:
        sess["user_id"] = "user-aluno"
        sess["user_email"] = "aluno@exemplo.com"
        sess["user_role"] = "Aluno"
        sess["_csrf_token"] = "csrf-de-teste"

    resposta = client.post("/treinos/t1/checkin", data={"aluno_id": "al-1", "csrf_token": "csrf-de-teste"})

    assert resposta.status_code == 302
    assert gravados == []


def test_checkin_exige_login(client, monkeypatch):
    gravados = _capturar_insert(monkeypatch)
    resposta = client.post("/treinos/t1/checkin", data={"aluno_id": "al-1"})
    assert resposta.status_code == 302
    assert "login" in resposta.headers.get("Location", "").lower()
    assert gravados == []


def test_login_por_senha_emite_cookie_com_prazo(client, monkeypatch):
\
\
\
\
\
\

    from werkzeug.security import generate_password_hash

    monkeypatch.setattr(app_module, "_table_has_local_passwords", lambda: True)
    monkeypatch.setattr(
        app_module, "_find_user_by_email",
        lambda email: {
            "ok": True,
            "error": None,
            "data": {
                "id": "p-1",
                "nome": "Personal de Teste",
                "email": email,
                "tipo_conta": "Personal Trainer",
                "senha_hash": generate_password_hash("segredo123"),
                "status_aprovacao": app_module.APPROVAL_STATUS_APPROVED,
            },
        },
    )

    with client.session_transaction() as sess:
        sess["_csrf_token"] = "csrf-de-teste"

    resposta = client.post(
        "/login",
        data={"email": "p@exemplo.com", "senha": "segredo123", "csrf_token": "csrf-de-teste"},
    )

    cookies = [c for c in resposta.headers.getlist("Set-Cookie") if c.startswith("session=")]
    assert cookies, "o login precisa emitir o cookie de sessao"
    assert "Expires=" in cookies[0], (
        "cookie sem Expires nao sobrevive ao navegador matar a aba em segundo plano"
    )


def test_login_nao_depende_mais_da_caixa_manter_conectado(client):

    pagina = client.get("/login")
    corpo = pagina.get_data(as_text=True)
    assert "lembrar-login" not in corpo
    assert "Manter-me conectado" not in corpo


def _sessao_aluno_com_treino(client, monkeypatch, raw="Supino reto - 4x12 :: 20kg :: 60s"):

    tentativas = []

    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "al-1"})
    monkeypatch.setattr(
        app_module, "_student_training_or_none",
        lambda treino_id, aluno: {"id": "t1", "exercicios_raw": raw},
    )
    with client.session_transaction() as sess:
        sess["_csrf_token"] = "csrf-de-teste"
        sess["user_id"] = "u-1"
        sess["user_email"] = "aluno@exemplo.com"
        sess["user_role"] = "Aluno"
    return tentativas


def _erro_coluna_ausente(coluna):
    return str({
        "message": "Could not find the '%s' column of 'tb_treino' in the schema cache" % coluna,
        "code": "PGRST204", "hint": None, "details": None,
    })


def test_carga_nao_envia_updated_at(client, monkeypatch):
\
\
\
\

    tentativas = _sessao_aluno_com_treino(client, monkeypatch)

    def _fake_update(table, row_id, payload):
        tentativas.append(sorted(payload))
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_update", _fake_update)

    resposta = client.post(
        "/aluno/treino/t1/carga",
        data={"csrf_token": "csrf-de-teste", "exercicio_id": "ex-1", "carga": "27,5kg"},
    )

    assert resposta.status_code == 200
    assert tentativas == [["exercicios", "exercicios_raw"]], (
        "nao pode mandar coluna que o banco de producao nao tem"
    )


def test_carga_derruba_a_coluna_que_o_banco_recusou(client, monkeypatch):

    tentativas = _sessao_aluno_com_treino(client, monkeypatch)

    def _fake_update(table, row_id, payload):
        tentativas.append(sorted(payload))
        if "exercicios" in payload:
            return {"ok": False, "data": None, "error": _erro_coluna_ausente("exercicios")}
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_update", _fake_update)

    resposta = client.post(
        "/aluno/treino/t1/carga",
        data={"csrf_token": "csrf-de-teste", "exercicio_id": "ex-1", "carga": "27,5kg"},
    )

    assert resposta.status_code == 200
    assert tentativas[-1] == ["exercicios_raw"]


def test_carga_derruba_exercicios_raw_sem_confundir_com_exercicios(client, monkeypatch):
\
\
\
\

    tentativas = _sessao_aluno_com_treino(client, monkeypatch)

    def _fake_update(table, row_id, payload):
        tentativas.append(sorted(payload))
        if "exercicios_raw" in payload:
            return {"ok": False, "data": None, "error": _erro_coluna_ausente("exercicios_raw")}
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_update", _fake_update)

    resposta = client.post(
        "/aluno/treino/t1/carga",
        data={"csrf_token": "csrf-de-teste", "exercicio_id": "ex-1", "carga": "27,5kg"},
    )

    assert resposta.status_code == 200
    assert tentativas[-1] == ["exercicios"], "derrubou a coluna errada"


def test_carga_falha_de_forma_limpa_quando_nada_pode_ser_gravado(client, monkeypatch):

    tentativas = _sessao_aluno_com_treino(client, monkeypatch)

    def _fake_update(table, row_id, payload):
        tentativas.append(sorted(payload))
        return {"ok": False, "data": None, "error": _erro_coluna_ausente("exercicios_raw")}

    monkeypatch.setattr(app_module, "_update", _fake_update)

    resposta = client.post(
        "/aluno/treino/t1/carga",
        data={"csrf_token": "csrf-de-teste", "exercicio_id": "ex-1", "carga": "27,5kg"},
    )

    assert resposta.status_code == 400
    assert len(tentativas) <= 3, "nao pode ficar tentando indefinidamente"
