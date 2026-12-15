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


import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


demo_ID = "11111111-1111-4111-8111-111111111111"
OUTRO_ID = "22222222-2222-4222-8222-222222222222"
DONO_ID = "33333333-3333-4333-8333-333333333333"
ALUNO_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ALUNO_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
ALUNO_LEGADO = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"

ALUNO_DO_demo = {"id": ALUNO_A, "nome": "Ana", "email": "ana@x", "profissional_id": demo_ID}
ALUNO_DO_OUTRO = {"id": ALUNO_B, "nome": "Bruno", "email": "bruno@x", "profissional_id": OUTRO_ID}
ALUNO_ORFAO = {"id": ALUNO_LEGADO, "nome": "Carla", "email": "carla@x"}


def _login(client, *, user_id, email, role="Personal Trainer", nome="Personal"):
    with client.session_transaction() as sess:
        sess["user_email"] = email
        sess["user_role"] = role
        sess["user_id"] = user_id
        sess["user_nome"] = nome
        sess["_csrf_token"] = "test-token"


def _login_demo(client):
    _login(client, user_id=demo_ID, email="demo@example.org", nome="demo Bezzi")


def _login_outro(client):
    _login(client, user_id=OUTRO_ID, email="outro@example.org", nome="Personal Teste")


def _login_aluno(client, email="ana@x"):
    _login(client, user_id="u-ana", email=email, role="Aluno", nome="Ana")


def test_homonimo_nao_vira_dono_da_plataforma(client, monkeypatch):
\
\
\
\

    monkeypatch.setattr(app_module, "PLATFORM_OWNER_EMAILS", {"dono@example.org"})
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_IDS", set())
    _login(client, user_id="p-novo", email="demo.novo@example.org", nome="demo Novo")

    with client.session_transaction():
        pass
    with app_module.app.test_request_context("/"):
        app_module.session["user_email"] = "demo.novo@example.org"
        app_module.session["user_role"] = "Personal Trainer"
        app_module.session["user_id"] = "p-novo"
        app_module.session["user_nome"] = "demo Novo"
        assert app_module._is_platform_owner() is False


def test_dono_da_plataforma_e_por_email_exato(monkeypatch):
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_EMAILS", {"dono@example.org"})
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_IDS", set())
    with app_module.app.test_request_context("/"):
        app_module.session["user_email"] = "dono@example.org"
        app_module.session["user_role"] = "Personal Trainer"
        app_module.session["user_id"] = DONO_ID
        assert app_module._is_platform_owner() is True


def test_admin_nao_e_dono_da_plataforma(monkeypatch):

    monkeypatch.setattr(app_module, "PLATFORM_OWNER_EMAILS", set())
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_IDS", set())
    with app_module.app.test_request_context("/"):
        app_module.session["user_email"] = "demo@example.org"
        app_module.session["user_role"] = "Admin"
        app_module.session["user_id"] = demo_ID
        assert app_module._is_admin_user() is True
        assert app_module._is_platform_owner() is False


def test_personal_comum_nao_aprova_cadastro(monkeypatch):
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_EMAILS", set())
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_IDS", set())
    with app_module.app.test_request_context("/"):
        app_module.session["user_email"] = "outro@example.org"
        app_module.session["user_role"] = "Personal Trainer"
        app_module.session["user_id"] = OUTRO_ID
        assert app_module._is_admin_user() is False


def test_aprovar_cadastro_recusa_post_de_personal_comum(client, monkeypatch):
\

    monkeypatch.setattr(app_module, "PLATFORM_OWNER_EMAILS", set())
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_IDS", set())
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_update",
        lambda t, i, p: gravacoes.append((t, i)) or {"ok": True, "data": [], "error": None},
    )
    _login_outro(client)

    resposta = client.post("/configuracoes/usuarios/p-candidato/aprovar", data={"csrf_token": "test-token"})

    assert resposta.status_code == 302
    assert gravacoes == []


