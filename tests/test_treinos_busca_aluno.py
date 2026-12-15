\
\
\
\


import re

import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


ANA = {"id": "al-ana", "nome": "Ana", "email": "ana@exemplo.com", "status": "Ativo"}
BRUNO = {"id": "al-bruno", "nome": "Bruno", "email": "bruno@exemplo.com", "status": "Ativo"}


@pytest.fixture
def tela(client, monkeypatch):
    with client.session_transaction() as sess:
        sess["user_id"] = "personal-1"
        sess["user_email"] = "personal@exemplo.com"
        sess["user_nome"] = "Personal de Teste"
        sess["user_role"] = "Personal Trainer"
        sess["_csrf_token"] = "csrf-de-teste"
    monkeypatch.setattr(app_module, "_students", lambda: [ANA, BRUNO])
    monkeypatch.setattr(app_module, "_trainings", lambda aluno_id=None: [])
    monkeypatch.setattr(app_module, "_exercicios_concluidos", lambda aluno_id, treino_id: set())
    monkeypatch.setattr(app_module, "_exercises", lambda: [])
    monkeypatch.setattr(app_module, "_treino_history", lambda aluno_id=None: [])
    monkeypatch.setattr(app_module, "_load_rows", lambda *args, **kwargs: [])
    return client


def _itens_da_lista(html):
    lista = html.split('class="treinos-list"', 1)[1].split("</section>", 1)[0]
    return re.findall(r'<a class="treinos-list-item[^>]*>', lista)


def test_com_aluno_selecionado_lista_tem_todos_os_alunos_para_a_busca(tela):
    html = tela.get("/treinos?aluno_id=al-ana").get_data(as_text=True)

    itens = _itens_da_lista(html)
    ana = next(item for item in itens if "aluno_id=al-ana" in item)
    bruno = next((item for item in itens if "aluno_id=al-bruno" in item), None)

    assert bruno is not None, "o outro aluno precisa estar na pagina para a busca encontra-lo"
    assert 'data-default-hidden="1"' in bruno and "display: none" in bruno
    assert "is-active" in ana and "data-default-hidden" not in ana


def test_sem_aluno_selecionado_todos_aparecem(tela):
    html = tela.get("/treinos").get_data(as_text=True)

    itens = _itens_da_lista(html)
    assert len(itens) == 2
    assert all("data-default-hidden" not in item for item in itens)
