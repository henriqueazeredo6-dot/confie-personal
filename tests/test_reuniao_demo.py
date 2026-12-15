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
\


from datetime import timedelta

import re

import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


ALUNO = {"id": "a1", "nome": "Ana Teste", "email": "ana@x", "plano_id": "pl1"}


def _login_aluno(client):
    with client.session_transaction() as sess:
        sess["user_email"] = "ana@x"
        sess["user_role"] = "Aluno"
        sess["user_id"] = "aluno-1"
        sess["user_nome"] = "Ana"
        sess["_csrf_token"] = "test-token"


def test_cronometro_conta_pelo_relogio_e_nao_por_ticks(client):
\
\
\
\

    _login_aluno(client)
    with app_module.app.test_request_context("/"):
        inicio = app_module._agora_local() - timedelta(minutes=12)
        app_module.session["execucao_inicio"] = {"t1": inicio.isoformat()}
        app_module._training_timer_write("t1", 0, inicio.isoformat())

        estado = app_module._training_timer_state("t1")

    assert estado["rodando"] is True
    assert 715 <= estado["elapsed"] <= 725


def test_pausar_congela_o_tempo_e_retomar_volta_a_correr(client):
    _login_aluno(client)
    with app_module.app.test_request_context("/"):
        inicio = app_module._agora_local() - timedelta(seconds=300)
        app_module.session["execucao_inicio"] = {"t1": inicio.isoformat()}
        app_module._training_timer_write("t1", 0, inicio.isoformat())


        parcial = app_module._training_timer_state("t1")["elapsed"]
        app_module._training_timer_write("t1", parcial, "")

        pausado = app_module._training_timer_state("t1")
        assert pausado["rodando"] is False
        assert pausado["elapsed"] == parcial


        assert app_module._training_timer_state("t1")["elapsed"] == parcial


        app_module._training_timer_write("t1", parcial, app_module._agora_local().isoformat())
        retomado = app_module._training_timer_state("t1")

    assert retomado["rodando"] is True
    assert retomado["elapsed"] >= parcial


def test_treino_iniciado_antes_da_pausa_existir_continua_contando(client):

    _login_aluno(client)
    with app_module.app.test_request_context("/"):
        inicio = app_module._agora_local() - timedelta(seconds=90)
        app_module.session["execucao_inicio"] = {"t1": inicio.isoformat()}
        app_module.session.pop("execucao_cronometro", None)
        estado = app_module._training_timer_state("t1")

    assert estado["iniciado"] is True
    assert estado["rodando"] is True
    assert estado["elapsed"] >= 89


def test_cronometro_de_treino_nao_iniciado_e_zero(client):
    _login_aluno(client)
    with app_module.app.test_request_context("/"):
        estado = app_module._training_timer_state("t-inexistente")

    assert estado == {"iniciado": False, "rodando": False, "elapsed": 0, "acumulado": 0}


def test_rota_de_pausa_exige_treino_iniciado(client):
    _login_aluno(client)
    resposta = client.post(
        "/aluno/treino/t1/cronometro",
        data={"csrf_token": "test-token", "acao": "pausar"},
    )
    assert resposta.status_code == 400
    assert resposta.get_json()["erro"] == "Treino nao iniciado."


def test_rota_de_pausa_e_retomada_atualiza_a_sessao(client, monkeypatch):
    _login_aluno(client)


    inicio_iso = (app_module._agora_local() - timedelta(seconds=120)).isoformat()
    with client.session_transaction() as sess:
        sess["execucao_inicio"] = {"t1": inicio_iso}
        sess["execucao_cronometro"] = {"t1": {"acumulado": 0, "retomado_em": inicio_iso}}

    resposta = client.post(
        "/aluno/treino/t1/cronometro",
        data={"csrf_token": "test-token", "acao": "pausar"},
    )
    assert resposta.status_code == 200
    assert resposta.get_json()["rodando"] is False
    assert resposta.get_json()["elapsed"] >= 119

    resposta = client.post(
        "/aluno/treino/t1/cronometro",
        data={"csrf_token": "test-token", "acao": "retomar"},
    )
    assert resposta.status_code == 200
    assert resposta.get_json()["rodando"] is True


