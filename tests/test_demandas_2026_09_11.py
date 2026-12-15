\
\
\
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


@pytest.fixture
def landing_file(tmp_path, monkeypatch):
    arquivo = tmp_path / "landing_config.json"
    monkeypatch.setattr(app_module, "LANDING_CONFIG_FILE", arquivo)
    return arquivo


def _login(client):
    with client.session_transaction() as sess:
        sess["user_email"] = "personal@teste.com"
        sess["user_role"] = "Personal Trainer"
        sess["user_id"] = "11111111-1111-4111-8111-111111111111"
        sess["user_nome"] = "Personal Teste"
        sess["_csrf_token"] = "test-token"


def _gravacao_ok(gravados):
    def _gravar(*args):
        gravados.append(dict(args[-1]))
        return {"ok": True, "data": [args[-1]], "error": None}
    return _gravar


ALUNA = {"id": "a1", "nome": "Ana", "sexo": "Feminino", "data_nascimento_iso": "1990-09-12", "status": "Ativo"}


def test_idade_so_muda_no_aniversario():
    assert app_module._idade_na_data("1990-09-12", "2026-09-11") == 35
    assert app_module._idade_na_data("1990-09-11", "2026-09-11") == 36


def test_idade_sem_nascimento_ou_com_data_invalida():
    assert app_module._idade_na_data("", "2026-09-11") is None
    assert app_module._idade_na_data("12/09/1990", "2026-09-11") is None
    assert app_module._idade_na_data("2030-01-01", "2026-09-11") is None


def test_sexo_gravado_em_formatos_antigos_e_normalizado():
    assert app_module._sexo_normalizado("F") == "Feminino"
    assert app_module._sexo_normalizado("masculino") == "Masculino"
    assert app_module._sexo_normalizado("") == ""
    assert app_module._sexo_normalizado(None) == ""


def test_cadastro_de_aluno_grava_sexo_e_nascimento(client, monkeypatch):
    _login(client)
    gravados = []
    monkeypatch.setattr(app_module, "_insert", _gravacao_ok(gravados))

    client.post("/alunos", data={
        "csrf_token": "test-token", "nome": "Ana", "data_nascimento": "1990-09-12", "sexo": "Feminino",
    })

    assert gravados[0]["sexo"] == "Feminino"
    assert gravados[0]["data_nascimento"] == "1990-09-12"


def test_edicao_de_aluno_grava_sexo_e_nascimento(client, monkeypatch):
    _login(client)
    monkeypatch.setattr(app_module, "_owned_student_or_none", lambda i: {"id": i, "status": "ativo"})
    gravados = []
    monkeypatch.setattr(app_module, "_update", _gravacao_ok(gravados))

    client.post("/alunos/a1/editar", data={
        "csrf_token": "test-token", "nome": "Ana", "status": "ativo",
        "data_nascimento": "1990-09-12", "sexo": "Masculino",
    })

    assert gravados[0]["sexo"] == "Masculino"
    assert gravados[0]["data_nascimento"] == "1990-09-12"


def test_cadastro_nao_se_perde_se_o_banco_ainda_nao_tem_a_coluna_sexo(client, monkeypatch):

    _login(client)
    gravados = []

    def _insert(tabela, payload):
        gravados.append(dict(payload))
        if "sexo" in payload:
            return {"ok": False, "data": [], "error": "Could not find the 'sexo' column of 'tb_aluno' in the schema cache"}
        return {"ok": True, "data": [payload], "error": None}

    monkeypatch.setattr(app_module, "_insert", _insert)

    client.post("/alunos", data={"csrf_token": "test-token", "nome": "Ana", "sexo": "Feminino"})

    assert len(gravados) == 2
    assert "sexo" not in gravados[-1] and gravados[-1]["nome"] == "Ana"


