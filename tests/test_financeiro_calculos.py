\
\
\
\
\
\


from datetime import date, timedelta

import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


def _login_personal(client):
    with client.session_transaction() as sess:
        sess["user_email"] = "personal@teste.com"
        sess["user_role"] = "Personal Trainer"
        sess["user_id"] = "personal-1"
        sess["user_nome"] = "Personal Teste"
        sess["_csrf_token"] = "test-token"


def _plano(id_="pl1", nome="Mensal", preco=150, dias=30, recorrente=True):
    return {
        "id": id_,
        "nome": nome,
        "preco": preco,
        "preco_valor": preco,
        "duracao_dias": dias,
        "recorrente": recorrente,
        "descricao": "",
        "periodo": app_module._plan_period_label(dias),
        "gerenciar_url": "/financeiro",
    }


def _mock(monkeypatch, alunos=None, planos=None, rows=None, agenda=None):
    monkeypatch.setattr(app_module, "_payment_rows_from_table", lambda: ("tb_parcela", rows or []))
    monkeypatch.setattr(app_module, "_students", lambda: alunos or [])
    monkeypatch.setattr(app_module, "_plans", lambda: planos or [])
    monkeypatch.setattr(app_module, "_schedule_rows", lambda: agenda or [])


def test_parcela_zerada_nao_vira_receita_do_plano():

    linha = {"valor": 0, "status_parcela": 2}
    assert app_module._payment_amount(linha, [_plano(preco=400)]) == 0.0


def test_payment_amount_nunca_soma_dois_planos():

    linha = {"valor": 0}
    planos = [_plano("a", preco=150), _plano("b", preco=200)]
    assert app_module._payment_amount(linha, planos) == 0.0


def test_payment_amount_respeita_valor_gravado():
    assert app_module._payment_amount({"valor": 150}, [_plano(preco=999)]) == 150.0


def test_receita_do_mes_nao_infla_com_parcela_zerada(monkeypatch, client):
\

    _login_personal(client)
    _mock(
        monkeypatch,
        alunos=[
            {"id": "a1", "nome": "Ana", "email": "ana@x", "plano_id": "pl1"},
            {"id": "a2", "nome": "Bruno", "email": "b@x", "plano_id": "pl2"},
        ],
        planos=[_plano("pl1", preco=150), _plano("pl2", "Trimestral", preco=400, dias=90)],
        rows=[
            {"id": "r1", "aluno_id": "a1", "data_parcela": "2026-08-05", "status_parcela": 2, "valor": 150},
            {"id": "r2", "aluno_id": "a2", "data_parcela": "2026-08-01", "status_parcela": 2, "valor": 0},
        ],
    )

    contexto = app_module._financeiro_statement_context("2026-08", "mensal")
    assert contexto["extrato_selecionado"]["total"] == 150.0


def test_tabela_mostra_uma_linha_por_lancamento(monkeypatch, client):

    _login_personal(client)
    _mock(
        monkeypatch,
        alunos=[{"id": "a1", "nome": "Ana", "email": "ana@x", "plano_id": "pl1"}],
        planos=[_plano()],
        rows=[
            {"id": "r3", "aluno_id": "a1", "data_parcela": "2026-08-05", "status_parcela": 2, "valor": 150},
            {"id": "r2", "aluno_id": "a1", "data_parcela": "2026-08-15", "status_parcela": 2, "valor": 150},
            {"id": "r1", "aluno_id": "a1", "data_parcela": "2026-08-25", "status_parcela": 2, "valor": 150},
        ],
    )

    resp = client.get("/financeiro?mes_extrato=2026-08")
    html = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert html.count('data-coluna="Valor"') == 3, "deve haver 3 linhas, uma por lancamento"