def test_acao_desconhecida_nao_mexe_no_cronometro(client):
    _login_aluno(client)
    antes = {"acumulado": 42, "retomado_em": ""}
    with client.session_transaction() as sess:
        sess["execucao_inicio"] = {"t1": app_module._agora_local().isoformat()}
        sess["execucao_cronometro"] = {"t1": dict(antes)}

    resposta = client.post(
        "/aluno/treino/t1/cronometro",
        data={"csrf_token": "test-token", "acao": "zerar"},
    )
    assert resposta.status_code == 400
    assert resposta.get_json()["erro"] == "Acao invalida."
    with client.session_transaction() as sess:
        assert sess["execucao_cronometro"]["t1"] == antes


def test_historico_do_aluno_traz_hora_e_duracao(monkeypatch):

    execucao = {
        "id": "e1",
        "aluno_id": "a1",
        "treino_id": "t1",
        "status": "concluido",
        "iniciado_em": "2026-08-20T07:00:00",
        "concluido_em": "2026-08-20T08:05:00",
        "duracao_segundos": 3900,
    }
    with app_module.app.test_request_context("/treinos"):
        monkeypatch.setattr(app_module, "_students", lambda: [ALUNO])
        monkeypatch.setattr(app_module, "_trainings", lambda *a, **k: [{"id": "t1", "nome": "Treino A"}])
        monkeypatch.setattr(
            app_module,
            "_load_rows",
            lambda table, **kw: [execucao] if table == app_module.TABLE_EXECUCOES else [],
        )
        monkeypatch.setattr(app_module, "_schedule_rows", lambda: [])
        historico = app_module._treino_history("a1")

    assert historico[0]["hora"] == "07:00"
    assert historico[0]["duracao"] == "1h05min"


def test_checkin_do_personal_mostra_a_duracao_da_aula(monkeypatch):

    aula = {
        "id": "ag1",
        "aluno_id": "a1",
        "status_slug": "concluido",
        "titulo": "Aula",
        "inicio_iso": "2026-08-20T09:00:00",
        "termino_iso": "2026-08-20T10:00:00",
        "data": "20/08/2026",
        "inicio": "09:00",
    }
    with app_module.app.test_request_context("/treinos"):
        monkeypatch.setattr(app_module, "_students", lambda: [ALUNO])
        monkeypatch.setattr(app_module, "_trainings", lambda *a, **k: [])
        monkeypatch.setattr(app_module, "_load_rows", lambda table, **kw: [])
        monkeypatch.setattr(app_module, "_schedule_rows", lambda: [aula])
        historico = app_module._treino_history("a1")

    assert historico[0]["duracao"] == "1h00min"


ORDEM_COLETA = ["tricipital", "subscapular", "suprailiaca", "abdominal", "peitoral", "coxa", "perna"]


def test_dobras_seguem_a_ordem_de_coleta_da_reuniao():
    assert list(app_module.DOBRAS_TODAS) == ORDEM_COLETA


def test_formulario_de_avaliacao_segue_a_ordem_de_coleta():

    from pathlib import Path

    html = (Path(app_module.__file__).resolve().parent / "templates" / "avaliacoes.html").read_text(encoding="utf-8")
    for prefixo in ("", "e_"):
        posicoes = [html.index(f'id="{prefixo}{campo}"') for campo in ORDEM_COLETA]
        assert posicoes == sorted(posicoes), f"ordem das dobras fora do combinado no form '{prefixo}'"


def test_nova_avaliacao_ja_vem_com_o_aluno_selecionado(monkeypatch, client):

    with client.session_transaction() as sess:
        sess["user_email"] = "personal@teste.com"
        sess["user_role"] = "Personal Trainer"
        sess["user_id"] = "personal-1"
        sess["user_nome"] = "Personal Teste"
        sess["_csrf_token"] = "test-token"

    monkeypatch.setattr(app_module, "_students", lambda: [ALUNO])
    monkeypatch.setattr(app_module, "_load_rows", lambda table, **kw: [])
    monkeypatch.setattr(
        app_module, "_google_assessment_photos_context", lambda aluno: {"ready": False}
    )

    html = client.get("/avaliacoes?aluno_id=a1").get_data(as_text=True)


    assert len(re.findall(r'<option value="a1"[^>]*\sselected>', html)) == 3