def test_personal_nao_ve_aluno_de_outro_personal(client, monkeypatch):
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_EMAILS", set())
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_IDS", set())
    _login_demo(client)
    with app_module.app.test_request_context("/"):
        app_module.session["user_email"] = "demo@example.org"
        app_module.session["user_role"] = "Personal Trainer"
        app_module.session["user_id"] = demo_ID

        assert app_module._student_visible_to_current_personal(ALUNO_DO_demo) is True
        assert app_module._student_visible_to_current_personal(ALUNO_DO_OUTRO) is False


        assert app_module._student_visible_to_current_personal(ALUNO_ORFAO) is False


def test_dono_da_plataforma_ve_os_alunos_dos_dois(monkeypatch):
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_EMAILS", {"dono@example.org"})
    monkeypatch.setattr(app_module, "PLATFORM_OWNER_IDS", set())
    with app_module.app.test_request_context("/"):
        app_module.session["user_email"] = "dono@example.org"
        app_module.session["user_role"] = "Personal Trainer"
        app_module.session["user_id"] = DONO_ID

        assert app_module._student_visible_to_current_personal(ALUNO_DO_demo) is True
        assert app_module._student_visible_to_current_personal(ALUNO_DO_OUTRO) is True
        assert app_module._student_visible_to_current_personal(ALUNO_ORFAO) is True


HORARIO_DO_demo = {
    "id": "ag-demo", "profissional_id": demo_ID, "aluno_id": "",
    "status_classe": "disponivel", "inicio_iso": "2026-09-10T08:00", "titulo": "Livre",
}
HORARIO_DO_OUTRO = {
    "id": "ag-outro", "profissional_id": OUTRO_ID, "aluno_id": "",
    "status_classe": "disponivel", "inicio_iso": "2026-09-10T09:00", "titulo": "Livre",
}


def _aluno_com_personal(monkeypatch, personal_id=demo_ID):
    monkeypatch.setattr(app_module, "_current_student_row", lambda: dict(ALUNO_DO_demo))
    monkeypatch.setattr(app_module, "_current_student_personal_id", lambda: personal_id)


def test_aluno_so_ve_horario_livre_do_proprio_personal(client, monkeypatch):
    _login_aluno(client)
    _aluno_com_personal(monkeypatch)
    monkeypatch.setattr(app_module, "_schedule_rows", lambda: [HORARIO_DO_demo, HORARIO_DO_OUTRO])
    monkeypatch.setattr(app_module, "_student_context", lambda pagina: {"aluno_nome": "Ana", "aluno_id": ALUNO_A})

    with app_module.app.test_request_context("/"):
        visiveis = [
            item for item in app_module._schedule_rows()
            if app_module._belongs_to_student_personal(item, demo_ID)
        ]

    assert [item["id"] for item in visiveis] == ["ag-demo"]


def test_aluno_nao_marca_aula_na_agenda_de_outro_personal(client, monkeypatch):
    _login_aluno(client)
    _aluno_com_personal(monkeypatch)
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_select_one",
        lambda table, row_id: {"ok": True, "data": dict(HORARIO_DO_OUTRO), "error": None},
    )
    monkeypatch.setattr(
        app_module, "_update",
        lambda t, i, p: gravacoes.append((t, i)) or {"ok": True, "data": [], "error": None},
    )

    resposta = client.post("/agenda/marcar", data={"csrf_token": "test-token", "horario_id": "ag-outro"})

    assert resposta.status_code == 302
    assert gravacoes == []


def test_aluno_nao_marca_horario_ja_ocupado(client, monkeypatch):

    _login_aluno(client)
    _aluno_com_personal(monkeypatch)
    ocupado = dict(HORARIO_DO_demo, aluno_id="aluno-z")
    gravacoes = []
    monkeypatch.setattr(app_module, "_select_one", lambda t, i: {"ok": True, "data": ocupado, "error": None})
    monkeypatch.setattr(
        app_module, "_update",
        lambda t, i, p: gravacoes.append((t, i)) or {"ok": True, "data": [], "error": None},
    )

    resposta = client.post("/agenda/marcar", data={"csrf_token": "test-token", "horario_id": "ag-demo"})

    assert resposta.status_code == 302
    assert gravacoes == []