def _payload_avaliacao(monkeypatch, **form):
    monkeypatch.setattr(app_module, "_students", lambda: [ALUNA])
    with app_module.app.test_request_context("/avaliacoes", method="POST", data=form):
        return app_module._avaliacao_form_payload("a1")


def test_avaliacao_sem_idade_e_sexo_usa_o_cadastro(monkeypatch):
    payload = _payload_avaliacao(monkeypatch, data="2026-09-11", idade="", sexo="")
    assert payload["idade"] == 35
    assert payload["sexo"] == "Feminino"


def test_avaliacao_retroativa_usa_a_idade_daquela_data(monkeypatch):
    payload = _payload_avaliacao(monkeypatch, data="2020-01-01", idade="")
    assert payload["idade"] == 29


def test_idade_digitada_pelo_personal_prevalece(monkeypatch):
    payload = _payload_avaliacao(monkeypatch, data="2026-09-11", idade="40", sexo="Masculino")
    assert payload["idade"] == "40"
    assert payload["sexo"] == "Masculino"


def test_tela_de_avaliacao_leva_sexo_e_nascimento_de_cada_aluno(client, monkeypatch):
    _login(client)
    monkeypatch.setattr(app_module, "_students", lambda: [ALUNA])
    monkeypatch.setattr(app_module, "_assessments", lambda aluno_id=None: [])

    html = client.get("/avaliacoes").get_data(as_text=True)

    assert 'data-sexo="Feminino"' in html
    assert 'data-nascimento="1990-09-12"' in html


def _salvar_configuracoes(client, **campos):
    dados = {"csrf_token": "test-token", "acao": "salvar", **campos}
    return client.post("/configuracoes", data=dados)


def test_pagina_inicial_sem_configuracao_mantem_o_texto_atual(client, landing_file):
    html = client.get("/").get_data(as_text=True)
    assert "Equipe Confie" in html
    assert "Transforme" in html
    assert "Planos simples" in html


def test_texto_salvo_em_configuracoes_aparece_na_pagina_inicial(client, landing_file, monkeypatch):

    _login(client)

    _salvar_configuracoes(
        client,
        apresentacao_rotulo="Sobre",
        apresentacao_nome="O que é o CONFIE",
        apresentacao_texto="Primeiro parágrafo.\n\nSegundo parágrafo.",
        especialidades="",
        formacao_atual="",
        mostrar_apresentacao="on",
        mostrar_recursos="on",
    )
    html = client.get("/").get_data(as_text=True)

    assert "O que é o CONFIE" in html
    assert "Primeiro parágrafo." in html and "Segundo parágrafo." in html
    assert "Equipe Confie" not in html

    assert "Especialidades" not in html
    assert "Planos simples" not in html


def test_campo_obrigatorio_apagado_volta_ao_padrao(client, landing_file, monkeypatch):
    _login(client)

    _salvar_configuracoes(client, titulo_topo="", apresentacao_nome="")

    config = app_module._load_landing_config()
    assert config["titulo_topo"] == app_module.LANDING_CONFIG_DEFAULTS["titulo_topo"]
    assert config["apresentacao_nome"] == app_module.LANDING_CONFIG_DEFAULTS["apresentacao_nome"]


def test_restaurar_volta_aos_textos_padrao(client, landing_file, monkeypatch):
    _login(client)
    _salvar_configuracoes(client, apresentacao_nome="Outro texto", mostrar_apresentacao="on")

    client.post("/configuracoes", data={"csrf_token": "test-token", "acao": "restaurar"})

    assert app_module._load_landing_config() == app_module.LANDING_CONFIG_DEFAULTS


def test_personal_que_nao_e_admin_tambem_altera_a_pagina_inicial(client, landing_file, monkeypatch):

    _login(client)
    monkeypatch.setattr(app_module, "_is_admin_user", lambda *a: False)

    _salvar_configuracoes(client, apresentacao_nome="Texto do personal", mostrar_apresentacao="on")

    assert "Texto do personal" in client.get("/").get_data(as_text=True)