def test_dashboard_nao_mostra_mais_o_total_financeiro():
    from pathlib import Path

    html = (Path(app_module.__file__).resolve().parent / "templates" / "dashboard.html").read_text(encoding="utf-8")
    assert "total_receita" not in html
    assert "Receita" not in html


def test_financeiro_mostra_o_total_recebido():
    from pathlib import Path

    html = (Path(app_module.__file__).resolve().parent / "templates" / "financeiro.html").read_text(encoding="utf-8")
    assert "receita_total" in html


def test_relatorio_automatico_conta_os_treinos_do_ano(monkeypatch):

    from datetime import datetime

    hoje = app_module._hoje_local()
    historico = [
        {"data_dt": datetime(hoje.year, 3, 10, 7, 0), "titulo": "Treino A"},
        {"data_dt": datetime(hoje.year, 3, 17, 7, 0), "titulo": "Treino A"},
        {"data_dt": datetime(hoje.year, 5, 2, 7, 0), "titulo": "Treino B"},
        {"data_dt": datetime(hoje.year - 1, 3, 2, 7, 0), "titulo": "Ano passado"},
        {"data_dt": None, "titulo": "Sem data"},
    ]
    with app_module.app.test_request_context("/relatorio"):
        monkeypatch.setattr(app_module, "_treino_history", lambda aluno_id=None: historico)
        monkeypatch.setattr(app_module, "_select_first_by", lambda *a, **k: {"ok": True, "data": {}})
        monkeypatch.setattr(app_module, "_select", lambda *a, **k: {"ok": True, "data": []})
        dados = app_module._coletar_dados_auto(ALUNO, "Marco a Maio")

    assert dados["treinos_por_mes"]["Março"] == 2
    assert dados["treinos_por_mes"]["Maio"] == 1
    assert dados["treinos_por_mes"]["Janeiro"] == 0
    assert dados["treinos_ano"] == hoje.year


def test_pdf_do_relatorio_aguenta_marcacao_quebrada_no_texto_livre():
\
\
\
\
\

    dados = {
        "aluno_nome": "Ana & Cia",
        "periodo": "Jan a Jun",
        "objetivo_inicial": "carga > 80kg </b> e <3 series",
        "status_objetivos": "em progresso",
        "sumario": "Series & repeticoes ajustadas; carga < 100kg",
        "exames_periodo": "Fev e Jun",
        "gordura": "28% -> 24%",
        "massa_magra": "+2,3 kg",
        "metabolismo": "estavel",
        "saude_geral": "boa",
        "treinos_por_mes": {"Janeiro": 8, "Fevereiro": 10},
        "pontos_fortes": "consistencia & foco",
        "meses_destaque": "Marco",
        "atencao": "joelho <esquerdo> <b>sem fechar",
        "comentarios": "linha 1\nlinha 2",
        "conclusao": "evoluiu",
        "rec1": "manter frequencia & descanso",
        "rec2": "", "rec3": "", "rec4": "",
    }
    pdf = app_module._gerar_pdf_relatorio(dados)
    assert pdf.startswith(b"%PDF")


def test_media_mensal_usa_os_meses_do_periodo_e_nao_doze():

    meio_ano = {"Janeiro": 7, "Fevereiro": 7, "Março": 6, "Abril": 7, "Maio": 7, "Junho": 6}
    assert app_module._media_mensal_treinos(meio_ano) == "6,7"


def test_media_mensal_conta_os_meses_zerados_do_meio():

    com_buraco = {"Janeiro": 8, "Fevereiro": 0, "Março": 8, "Abril": 8}
    assert app_module._media_mensal_treinos(com_buraco) == "6,0"


def test_media_mensal_sem_treino_nenhum():
    assert app_module._media_mensal_treinos({mes: 0 for mes in app_module.MESES_RELATORIO}) == "—"