def test_aluno_marca_horario_do_proprio_personal(client, monkeypatch):

    _login_aluno(client)
    _aluno_com_personal(monkeypatch)
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_select_one",
        lambda t, i: {"ok": True, "data": dict(HORARIO_DO_demo), "error": None},
    )
    monkeypatch.setattr(
        app_module, "_update",
        lambda t, i, p: gravacoes.append((t, i, p)) or {"ok": True, "data": [], "error": None},
    )
    monkeypatch.setattr(app_module, "_schedule_rows", lambda: [dict(HORARIO_DO_demo, aluno_id=ALUNO_A)])
    monkeypatch.setattr(app_module, "_notify_student_booked_class_safely", lambda *a, **k: None)

    client.post("/agenda/marcar", data={"csrf_token": "test-token", "horario_id": "ag-demo"})

    assert len(gravacoes) == 1
    assert gravacoes[0][1] == "ag-demo"
    assert gravacoes[0][2]["aluno_id"] == ALUNO_A


def test_contatos_do_aluno_sao_so_o_proprio_personal(client, monkeypatch):
\

    _login_aluno(client)
    monkeypatch.setattr(app_module, "_current_student_row", lambda: dict(ALUNO_DO_demo))
    monkeypatch.setattr(app_module, "_current_student_personal_id", lambda: demo_ID)
    monkeypatch.setattr(app_module, "_optional_rows", lambda table, **kw: [])
    monkeypatch.setattr(
        app_module, "_user_by_id",
        lambda uid: {"id": demo_ID, "nome": "demo Bezzi", "email": "demo@example.org"} if uid == demo_ID else {},
    )

    with app_module.app.test_request_context("/"):
        contexto = app_module._messages_for_student(None)

    assert [c["id"] for c in contexto["contatos"]] == [demo_ID]


def test_aluno_nao_envia_mensagem_para_personal_de_outro(client, monkeypatch):
    _login_aluno(client)
    monkeypatch.setattr(app_module, "_current_student_row", lambda: dict(ALUNO_DO_demo))
    monkeypatch.setattr(app_module, "_student_contact_personal_ids", lambda: [demo_ID])
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_insert",
        lambda t, p: gravacoes.append((t, p)) or {"ok": True, "data": [], "error": None},
    )

    resposta = client.post(
        "/aluno/mensagens/enviar",
        data={"csrf_token": "test-token", "contato_id": OUTRO_ID, "aluno_id": ALUNO_A, "mensagem": "oi"},
    )

    assert resposta.status_code == 302
    assert gravacoes == []


def test_aluno_nao_escreve_em_nome_de_outro_aluno(client, monkeypatch):

    _login_aluno(client)
    monkeypatch.setattr(app_module, "_current_student_row", lambda: dict(ALUNO_DO_demo))
    monkeypatch.setattr(app_module, "_student_contact_personal_ids", lambda: [demo_ID])
    monkeypatch.setattr(app_module, "_student_context", lambda p: {"aluno_nome": "Ana"})
    monkeypatch.setattr(app_module, "_notify_new_message_safely", lambda *a, **k: None)
    monkeypatch.setattr(app_module, "_user_by_id", lambda uid: {})
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_insert",
        lambda t, p: gravacoes.append(p) or {"ok": True, "data": [], "error": None},
    )

    client.post(
        "/aluno/mensagens/enviar",
        data={"csrf_token": "test-token", "contato_id": demo_ID, "aluno_id": ALUNO_B, "mensagem": "oi"},
    )

    assert len(gravacoes) == 1
    assert gravacoes[0]["aluno_id"] == ALUNO_A


def _so_meus_alunos(monkeypatch):
    monkeypatch.setattr(
        app_module, "_owned_student_or_none",
        lambda i: dict(ALUNO_DO_demo) if i == ALUNO_A else None,
    )