def test_aluno_sem_lancamento_nao_conta_como_pendente(monkeypatch, client):
\

    _login_personal(client)
    _mock(
        monkeypatch,
        alunos=[
            {"id": "a1", "nome": "Ana", "email": "ana@x", "plano_id": "pl1"},
            {"id": "a2", "nome": "Carla", "email": "c@x"},
        ],
        planos=[_plano()],
        rows=[{"id": "r1", "aluno_id": "a1", "data_parcela": "2026-08-05", "status_parcela": 2, "valor": 150}],
    )

    html = client.get("/financeiro?mes_extrato=2026-08").get_data(as_text=True)
    import re

    pendentes = re.search(r">Pendentes</span>\s*<strong>(\d+)</strong>", html).group(1)
    assert pendentes == "0", "aluno sem lancamento nao pode contar como pendente"


def test_lancamento_de_aluno_de_outro_personal_nao_aparece(monkeypatch, client):
    _login_personal(client)
    _mock(
        monkeypatch,
        alunos=[{"id": "a1", "nome": "Ana", "email": "ana@x"}],
        planos=[],
        rows=[
            {"id": "r1", "aluno_id": "a1", "data_parcela": "2026-08-05", "status_parcela": 2, "valor": 100},
            {"id": "r2", "aluno_id": "outro-personal", "data_parcela": "2026-08-06", "status_parcela": 2, "valor": 999},
        ],
    )

    contexto = app_module._financeiro_statement_context("2026-08", "mensal")
    assert contexto["extrato_selecionado"]["total"] == 100.0


def test_quantidade_no_trimestral_conta_so_pagos(monkeypatch, client):

    _login_personal(client)
    _mock(
        monkeypatch,
        alunos=[
            {"id": "a1", "nome": "Ana", "email": "a@x", "plano_id": "pl1"},
            {"id": "a2", "nome": "Bruno", "email": "b@x", "plano_id": "pl1"},
        ],
        planos=[_plano()],
        rows=[
            {"id": "r2", "aluno_id": "a1", "data_parcela": "2026-08-05", "status_parcela": 2, "valor": 150},
            {"id": "r1", "aluno_id": "a2", "data_parcela": "2026-07-05", "status_parcela": 1, "valor": 150},
        ],
    )

    mensal = app_module._financeiro_statement_context("2026-08", "mensal")
    trimestral = app_module._financeiro_statement_context("2026-08", "trimestral")

    assert mensal["extrato_selecionado"]["quantidade"] == 1
    assert trimestral["extrato_selecionado"]["quantidade"] == 1, "so pagos contam como recebidos"


def test_pendente_vencido_aparece_como_atrasado():
\

    ontem = (app_module._hoje_local() - timedelta(days=5)).isoformat()
    linha = {"status_parcela": 1, "data_parcela": ontem, "data_vencimento": ontem}
    assert app_module._effective_payment_status(linha, [_plano()]) == "atrasado"


def test_pendente_a_vencer_continua_pendente():
    futuro = (app_module._hoje_local() + timedelta(days=5)).isoformat()
    linha = {"status_parcela": 1, "data_parcela": futuro, "data_vencimento": futuro}
    assert app_module._effective_payment_status(linha, [_plano()]) == "pendente"


def test_pago_vencido_continua_pago():
    passado = (app_module._hoje_local() - timedelta(days=90)).isoformat()
    linha = {"status_parcela": 2, "data_parcela": passado, "data_vencimento": passado}
    assert app_module._effective_payment_status(linha, [_plano()]) == "pago"


def test_plano_vencido_e_nao_pago_aparece_na_renovacao(monkeypatch, client):
    _login_personal(client)
    vencido = (app_module._hoje_local() - timedelta(days=40)).isoformat()
    _mock(
        monkeypatch,
        alunos=[{"id": "a1", "nome": "Ana", "email": "a@x", "plano_id": "pl1"}],
        planos=[_plano()],
        rows=[{"id": "r1", "aluno_id": "a1", "data_parcela": vencido, "data_vencimento": vencido, "status_parcela": 1, "valor": 150}],
    )

    with app_module.app.test_request_context("/financeiro"):
        with client.session_transaction():
            pass

    resp = client.get("/financeiro")
    html = resp.get_data(as_text=True)
    assert "Venceu ha" in html, "quem esta inadimplente precisa aparecer no alerta"


