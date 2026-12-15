<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="confie-lockup-dark.svg">
    <img src="confie-lockup-light.svg" width="300" alt="Confie Personal">
  </picture>
</p>

# Confie Personal · Gestão de treinos e alunos

Aplicação web para personal trainers e alunos. O profissional monta o treino, acompanha a execução e controla os pagamentos. Pelo celular, o aluno consulta a ficha, registra as séries e acompanha a evolução.

**Python · Flask · PostgreSQL via Supabase · Jinja · JavaScript · PWA**

## Do planejamento ao acompanhamento

| Etapa | Personal | Aluno |
| --- | --- | --- |
| Cadastro | Aprova o acesso e associa um plano | Solicita acesso ao portal |
| Treino | Seleciona exercícios e define séries | Consulta a execução e registra cargas |
| Frequência | Consulta o histórico de check-ins | Registra a sessão realizada |
| Avaliação | Registra medidas e gera relatórios em PDF | Acompanha os resultados |
| Financeiro | Controla parcelas, vencimentos e recebimentos | Consulta pendências |

## Três decisões de implementação

- **Separação entre profissionais.** Os testes em [test_multi_personal.py](tests/test_multi_personal.py) verificam se um profissional consegue acessar registros de outro.
- **Controle da execução.** A [suíte de séries e check-ins](tests/test_series_e_checkin.py) cobre o registro do treino. O sistema distingue a marcação de uma série da conclusão da sessão.
- **Receita por período.** Os [testes financeiros](tests/test_financeiro_calculos.py) exercitam os cálculos de valores recebidos e pendentes em diferentes datas.

## Como explorar a aplicação

Use Python 3.12. No PowerShell, execute os comandos na pasta do projeto.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pytest
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe app.py
~~~

Abra [a página inicial](http://127.0.0.1:5000/). Para examinar os fluxos internos sem uma conta, consulte os testes com dados simulados. A versão de portfólio foi validada com **355 testes**.

O uso completo das áreas autenticadas requer uma instância própria do Supabase com as tabelas da aplicação. O banco, os arquivos dos alunos e as credenciais foram excluídos desta distribuição. O arquivo [.env.example](.env.example) lista as variáveis básicas. Google Calendar, Drive, e-mail e WhatsApp exigem configuração adicional.

## Organização do código

| Caminho | Responsabilidade |
| --- | --- |
| [app.py](app.py) | Rotas Flask, sessões, regras de negócio e relatórios |
| [templates](templates) | Páginas dos dois perfis renderizadas com Jinja |
| [static](static) | Interface responsiva, manifesto e service worker |
| [services](services) e [whatsapp.py](whatsapp.py) | Comunicação por e-mail e WhatsApp |
| [tests](tests) | Testes automatizados com pytest |