def test_status_de_aluno_alheio_nao_altera_nada(client, monkeypatch):
\

    _login_demo(client)
    _so_meus_alunos(monkeypatch)
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_update",
        lambda t, i, p: gravacoes.append((t, i)) or {"ok": True, "data": [], "error": None},
    )
    monkeypatch.setattr(app_module, "_aplicar_movimentacao_drive", lambda *a, **k: gravacoes.append(("drive", a)))

    resposta = client.post(f"/alunos/{ALUNO_B}/status", data={"csrf_token": "test-token", "status": "inativo"})

    assert resposta.status_code == 302
    assert gravacoes == []


def test_toggle_de_aluno_alheio_nao_altera_nada(client, monkeypatch):
    _login_demo(client)
    _so_meus_alunos(monkeypatch)
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_update",
        lambda t, i, p: gravacoes.append((t, i)) or {"ok": True, "data": [], "error": None},
    )
    monkeypatch.setattr(app_module, "_aplicar_movimentacao_drive", lambda *a, **k: None)

    resposta = client.post(f"/alunos/{ALUNO_B}/toggle-status", data={"csrf_token": "test-token"})

    assert resposta.status_code == 302
    assert gravacoes == []


def test_personal_nao_manda_mensagem_para_aluno_alheio(client, monkeypatch):
    _login_demo(client)
    _so_meus_alunos(monkeypatch)
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_insert",
        lambda t, p: gravacoes.append(p) or {"ok": True, "data": [], "error": None},
    )

    resposta = client.post(
        "/mensagens/enviar",
        data={"csrf_token": "test-token", "contato_id": ALUNO_B, "mensagem": "oi"},
    )

    assert resposta.status_code == 302
    assert gravacoes == []


def test_dono_da_conversa_vem_da_sessao_e_nao_do_formulario(client, monkeypatch):
    _login_demo(client)
    _so_meus_alunos(monkeypatch)
    monkeypatch.setattr(app_module, "_students", lambda: [dict(ALUNO_DO_demo)])
    monkeypatch.setattr(app_module, "_notify_new_message_safely", lambda *a, **k: None)
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_insert",
        lambda t, p: gravacoes.append(p) or {"ok": True, "data": [], "error": None},
    )

    client.post(
        "/mensagens/enviar",
        data={
            "csrf_token": "test-token",
            "contato_id": ALUNO_A,
            "profissional_id": OUTRO_ID,
            "mensagem": "oi",
        },
    )

    assert len(gravacoes) == 1
    assert gravacoes[0]["profissional_id"] == demo_ID


def test_nao_exclui_mensagem_de_conversa_alheia(client, monkeypatch):
\

    _login_demo(client)
    _so_meus_alunos(monkeypatch)
    mensagem_do_outro = {"id": "m1", "aluno_id": ALUNO_B, "autor": "Personal", "texto": "x"}
    monkeypatch.setattr(app_module, "_select_one", lambda t, i: {"ok": True, "data": mensagem_do_outro, "error": None})
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_delete",
        lambda t, i: gravacoes.append((t, i)) or {"ok": True, "data": [], "error": None},
    )

    resposta = client.post("/mensagens/m1/excluir", data={"csrf_token": "test-token"})

    assert resposta.status_code == 302
    assert gravacoes == []


def test_exclui_a_propria_mensagem(client, monkeypatch):
    _login_demo(client)
    _so_meus_alunos(monkeypatch)
    minha = {"id": "m2", "aluno_id": ALUNO_A, "autor": "Personal", "texto": "x"}
    monkeypatch.setattr(app_module, "_select_one", lambda t, i: {"ok": True, "data": minha, "error": None})
    gravacoes = []
    monkeypatch.setattr(
        app_module, "_delete",
        lambda t, i: gravacoes.append((t, i)) or {"ok": True, "data": [], "error": None},
    )

    client.post("/mensagens/m2/excluir", data={"csrf_token": "test-token"})

    assert gravacoes == [(app_module.TABLE_MENSAGENS, "m2")]


