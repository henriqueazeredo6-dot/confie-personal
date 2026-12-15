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


PAGINA = app_module._SELECT_PAGE_SIZE


class _FakeSupabase:


    def __init__(self, total):
        self.linhas = [{"id": f"linha-{i}"} for i in range(total)]
        self.intervalos = []
        self._range = None

    def table(self, _nome):
        return self

    def select(self, _cols):
        return self

    def eq(self, _campo, _valor):
        return self

    def order(self, _campo, desc=False):
        return self

    def limit(self, _n):
        return self

    def range(self, inicio, fim):
        self._range = (inicio, fim)
        self.intervalos.append((inicio, fim))
        return self

    def execute(self):
        if self._range is None:

            return type("R", (), {"data": self.linhas[:PAGINA]})()
        inicio, fim = self._range
        self._range = None
        return type("R", (), {"data": self.linhas[inicio : fim + 1]})()


@pytest.fixture
def banco_grande(monkeypatch):

    fake = _FakeSupabase(2350)
    monkeypatch.setattr(app_module, "_admin_client", lambda: fake)
    monkeypatch.setattr(app_module, "_ready", lambda: True)
    return fake


def test_load_rows_traz_a_tabela_inteira(banco_grande):
    linhas = app_module._load_rows("tb_treino")

    assert len(linhas) == 2350
    assert linhas[-1]["id"] == "linha-2349"


def test_optional_rows_traz_a_tabela_inteira(banco_grande):
    linhas = app_module._optional_rows("tb_plano")

    assert len(linhas) == 2350


def test_leitura_pede_uma_pagina_de_cada_vez(banco_grande):
    app_module._load_rows("tb_agenda")

    assert banco_grande.intervalos == [(0, 999), (1000, 1999), (2000, 2999)]


def test_tabela_pequena_faz_uma_requisicao_so(monkeypatch):

    fake = _FakeSupabase(12)
    monkeypatch.setattr(app_module, "_admin_client", lambda: fake)
    monkeypatch.setattr(app_module, "_ready", lambda: True)

    linhas = app_module._load_rows("tb_aluno")

    assert len(linhas) == 12
    assert len(fake.intervalos) == 1


def test_biblioteca_de_exercicios_passa_de_mil(monkeypatch):

    fake = _FakeSupabase(1400)
    monkeypatch.setattr(app_module, "_admin_client", lambda: fake)
    monkeypatch.setattr(app_module, "_ready", lambda: True)
    monkeypatch.setattr(app_module, "_optional_rows", lambda t, **k: [])

    with app_module.app.test_request_context("/"):
        exercicios = app_module._exercises()

    assert len(exercicios) == 1400