@pytest.mark.parametrize(
    "entrada",
    ["abc", "", "  ", "-50", "0", "1e9", "1,5,6", None, "99999999"],
)
def test_valores_invalidos_sao_recusados(entrada):
    valor, erro = app_module._money_to_float_strict(entrada)
    assert valor is None, f"{entrada!r} deveria ser recusado"
    assert erro, "toda recusa precisa de mensagem explicando o motivo"


@pytest.mark.parametrize(
    "entrada,esperado",
    [("150", 150.0), ("150,50", 150.5), ("R$ 1.234,56", 1234.56), ("99.99", 99.99)],
)
def test_valores_validos_passam(entrada, esperado):
    valor, erro = app_module._money_to_float_strict(entrada)
    assert erro == ""
    assert valor == esperado


def test_data_muito_no_futuro_e_recusada():
    data, erro = app_module._parse_data_lancamento("2099-12-31")
    assert data is None and "futuro" in erro.lower()


def test_data_muito_antiga_e_recusada():
    data, erro = app_module._parse_data_lancamento("1999-01-01")
    assert data is None and "antiga" in erro.lower()


def test_data_plausivel_passa():
    hoje = app_module._hoje_local()
    data, erro = app_module._parse_data_lancamento(hoje.isoformat())
    assert erro == "" and data == hoje


def test_registrar_com_valor_invalido_nao_lanca(monkeypatch, client):
    _login_personal(client)
    insert_calls = []
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: {"id": i, "nome": "Ana"})
    monkeypatch.setattr(app_module, "_payment_rows_from_table", lambda: ("tb_parcela", []))
    monkeypatch.setattr(
        app_module, "_insert_payment_status_row", lambda *a, **k: insert_calls.append((a, k)) or {"ok": True}
    )

    for valor in ("-500", "abc", "1e9"):
        resp = client.post(
            "/financeiro/pagamentos/registrar",
            data={
                "csrf_token": "test-token",
                "aluno_id": "a1",
                "data_pagamento": "2026-08-01",
                "valor": valor,
                "status_pagamento": "pago",
            },
        )
        assert resp.status_code == 302

    assert insert_calls == [], "nenhum valor invalido pode ser gravado"


def test_valor_vazio_usa_preco_do_plano_no_servidor(monkeypatch, client):
\

    _login_personal(client)
    capturado = {}
    aluno = {"id": "a1", "nome": "Ana", "plano_id": "pl1"}

    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: aluno)
    monkeypatch.setattr(app_module, "_plans", lambda: [_plano(preco=175)])
    monkeypatch.setattr(app_module, "_payment_rows_from_table", lambda: ("tb_parcela", []))
    monkeypatch.setattr(
        app_module,
        "_insert_payment_status_row",
        lambda t, s, aid, al, valor=0, **k: capturado.update(valor=valor) or {"ok": True},
    )

    client.post(
        "/financeiro/pagamentos/registrar",
        data={
            "csrf_token": "test-token",
            "aluno_id": "a1",
            "data_pagamento": "2026-08-01",
            "valor": "",
            "status_pagamento": "pago",
        },
    )

    assert capturado.get("valor") == 175.0


def test_valor_vazio_sem_plano_recusa_com_aviso(monkeypatch, client):
    _login_personal(client)
    insert_calls = []
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: {"id": "a1", "nome": "Ana"})
    monkeypatch.setattr(app_module, "_plans", lambda: [])
    monkeypatch.setattr(app_module, "_payment_rows_from_table", lambda: ("tb_parcela", []))
    monkeypatch.setattr(
        app_module, "_insert_payment_status_row", lambda *a, **k: insert_calls.append(1) or {"ok": True}
    )

    client.post(
        "/financeiro/pagamentos/registrar",
        data={
            "csrf_token": "test-token",
            "aluno_id": "a1",
            "data_pagamento": "2026-08-01",
            "valor": "",
            "status_pagamento": "pago",
        },
    )

    assert insert_calls == [], "sem plano com preco, nao pode gravar R$ 0,00 em silencio"


