<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="confie-lockup-dark.svg">
    <img src="confie-lockup-light.svg" width="300" alt="Confie Personal">
  </picture>
</p>

# Confie Personal · Gestão de treinos e alunos

Aplicação web para personal trainers e alunos. O profissional monta o treino, acompanha a execução e controla os pagamentos. Pelo celular, o aluno consulta a ficha, registra as séries e acompanha a evolução.

**Python · Flask · PostgreSQL via Supabase · Jinja · JavaScript · PWA**

## Conheça as telas

Todas as capturas foram geradas em ambiente local com nomes, contatos, treinos e pagamentos fictícios.

![Página inicial do Confie Personal com opções de cadastro e acesso](docs/inicio.png)

### Painel do personal

O painel reúne a quantidade de alunos e os check-ins registrados pelo profissional e pelos alunos. Os atalhos permitem cadastrar um aluno, criar um treino ou agendar uma aula.

![Painel do personal com indicadores e ações rápidas](docs/dashboard.png)

### Gestão de alunos

O profissional pode buscar por nome ou e-mail, filtrar por situação e consultar o objetivo e o plano de cada aluno.

![Lista de alunos fictícios com planos, objetivos e controles de acesso](docs/alunos.png)

### Biblioteca de exercícios

Antes de montar uma ficha, o personal pode buscar exercícios pelo nome e consultar o grupo muscular, a dificuldade e a descrição de cada movimento. Os oito exemplos foram cadastrados sem fotos ou vídeos.

![Biblioteca com busca e cartões de exercícios organizados por nome](docs/biblioteca.png)

### Criação de treinos

O personal monta o Treino A de Lia Prado com quatro exercícios. Em cada um, define séries, repetições, carga e descanso. As setas permitem mudar a ordem dos exercícios.

![Formulário de criação do Treino A com quatro exercícios de membros superiores](docs/criacao.png)

### Agenda

O personal consulta os próximos compromissos e os lembretes de aula. Para iniciar uma sessão, seleciona o aluno e o treino na própria agenda.

![Agenda com o Treino A selecionado para Lia Prado e a lista de compromissos](docs/agenda.png)

### Execução do treino pelo aluno

No celular, Lia registra as séries e acompanha o tempo da sessão. Na captura, ela concluiu o primeiro dos quatro exercícios do Treino A. A área de vídeo está vazia porque o exercício de demonstração não tem mídia cadastrada.

<p align="center">
  <img src="docs/execucao.png" width="340" alt="Treino em andamento no celular com cronômetro e três séries de supino concluídas">
</p>

### Avaliações físicas

O painel reúne as medidas da avaliação selecionada e o histórico da aluna. O personal pode consultar os registros anteriores e exportar a avaliação em PDF.

![Avaliação física fictícia com indicadores de composição corporal e três registros mensais](docs/avaliacoes.png)

### Evolução do aluno

Ao selecionar Lia, o personal vê o objetivo de hipertrofia, os indicadores mais recentes e as datas das três avaliações realizadas entre outubro e dezembro.

![Painel de evolução com peso, gordura corporal, altura e histórico de avaliações](docs/evolucao.png)

### Mensagens

Na conversa de exemplo, Lia conta como registrou as cargas e as séries do Treino A. O personal pode buscar outros alunos na lista de contatos sem sair da tela.

![Conversa fictícia entre Alex e Lia sobre o registro do treino](docs/mensagens.png)

### Relatórios

O personal escolhe o aluno e o período para gerar um PDF com os dados do sistema. Na opção manual, pode descrever os objetivos, a frequência e as mudanças observadas durante o acompanhamento.

![Geração automática e formulário manual de relatório de outubro a dezembro de 2026](docs/relatorios.png)

### Financeiro

No exemplo de dezembro, nove pagamentos somam R$ 2.160 e três parcelas de R$ 240 seguem pendentes. A tela também reúne os lembretes de mensalidade.

![Extrato mensal com valores recebidos, pendências e histórico de pagamentos](docs/financeiro.png)

### Portal do aluno

O aluno consulta a frequência mensal e o tempo total de treino. Cada registro mostra o treino realizado, a data e a duração.

![Histórico de check-ins do aluno no computador](docs/checkins.png)

<details>
<summary><strong>Ver a mesma tela no celular</strong></summary>

<p align="center">
  <img src="docs/mobile-checkins.png" width="340" alt="Histórico de check-ins no celular com navegação inferior">
</p>

</details>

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