def test_relatorio_manual_nao_estoura_com_mes_invalido(monkeypatch, client):
    with client.session_transaction() as sess:
        sess["user_email"] = "personal@teste.com"
        sess["user_role"] = "Personal Trainer"
        sess["user_id"] = "personal-1"
        sess["user_nome"] = "Personal Teste"
        sess["_csrf_token"] = "test-token"

    monkeypatch.setattr(app_module, "_students", lambda: [ALUNO])
    monkeypatch.setattr(app_module, "_enviar_pdf_para_drive", lambda *a, **k: False)

    resposta = client.post(
        "/relatorio/manual",
        data={"csrf_token": "test-token", "aluno_id": "a1", "periodo": "Jan", "mes_1": "oito", "mes_2": "3,5"},
    )

    assert resposta.status_code == 200
    assert resposta.data.startswith(b"%PDF")


def test_troca_do_texto_do_lembrete_persiste(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "LEMBRETE_TEMPLATES_FILE", tmp_path / "lembretes.json")

    assert app_module._save_lembrete_templates(
        "Aula {nome}", "Oi {nome}, mensalidade de {valor} vence {vencimento}", ""
    )
    assert app_module._load_lembrete_templates()["mensalidade"] == (
        "Oi {nome}, mensalidade de {valor} vence {vencimento}"
    )


    app_module._save_lembrete_templates(
        app_module.LEMBRETE_MSG_AULA_DEFAULT,
        app_module.LEMBRETE_MSG_MENSALIDADE_DEFAULT,
        app_module.LEMBRETE_MSG_LOGIN_DEFAULT,
    )
    assert app_module._load_lembrete_templates()["mensalidade"] == app_module.LEMBRETE_MSG_MENSALIDADE_DEFAULT


def test_cobranca_do_financeiro_usa_o_texto_configurado(tmp_path, monkeypatch, client):

    with client.session_transaction() as sess:
        sess["user_email"] = "personal@teste.com"
        sess["user_role"] = "Personal Trainer"
        sess["user_id"] = "personal-1"
        sess["user_nome"] = "Personal Teste"
        sess["_csrf_token"] = "test-token"

    monkeypatch.setattr(app_module, "LEMBRETE_TEMPLATES_FILE", tmp_path / "lembretes.json")
    app_module._save_lembrete_templates(
        app_module.LEMBRETE_MSG_AULA_DEFAULT,
        "Fala {nome}! Sua mensalidade de {valor} vence {vencimento}.",
        app_module.LEMBRETE_MSG_LOGIN_DEFAULT,
    )

    gravadas = []
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: ALUNO if i == "a1" else None)
    monkeypatch.setattr(
        app_module,
        "_payment_rows",
        lambda *a, **k: [{"id": "p1", "valor_formatado": "R$ 200,00", "vencimento": "10/09/2026", "plano_resumo": "Mensal"}],
    )
    monkeypatch.setattr(
        app_module, "_insert",
        lambda table, payload: gravadas.append(payload) or {"ok": True, "data": [], "error": None},
    )
    monkeypatch.setattr(app_module, "_notify_new_message_safely", lambda *a, **k: None)

    client.post(
        "/financeiro/pagamentos/p1/mensagem-status",
        data={"csrf_token": "test-token", "aluno_id": "a1", "status_pagamento": "pendente"},
    )

    assert gravadas, "nenhuma mensagem gravada"
    assert gravadas[0]["texto"] == "Fala Ana! Sua mensalidade de R$ 200,00 vence 10/09/2026."


def test_agradecimento_de_pagamento_nao_vira_cobranca(tmp_path, monkeypatch, client):

    with client.session_transaction() as sess:
        sess["user_email"] = "personal@teste.com"
        sess["user_role"] = "Personal Trainer"
        sess["user_id"] = "personal-1"
        sess["user_nome"] = "Personal Teste"
        sess["_csrf_token"] = "test-token"

    monkeypatch.setattr(app_module, "LEMBRETE_TEMPLATES_FILE", tmp_path / "lembretes.json")
    app_module._save_lembrete_templates(
        app_module.LEMBRETE_MSG_AULA_DEFAULT, "Fala {nome}! Mensalidade vence {vencimento}.", ""
    )

    gravadas = []
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: ALUNO if i == "a1" else None)
    monkeypatch.setattr(app_module, "_payment_rows", lambda *a, **k: [{"id": "p1", "valor_formatado": "R$ 200,00"}])
    monkeypatch.setattr(
        app_module, "_insert",
        lambda table, payload: gravadas.append(payload) or {"ok": True, "data": [], "error": None},
    )
    monkeypatch.setattr(app_module, "_notify_new_message_safely", lambda *a, **k: None)

    client.post(
        "/financeiro/pagamentos/p1/mensagem-status",
        data={"csrf_token": "test-token", "aluno_id": "a1", "status_pagamento": "pago"},
    )

    assert "agradecer" in gravadas[0]["texto"]


