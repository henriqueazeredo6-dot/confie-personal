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


def test_marcar_pago_atualiza_parcela_existente_sem_criar_nova(monkeypatch, client):
\
\

    _login_personal(client)

    existing_row = {
        "id": "pgto-jan-1",
        "aluno_id": "aluno-katia",
        "status_parcela": 1,
        "data_parcela": "2026-01-02",
        "valor": 150,
    }

    update_calls = []
    insert_calls = []

    def fake_update(table, row_id, payload):
        update_calls.append((table, row_id, payload))
        return {"ok": True}

    def fake_insert_payment_status_row(*args, **kwargs):
        insert_calls.append((args, kwargs))
        return {"ok": True}

    monkeypatch.setattr(app_module, "_payment_table_for_write", lambda pid: ("tb_parcela", dict(existing_row)))
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda aluno_id: {"id": aluno_id})
    monkeypatch.setattr(app_module, "_update", fake_update)
    monkeypatch.setattr(app_module, "_insert_payment_status_row", fake_insert_payment_status_row)

    resp = client.post(
        "/financeiro/pagamentos/pgto-jan-1/status",
        data={
            "csrf_token": "test-token",
            "status_pagamento": "pago",
            "aluno_id": "aluno-katia",
            "mes_extrato": "2026-01",
            "periodo_extrato": "mensal",
        },
    )

    assert resp.status_code == 302
    assert len(update_calls) == 1, "deveria atualizar a parcela existente"
    assert len(insert_calls) == 0, "nao deveria criar uma parcela nova em outro mes"

    table, row_id, payload = update_calls[0]
    assert row_id == "pgto-jan-1"
    assert payload["status_parcela"] == app_module._payment_status_db("pago")
    assert "data_parcela" not in payload, "a data da parcela original nao pode ser alterada"

    location = resp.headers["Location"]
    assert "mes_extrato=2026-01" in location, "deve permanecer no mes que o personal estava vendo"
    assert "periodo_extrato=mensal" in location


def test_alterar_status_sem_parcela_nao_cria_lancamento_fantasma(monkeypatch, client):
\
\
\
\
\
\
\
\
\

    _login_personal(client)

    insert_calls = []

    monkeypatch.setattr(app_module, "_payment_table_for_write", lambda pid: ("tb_parcela", None))
    monkeypatch.setattr(app_module, "_students", lambda: [{"id": "aluno-ingrid", "nome": "Ingrid"}])
    monkeypatch.setattr(
        app_module,
        "_insert_payment_status_row",
        lambda *a, **k: insert_calls.append((a, k)) or {"ok": True},
    )

    resp = client.post(
        "/financeiro/pagamentos/aluno-ingrid/status",
        data={
            "csrf_token": "test-token",
            "status_pagamento": "pago",
            "mes_extrato": "2026-01",
            "periodo_extrato": "mensal",
        },
    )

    assert resp.status_code == 302
    assert insert_calls == [], "nao pode inserir parcela quando nao existe lancamento"


def test_registrar_pagamento_usa_data_escolhida_nao_a_de_hoje(monkeypatch, client):
\
\

    _login_personal(client)

    insert_calls = []

    def fake_insert_payment_status_row(payment_table, status, aluno_id, aluno, valor=0, data_parcela=None, data_vencimento=None):
        insert_calls.append(
            {
                "payment_table": payment_table,
                "status": status,
                "aluno_id": aluno_id,
                "valor": valor,
                "data_parcela": data_parcela,
            }
        )
        return {"ok": True}

    monkeypatch.setattr(app_module, "_students", lambda: [{"id": "aluno-katia", "nome": "Katia"}])
    monkeypatch.setattr(app_module, "_payment_rows_from_table", lambda: ("tb_parcela", []))
    monkeypatch.setattr(app_module, "_insert_payment_status_row", fake_insert_payment_status_row)

    resp = client.post(
        "/financeiro/pagamentos/registrar",
        data={
            "csrf_token": "test-token",
            "aluno_id": "aluno-katia",
            "data_pagamento": "2026-01-02",
            "valor": "150",
            "status_pagamento": "pago",
        },
    )

    assert resp.status_code == 302
    assert len(insert_calls) == 1
    call = insert_calls[0]
    assert call["aluno_id"] == "aluno-katia"
    assert call["data_parcela"] == "2026-01-02", "deve gravar a data escolhida, nao a de hoje"
    assert call["valor"] == 150.0
    assert call["status"] == "pago"

    location = resp.headers["Location"]
    assert "mes_extrato=2026-01" in location, "deve levar o personal direto pro extrato do mes lancado"