def test_lancamento_duplicado_e_barrado(monkeypatch, client):
    _login_personal(client)
    insert_calls = []
    existentes = [{"id": "r1", "aluno_id": "a1", "data_parcela": "2026-08-01", "status_parcela": 2, "valor": 150}]

    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: {"id": "a1", "nome": "Ana"})
    monkeypatch.setattr(app_module, "_payment_rows_from_table", lambda: ("tb_parcela", existentes))
    monkeypatch.setattr(
        app_module, "_insert_payment_status_row", lambda *a, **k: insert_calls.append(1) or {"ok": True}
    )

    dados = {
        "csrf_token": "test-token",
        "aluno_id": "a1",
        "data_pagamento": "2026-08-01",
        "valor": "150",
        "status_pagamento": "pago",
    }
    client.post("/financeiro/pagamentos/registrar", data=dados)
    assert insert_calls == [], "duplicata precisa de confirmacao explicita"

    client.post("/financeiro/pagamentos/registrar", data={**dados, "confirmar_duplicado": "1"})
    assert len(insert_calls) == 1, "com confirmacao, o lancamento passa"


def test_excluir_pagamento_de_aluno_proprio(monkeypatch, client):
    _login_personal(client)
    deletes = []
    monkeypatch.setattr(app_module, "_payment_table_for_write", lambda pid: ("tb_parcela", {"id": pid, "aluno_id": "a1"}))
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: {"id": i})
    monkeypatch.setattr(app_module, "_delete", lambda t, rid: deletes.append(rid) or {"ok": True})

    resp = client.post("/financeiro/pagamentos/r1/excluir", data={"csrf_token": "test-token"})
    assert resp.status_code == 302
    assert deletes == ["r1"]


def test_excluir_pagamento_de_outro_personal_e_bloqueado(monkeypatch, client):
    _login_personal(client)
    deletes = []
    monkeypatch.setattr(app_module, "_payment_table_for_write", lambda pid: ("tb_parcela", {"id": pid, "aluno_id": "alheio"}))
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: None)
    monkeypatch.setattr(app_module, "_delete", lambda t, rid: deletes.append(rid) or {"ok": True})

    client.post("/financeiro/pagamentos/r1/excluir", data={"csrf_token": "test-token"})
    assert deletes == []


def test_editar_pagamento_corrige_valor_e_data(monkeypatch, client):
    _login_personal(client)
    updates = []
    monkeypatch.setattr(app_module, "_payment_table_for_write", lambda pid: ("tb_parcela", {"id": pid, "aluno_id": "a1"}))
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: {"id": i})
    monkeypatch.setattr(app_module, "_update", lambda t, rid, payload: updates.append(payload) or {"ok": True})

    resp = client.post(
        "/financeiro/pagamentos/r1/editar",
        data={
            "csrf_token": "test-token",
            "valor": "180,50",
            "data_pagamento": "2026-07-15",
            "status_pagamento": "pago",
        },
    )

    assert resp.status_code == 302
    assert updates and updates[0]["valor"] == 180.5
    assert updates[0]["data_parcela"] == "2026-07-15"


def test_editar_pagamento_com_valor_invalido_nao_grava(monkeypatch, client):
    _login_personal(client)
    updates = []
    monkeypatch.setattr(app_module, "_payment_table_for_write", lambda pid: ("tb_parcela", {"id": pid, "aluno_id": "a1"}))
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: {"id": i})
    monkeypatch.setattr(app_module, "_update", lambda t, rid, payload: updates.append(payload) or {"ok": True})

    client.post(
        "/financeiro/pagamentos/r1/editar",
        data={"csrf_token": "test-token", "valor": "-9", "data_pagamento": "2026-07-15"},
    )
    assert updates == []