def test_duracao_gravada_desconta_a_pausa(monkeypatch, client):

    _login_aluno(client)
    inicio = app_module._agora_local() - timedelta(minutes=50)
    with client.session_transaction() as sess:
        sess["execucao_inicio"] = {"t1": inicio.isoformat()}

        sess["execucao_cronometro"] = {"t1": {"acumulado": 600, "retomado_em": ""}}

    gravadas = []
    monkeypatch.setattr(app_module, "_current_student_row", lambda: ALUNO)
    monkeypatch.setattr(
        app_module, "_insert_execucao_defensivo",
        lambda payload: gravadas.append(payload) or {"ok": True, "data": [], "error": None},
    )

    client.post("/aluno/treino/t1/concluir", data={"csrf_token": "test-token"})

    assert gravadas, "nada gravado"
    assert gravadas[0]["duracao_segundos"] == 600


def test_concluir_limpa_o_cronometro_da_sessao(monkeypatch, client):
    _login_aluno(client)
    with client.session_transaction() as sess:
        sess["execucao_inicio"] = {"t1": app_module._agora_local().isoformat()}
        sess["execucao_cronometro"] = {"t1": {"acumulado": 30, "retomado_em": ""}}

    monkeypatch.setattr(app_module, "_current_student_row", lambda: ALUNO)
    monkeypatch.setattr(app_module, "_insert_execucao_defensivo", lambda p: {"ok": True, "data": [], "error": None})

    client.post("/aluno/treino/t1/concluir", data={"csrf_token": "test-token"})

    with client.session_transaction() as sess:
        assert "t1" not in sess.get("execucao_inicio", {})
        assert "t1" not in sess.get("execucao_cronometro", {})


def _treino_de_teste():
    return {"id": "t1", "nome": "Treino A", "exercicios_lista": [{"id": "e1", "nome": "Supino", "series": 3}]}


def _aluno_com_treino(monkeypatch):
    monkeypatch.setattr(app_module, "_current_student_row", lambda: ALUNO)
    monkeypatch.setattr(app_module, "_trainings", lambda *a, **k: [_treino_de_teste()])
    monkeypatch.setattr(app_module, "_load_rows", lambda t, **k: [])
    monkeypatch.setattr(app_module, "_student_context", lambda p: {})


def test_treino_pausado_nao_volta_como_em_andamento(monkeypatch, client):
\
\
\
\
\
\

    _login_aluno(client)
    _aluno_com_treino(monkeypatch)
    with client.session_transaction() as sess:
        sess["execucao_inicio"] = {"t1": app_module._agora_local().isoformat()}
        sess["execucao_cronometro"] = {"t1": {"acumulado": 600, "retomado_em": ""}}

    html = client.get("/aluno/treino/t1/execucao").get_data(as_text=True)

    assert 'data-iniciado="1"' in html
    assert 'data-running="0"' in html

    assert 'id="wk-timer-label">PAUSADO<' in html
    assert 'id="wk-timer-label">EM ANDAMENTO<' not in html
    assert "is-paused" in html.split('id="wk-timer"')[0].split("<button")[-1]
    assert "Retomar cronômetro" in html