def test_arquivo_do_drive_de_pasta_alheia_e_bloqueado(client, monkeypatch):

    _login_demo(client)
    monkeypatch.setattr(app_module, "_owned_student_drive_folder_ids", lambda: {"pasta-do-demo"})
    monkeypatch.setattr(app_module, "_load_student_drive_files_cache", lambda: {
        "folders": {"pasta-do-outro": [{"id": "arq-alheio"}], "pasta-do-demo": [{"id": "arq-meu"}]}
    })

    with app_module.app.test_request_context("/"):
        assert app_module._drive_file_in_owned_student_folder("arq-alheio") is False
        assert app_module._drive_file_in_owned_student_folder("arq-meu") is True


def test_drive_confere_a_pasta_pela_api_quando_ha_servico(client, monkeypatch):
    class _Files:
        def get(self, **kwargs):
            class _Req:
                def execute(_self):
                    return {"id": kwargs["fileId"], "parents": ["pasta-do-outro"]}
            return _Req()

    class _Service:
        def files(self):
            return _Files()

    _login_demo(client)
    monkeypatch.setattr(app_module, "_owned_student_drive_folder_ids", lambda: {"pasta-do-demo"})

    with app_module.app.test_request_context("/"):
        assert app_module._drive_file_in_owned_student_folder("arq-x", _Service()) is False


def test_email_cai_para_smtp_quando_resend_nao_esta_configurado(monkeypatch):
    monkeypatch.setattr(
        app_module, "send_email",
        lambda *a, **k: {"ok": False, "skipped": True, "error": "Resend nao configurado."},
    )
    enviados = []
    monkeypatch.setattr(
        app_module, "_send_email",
        lambda destino, assunto, texto, html=None: enviados.append(destino) or {"ok": True, "error": ""},
    )

    with app_module.app.test_request_context("/"):
        resultado = app_module._deliver_email("ana@x", "Assunto", "Titulo", "Corpo")

    assert resultado["ok"] is True
    assert enviados == ["ana@x"]


def test_email_nao_usa_smtp_quando_o_resend_funciona(monkeypatch):
    monkeypatch.setattr(app_module, "send_email", lambda *a, **k: {"ok": True, "status": 200})
    monkeypatch.setattr(
        app_module, "_send_email",
        lambda *a, **k: pytest.fail("SMTP nao devia ser chamado com Resend funcionando"),
    )

    with app_module.app.test_request_context("/"):
        assert app_module._deliver_email("ana@x", "Assunto", "Titulo", "Corpo")["ok"] is True


def test_email_reporta_falha_quando_os_dois_caminhos_falham(monkeypatch):
    monkeypatch.setattr(
        app_module, "send_email",
        lambda *a, **k: {"ok": False, "error": "Resend nao configurado."},
    )
    monkeypatch.setattr(
        app_module, "_send_email",
        lambda *a, **k: {"ok": False, "error": "SMTP recusou a conexao."},
    )

    with app_module.app.test_request_context("/"):
        resultado = app_module._deliver_email("ana@x", "Assunto", "Titulo", "Corpo")

    assert resultado["ok"] is False
    assert "SMTP" in resultado["error"]


def test_redefinicao_de_senha_chega_pelo_smtp(monkeypatch):

    monkeypatch.setattr(
        app_module, "send_email",
        lambda *a, **k: {"ok": False, "skipped": True, "error": "Resend nao configurado."},
    )
    enviados = []
    monkeypatch.setattr(
        app_module, "_send_email",
        lambda destino, assunto, texto, html=None: enviados.append((destino, assunto)) or {"ok": True, "error": ""},
    )

    with app_module.app.test_request_context("/"):
        resultado = app_module._send_password_reset_email({"nome": "Ana", "email": "ana@x"}, "token-123")

    assert resultado["ok"] is True
    assert enviados and enviados[0][0] == "ana@x"