def test_editar_plano_de_outro_personal_e_bloqueado(monkeypatch, client):
    _login_personal(client)
    updates = []
    monkeypatch.setattr(app_module, "_owned_plan_or_none", lambda pid: None)
    monkeypatch.setattr(app_module, "_update", lambda t, rid, p: updates.append(p) or {"ok": True})

    client.post(
        "/financeiro/planos/plano-alheio",
        data={"csrf_token": "test-token", "nome": "Hack", "preco": "1", "duracao_dias": "30"},
    )
    assert updates == []


def test_excluir_plano_de_outro_personal_e_bloqueado(monkeypatch, client):
    _login_personal(client)
    deletes = []
    monkeypatch.setattr(app_module, "_owned_plan_or_none", lambda pid: None)
    monkeypatch.setattr(app_module, "_delete", lambda t, rid: deletes.append(rid) or {"ok": True})

    client.post("/financeiro/planos/plano-alheio/excluir", data={"csrf_token": "test-token"})
    assert deletes == []


def test_criar_plano_nao_vincula_aluno_alheio(monkeypatch, client):
\
\

    _login_personal(client)
    vinculos = []
    monkeypatch.setattr(app_module, "_insert", lambda t, p: {"ok": True, "data": [{"id": "novo-plano"}], "error": None})
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: {"id": i} if i == "meu-aluno" else None)
    monkeypatch.setattr(app_module, "_update", lambda t, rid, p: vinculos.append(rid) or {"ok": True})

    client.post(
        "/financeiro/planos",
        data={
            "csrf_token": "test-token",
            "nome": "Mensal",
            "preco": "150",
            "duracao_dias": "30",
            "aluno_ids": ["meu-aluno", "aluno-alheio"],
        },
    )

    assert vinculos == ["meu-aluno"], "so alunos do proprio personal podem ser vinculados"


def test_sem_planos_cadastrados_nao_inventa_starter_e_pro(monkeypatch, client):
    _login_personal(client)
    monkeypatch.setattr(app_module, "_optional_rows", lambda *a, **k: [])
    with app_module.app.test_request_context("/financeiro"):
        assert app_module._plans() == []


def test_plano_legado_sem_dono_continua_visivel(client):

    _login_personal(client)
    with app_module.app.test_request_context("/financeiro"):
        from flask import session

        session["user_id"] = "personal-1"
        session["user_email"] = "personal@teste.com"
        session["user_role"] = "Personal Trainer"
        assert app_module._plan_visible_to_current_personal({"id": "pl1", "nome": "Mensal"}) is True


def test_plano_com_dono_de_outro_personal_fica_invisivel(client):
    _login_personal(client)
    with app_module.app.test_request_context("/financeiro"):
        from flask import session

        session["user_id"] = "personal-1"
        session["user_email"] = "personal@teste.com"
        session["user_role"] = "Personal Trainer"
        alheio = {"id": "pl9", "nome": "Plano alheio", "profissional_id": "personal-2"}
        assert app_module._plan_visible_to_current_personal(alheio) is False


def test_planos_legados_aparecem_na_listagem(monkeypatch, client):
    _login_personal(client)
    legados = [
        {"id": "pl1", "nome": "Mensal", "preco": 150, "duracao_dias": 30},
        {"id": "pl2", "nome": "Trimestral", "preco": 400, "duracao_dias": 90},
    ]
    monkeypatch.setattr(app_module, "_optional_rows", lambda *a, **k: legados)
    with app_module.app.test_request_context("/financeiro"):
        from flask import session

        session["user_id"] = "personal-1"
        session["user_email"] = "personal@teste.com"
        session["user_role"] = "Personal Trainer"
        nomes = [plano["nome"] for plano in app_module._plans()]
    assert nomes == ["Mensal", "Trimestral"]


