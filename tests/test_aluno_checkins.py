

from datetime import datetime, timedelta

import pytest

import app as app_module


@pytest.fixture
def client(monkeypatch):
    app_module.app.config["TESTING"] = True
    monkeypatch.setattr(app_module, "_current_student_row", lambda: {"id": "al-1", "nome": "aluna"})
    with app_module.app.test_client() as test_client:
        with test_client.session_transaction() as sess:
            sess["user_email"] = "aluna@exemplo.com"
            sess["user_role"] = "Aluno"
            sess["user_id"] = "user-aluna"
            sess["user_nome"] = "aluna"
        yield test_client


def _item(dt, titulo, segundos, origem="aluno"):
    return {
        "data": dt.isoformat(),
        "data_dt": dt,
        "data_label": dt.strftime("%d/%m/%Y"),
        "hora": dt.strftime("%H:%M"),
        "duracao": app_module._fmt_duracao(segundos),
        "duracao_segundos": segundos,
        "duracao_medida": origem == "aluno",
        "titulo": titulo,
        "origem": "Check-in do personal" if origem == "personal" else "Check-in do aluno",
        "origem_slug": origem,
        "treino_id": "t1",
    }


def test_pagina_mostra_treino_duracao_e_dia(monkeypatch, client):
    hoje = app_module._hoje_local()
    agora = datetime(hoje.year, hoje.month, hoje.day, 7, 30)
    mes_passado = (agora.replace(day=1) - timedelta(days=3)).replace(hour=18, minute=0)
    historico = [
        _item(agora, "Treino A - Peito", 3900),
        _item(mes_passado, "Treino B - Pernas", 0, origem="personal"),
    ]
    monkeypatch.setattr(app_module, "_treino_history", lambda aluno_id=None: historico)

    resposta = client.get("/aluno/checkins")
    assert resposta.status_code == 200
    html = resposta.get_data(as_text=True)

    assert "Meus Check-ins" in html
    assert "Treino A - Peito" in html and "Treino B - Pernas" in html
    assert "1h05min" in html, "duracao do treino precisa aparecer"
    assert "Hoje, " in html and agora.strftime("%d/%m/%Y") in html and "às 07:30" in html
    dia_semana = app_module.DIAS_SEMANA_LABELS[app_module.DIAS_SEMANA[agora.weekday()]]
    assert dia_semana in html, "o dia da semana ajuda o aluno a se localizar"
    assert "sem tempo" in html, "check-in sem duracao nao pode quebrar a linha"

    assert f"{app_module.MESES_LABELS[agora.month - 1]} de {agora.year}" in html
    assert f"{app_module.MESES_LABELS[mes_passado.month - 1]} de {mes_passado.year}" in html


def test_pagina_vazia_explica_o_que_fazer(monkeypatch, client):
    monkeypatch.setattr(app_module, "_treino_history", lambda aluno_id=None: [])
    html = client.get("/aluno/checkins").get_data(as_text=True)
    assert "Nenhum check-in ainda" in html


def test_historico_expoe_segundos_para_somar_o_tempo(monkeypatch):
    linhas = [{
        "id": "x1", "aluno_id": "a1", "treino_id": "t1", "status": "concluido",
        "iniciado_em": "2026-11-10T07:00:00", "concluido_em": "2026-11-10T08:00:00",
        "duracao_segundos": 3600,
    }]
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [{"id": "t1", "nome": "Treino A"}])
    monkeypatch.setattr(app_module, "_load_rows", lambda *a, **k: linhas)
    monkeypatch.setattr(app_module, "_schedule_rows", lambda: [])
    historico = app_module._treino_history("a1")
    assert historico[0]["duracao_segundos"] == 3600