def test_treino_rodando_renderiza_em_andamento(monkeypatch, client):

    _login_aluno(client)
    _aluno_com_treino(monkeypatch)
    agora = app_module._agora_local().isoformat()
    with client.session_transaction() as sess:
        sess["execucao_inicio"] = {"t1": agora}
        sess["execucao_cronometro"] = {"t1": {"acumulado": 0, "retomado_em": agora}}

    html = client.get("/aluno/treino/t1/execucao").get_data(as_text=True)

    assert 'data-running="1"' in html
    assert 'id="wk-timer-label">EM ANDAMENTO<' in html
    assert "Pausar cronômetro" in html


def test_iniciar_de_novo_nao_zera_o_treino_em_andamento(monkeypatch, client):

    _login_aluno(client)
    _aluno_com_treino(monkeypatch)
    inicio = (app_module._agora_local() - timedelta(minutes=30)).isoformat()
    with client.session_transaction() as sess:
        sess["execucao_inicio"] = {"t1": inicio}
        sess["execucao_cronometro"] = {"t1": {"acumulado": 1500, "retomado_em": ""}}

    client.post("/aluno/treino/t1/iniciar", data={"csrf_token": "test-token"})

    with client.session_transaction() as sess:
        assert sess["execucao_inicio"]["t1"] == inicio
        assert sess["execucao_cronometro"]["t1"] == {"acumulado": 1500, "retomado_em": ""}


def test_iniciar_um_treino_novo_continua_funcionando(monkeypatch, client):
    _login_aluno(client)
    _aluno_com_treino(monkeypatch)

    client.post("/aluno/treino/t1/iniciar", data={"csrf_token": "test-token"})

    with client.session_transaction() as sess:
        assert sess["execucao_inicio"]["t1"]
        assert sess["execucao_cronometro"]["t1"]["retomado_em"]


def test_cobranca_mantem_o_texto_padrao_de_quem_nao_configurou(tmp_path, monkeypatch, client):
\
\
\
\

    with client.session_transaction() as sess:
        sess.update({"user_email": "p@x", "user_role": "Personal Trainer",
                     "user_id": "p1", "user_nome": "P", "_csrf_token": "test-token"})

    monkeypatch.setattr(app_module, "LEMBRETE_TEMPLATES_FILE", tmp_path / "lembretes.json")

    gravadas = []
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: ALUNO if i == "a1" else None)
    monkeypatch.setattr(
        app_module, "_payment_rows",
        lambda *a, **k: [{"id": "p1", "valor_formatado": "R$ 200,00", "vencimento": "10/09/2026", "plano_resumo": "Mensal"}],
    )
    monkeypatch.setattr(
        app_module, "_insert",
        lambda table, payload: gravadas.append(payload) or {"ok": True, "data": [], "error": None},
    )
    monkeypatch.setattr(app_module, "_notify_new_message_safely", lambda *a, **k: None)

    for status, trecho in (("pendente", "com vencimento em"), ("atrasado", "que venceu em")):
        gravadas.clear()
        client.post(
            "/financeiro/pagamentos/p1/mensagem-status",
            data={"csrf_token": "test-token", "aluno_id": "a1", "status_pagamento": status},
        )
        assert trecho in gravadas[0]["texto"], status
        assert "Mensal" in gravadas[0]["texto"], status
        assert "Olá" in gravadas[0]["texto"], status


def test_marcador_desconhecido_no_texto_nao_vaza_para_o_aluno(tmp_path, monkeypatch, client):

    with client.session_transaction() as sess:
        sess.update({"user_email": "p@x", "user_role": "Personal Trainer",
                     "user_id": "p1", "user_nome": "P", "_csrf_token": "test-token"})

    monkeypatch.setattr(app_module, "LEMBRETE_TEMPLATES_FILE", tmp_path / "lembretes.json")
    app_module._save_lembrete_templates(
        app_module.LEMBRETE_MSG_AULA_DEFAULT,
        "Fala {nome}! {valor} vence {vencimento}. Duvidas? {chave_inexistente}",
        app_module.LEMBRETE_MSG_LOGIN_DEFAULT,
    )

    gravadas = []
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: ALUNO if i == "a1" else None)
    monkeypatch.setattr(
        app_module, "_payment_rows",
        lambda *a, **k: [{"id": "p1", "valor_formatado": "R$ 200,00", "vencimento": "10/09/2026"}],
    )
    monkeypatch.setattr(
        app_module, "_insert",
        lambda table, payload: gravadas.append(payload) or {"ok": True, "data": [], "error": None},
    )
    monkeypatch.setattr(app_module, "_notify_new_message_safely", lambda *a, **k: None)

    client.post(
        "/financeiro/pagamentos/p1/mensagem-status",
        data={"csrf_token": "test-token", "aluno_id": "a1", "status_pagamento": "pendente"},
    )

    texto = gravadas[0]["texto"]
    assert texto.startswith("Fala Ana! R$ 200,00 vence 10/09/2026.")
    assert "{nome}" not in texto and "{valor}" not in texto