def test_registrar_pagamento_funciona_sem_as_colunas_novas(monkeypatch, client):
\
\
\
\
\

    colunas_producao = {"id", "aluno_id", "data_parcela", "status_parcela", "valor", "data_recebimento"}
    tentativas = []

    def fake_insert(tabela, payload):
        payload = app_module._clean_payload(payload)
        faltando = [c for c in payload if c not in colunas_producao]
        tentativas.append(faltando[0] if faltando else None)
        if faltando:
            return {
                "ok": False,
                "data": [],
                "error": f"Could not find the '{faltando[0]}' column of '{tabela}' in the schema cache",
            }
        return {"ok": True, "data": [{**payload, "id": "novo"}], "error": None}

    monkeypatch.setattr(app_module, "_insert", fake_insert)

    resultado = app_module._insert_payment_status_row(
        "tb_parcela",
        "pago",
        "a1",
        {"id": "a1", "nome": "Ana", "email": "ana@x"},
        150,
        data_parcela="2026-08-01",
        data_vencimento="2026-08-01",
    )

    assert resultado["ok"], "o pagamento tem que ser salvo mesmo sem a migration"
    assert tentativas[-1] is None, "a ultima tentativa e a que grava"


def test_atraso_funciona_sem_coluna_data_vencimento():

    antiga = (app_module._hoje_local() - timedelta(days=45)).isoformat()
    linha = {"status_parcela": 1, "data_parcela": antiga}
    assert app_module._effective_payment_status(linha, [_plano(dias=30)]) == "atrasado"


@pytest.mark.parametrize(
    "dias,esperado",
    [(30, "por mes"), (7, "por semana"), (90, "a cada 3 meses"), (365, "por ano"), (45, "por 45 dias")],
)
def test_rotulo_do_periodo_segue_a_duracao(dias, esperado):
    assert app_module._plan_period_label(dias) == esperado


def test_plano_sem_preco_nao_gera_previsao(monkeypatch, client):
    _login_personal(client)
    _mock(
        monkeypatch,
        alunos=[{"id": "a1", "nome": "Ana", "email": "a@x", "plano_id": "plano-fantasma"}],
        planos=[],
        rows=[],
    )

    contexto = app_module._financeiro_statement_context("2026-09", "mensal")
    previstos = [item for item in contexto["extrato_selecionado"]["itens"] if item.get("status") == "previsto"]
    assert previstos == [], "plano sem preco nao pode virar previsao de R$ 0,00"


def test_hoje_local_usa_fuso_da_aplicacao():
\

    from datetime import datetime

    local = app_module._hoje_local()
    utc = datetime.utcnow().date()
    assert local in (utc, utc - timedelta(days=1))
    assert local == app_module._agora_local().date()


def test_botao_sair_aponta_para_logout(monkeypatch, client):
    _login_personal(client)
    _mock(monkeypatch)
    html = client.get("/financeiro").get_data(as_text=True)

    import re

    href = re.search(r'<a class="sidebar-link" href="([^"]*)">Sair</a>', html).group(1)
    assert href == "/logout", "Sair tem que encerrar a sessao, nao ir para a landing"


def test_sair_encerra_a_sessao(client):
    _login_personal(client)
    client.get("/logout", follow_redirects=False)
    with client.session_transaction() as sess:
        assert not sess.get("user_email")


def test_ordenacao_desempata_por_created_at():
\

    a = {"id": "a", "data_parcela": "2026-08-01", "created_at": "2026-08-01T10:00:00"}
    b = {"id": "b", "data_parcela": "2026-08-01", "created_at": "2026-08-01T18:00:00"}

    for entrada in ([a, b], [b, a]):
        ordenado = sorted(entrada, key=app_module._payment_sort_key, reverse=True)
        assert [linha["id"] for linha in ordenado] == ["b", "a"]