def test_registrar_pagamento_permite_varios_lancamentos_para_o_mesmo_aluno(monkeypatch, client):
\
\

    _login_personal(client)

    insert_calls = []

    def fake_insert_payment_status_row(payment_table, status, aluno_id, aluno, valor=0, data_parcela=None, data_vencimento=None):
        insert_calls.append(data_parcela)
        return {"ok": True}

    monkeypatch.setattr(app_module, "_students", lambda: [{"id": "aluno-katia", "nome": "Katia"}])
    monkeypatch.setattr(app_module, "_payment_rows_from_table", lambda: ("tb_parcela", []))
    monkeypatch.setattr(app_module, "_insert_payment_status_row", fake_insert_payment_status_row)

    for data in ("2026-01-02", "2026-02-01", "2026-03-01"):
        resp = client.post(
            "/financeiro/pagamentos/registrar",
            data={
                "csrf_token": "test-token",
                "aluno_id": "aluno-katia",
                "data_pagamento": data,
                "valor": "150",
                "status_pagamento": "pago",
            },
        )
        assert resp.status_code == 302

    assert insert_calls == ["2026-01-02", "2026-02-01", "2026-03-01"]


def test_registrar_pagamento_sem_aluno_nao_lanca(monkeypatch, client):
    _login_personal(client)
    monkeypatch.setattr(app_module, "_students", lambda: [])
    insert_calls = []
    monkeypatch.setattr(
        app_module,
        "_insert_payment_status_row",
        lambda *a, **k: insert_calls.append((a, k)) or {"ok": True},
    )

    resp = client.post(
        "/financeiro/pagamentos/registrar",
        data={
            "csrf_token": "test-token",
            "aluno_id": "",
            "data_pagamento": "2026-01-02",
            "status_pagamento": "pago",
        },
    )

    assert resp.status_code == 302
    assert len(insert_calls) == 0


def test_registrar_pagamento_sem_data_nao_lanca(monkeypatch, client):
    _login_personal(client)
    monkeypatch.setattr(app_module, "_students", lambda: [{"id": "aluno-katia", "nome": "Katia"}])
    insert_calls = []
    monkeypatch.setattr(
        app_module,
        "_insert_payment_status_row",
        lambda *a, **k: insert_calls.append((a, k)) or {"ok": True},
    )

    resp = client.post(
        "/financeiro/pagamentos/registrar",
        data={
            "csrf_token": "test-token",
            "aluno_id": "aluno-katia",
            "data_pagamento": "",
            "status_pagamento": "pago",
        },
    )

    assert resp.status_code == 302
    assert len(insert_calls) == 0


def _mock_financeiro_data(monkeypatch, alunos=None, rows=None):
    monkeypatch.setattr(app_module, "_payment_rows_from_table", lambda: ("tb_parcela", rows or []))
    monkeypatch.setattr(app_module, "_students", lambda: alunos or [])
    monkeypatch.setattr(app_module, "_plans", lambda: [])
    monkeypatch.setattr(app_module, "_schedule_rows", lambda: [])


def test_buscar_aluno_nao_muda_o_mes_do_extrato(monkeypatch, client):
\
\
\

    _login_personal(client)
    _mock_financeiro_data(monkeypatch, alunos=[{"id": "aluno-katia", "nome": "Katia", "email": ""}])

    resp = client.get("/financeiro?mes_extrato=2026-06&busca_aluno=Katia")
    html = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert "Junho de 2026" in html, "buscar um aluno nao pode trocar o mes do extrato"
    assert 'value="Katia"' in html
    assert "financeiro-filtro-ativo" in html, "deveria mostrar aviso de filtro ativo"


def test_trocar_mes_do_extrato_preserva_busca_aluno(monkeypatch, client):
\

    _login_personal(client)
    _mock_financeiro_data(monkeypatch, alunos=[{"id": "aluno-katia", "nome": "Katia", "email": ""}])

    resp = client.get("/financeiro?mes_extrato=2026-06&busca_aluno=Katia")
    html = resp.get_data(as_text=True)

    assert 'name="busca_aluno" value="Katia"' in html, "o seletor de mes deveria levar a busca junto"


def test_limpar_filtro_mantem_mes_extrato(monkeypatch, client):
\

    _login_personal(client)
    _mock_financeiro_data(monkeypatch, alunos=[{"id": "aluno-katia", "nome": "Katia", "email": ""}])

    resp = client.get("/financeiro?mes_extrato=2026-06&busca_aluno=Katia")
    html = resp.get_data(as_text=True)

    import re

    link = re.search(r'financeiro-filtro-ativo.*?href="([^"]+)"', html, re.S).group(1)
    assert "mes_extrato=2026-06" in link, "o link de limpar deve preservar o mes"
    assert "busca_aluno" not in link, "o link de limpar nao deve carregar a busca antiga"


def test_sem_filtro_nao_mostra_indicador(monkeypatch, client):
    _login_personal(client)
    _mock_financeiro_data(monkeypatch, alunos=[{"id": "aluno-katia", "nome": "Katia", "email": ""}])

    resp = client.get("/financeiro?mes_extrato=2026-06")
    html = resp.get_data(as_text=True)

    assert "financeiro-filtro-ativo" not in html