def test_ano_do_periodo_le_o_que_o_personal_digitou():
    assert app_module._ano_do_periodo("Janeiro a Junho/2026") == 2026
    assert app_module._ano_do_periodo("Dez/2025 a Mar/2026") == 2026
    assert app_module._ano_do_periodo("2025") == 2025
    assert app_module._ano_do_periodo("primeiro semestre") is None
    assert app_module._ano_do_periodo("") is None


def test_relatorio_do_ano_anterior_nao_sai_zerado(monkeypatch):

    from datetime import datetime

    historico = [
        {"data": "2025-03-10T07:00:00", "data_dt": datetime(2025, 3, 10, 7, 0)},
        {"data": "2026-03-10T07:00:00", "data_dt": datetime(2026, 3, 10, 7, 0)},
    ]
    with app_module.app.test_request_context("/relatorio"):
        monkeypatch.setattr(app_module, "_treino_history", lambda aluno_id=None: historico)
        monkeypatch.setattr(app_module, "_select_first_by", lambda *a, **k: {"ok": True, "data": {}})
        monkeypatch.setattr(app_module, "_select", lambda *a, **k: {"ok": True, "data": []})
        dados = app_module._coletar_dados_auto(ALUNO, "Jan a Dez/2025")

    assert dados["treinos_ano"] == 2025
    assert dados["treinos_por_mes"]["Março"] == 1


def test_relatorio_manual_aguenta_valor_infinito(monkeypatch, client):

    with client.session_transaction() as sess:
        sess.update({"user_email": "p@x", "user_role": "Personal Trainer",
                     "user_id": "p1", "user_nome": "P", "_csrf_token": "test-token"})

    monkeypatch.setattr(app_module, "_students", lambda: [ALUNO])
    monkeypatch.setattr(app_module, "_enviar_pdf_para_drive", lambda *a, **k: False)

    resposta = client.post(
        "/relatorio/manual",
        data={"csrf_token": "test-token", "aluno_id": "a1", "periodo": "Jan", "mes_1": "1e400"},
    )

    assert resposta.status_code == 200
    assert resposta.data.startswith(b"%PDF")


def test_historico_marca_o_que_e_tempo_medido_e_o_que_e_agendado(monkeypatch):

    execucao = {
        "id": "e1", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
        "iniciado_em": "2026-08-20T07:00:00", "concluido_em": "2026-08-20T08:05:00",
        "duracao_segundos": 3900,
    }
    aula = {
        "id": "ag1", "aluno_id": "a1", "status_slug": "concluido", "titulo": "Aula",
        "inicio_iso": "2026-08-19T09:00:00", "termino_iso": "2026-08-19T10:00:00",
        "data": "19/08/2026", "inicio": "09:00",
    }
    with app_module.app.test_request_context("/treinos"):
        monkeypatch.setattr(app_module, "_students", lambda: [ALUNO])
        monkeypatch.setattr(app_module, "_trainings", lambda *a, **k: [{"id": "t1", "nome": "Treino A"}])
        monkeypatch.setattr(
            app_module, "_load_rows",
            lambda table, **kw: [execucao] if table == app_module.TABLE_EXECUCOES else [],
        )
        monkeypatch.setattr(app_module, "_schedule_rows", lambda: [aula])
        historico = app_module._treino_history("a1")

    por_origem = {item["origem_slug"]: item for item in historico}
    assert por_origem["aluno"]["duracao_medida"] is True
    assert por_origem["personal"]["duracao_medida"] is False
    assert all(item.get("data_dt") for item in historico)
