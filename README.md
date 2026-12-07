# claude-qa-setup

Setup do Claude Code para trabalho de **QA** (testes manuais e automação) e projetos de dados,
num notebook Windows. Instala skills, agents, commands e rules escolhidos a dedo, um
`CLAUDE.md` global, um hook que barra commit com segredo e o fluxo de sessão
`/resume` + `/end-session`, que guarda o contexto num vault Obsidian **só local**.

## Pré-requisitos

- **Claude Code** (CLI ou extensão do VS Code) já logado.
- **Git for Windows**, que traz o Git Bash que o Claude Code usa no Windows.
- **Python 3.8+**: confira com `py -3 --version`. Se não houver, instale pela central de
  software da empresa ou com `winget install Python.Python.3.12`.

## Instalar

No PowerShell (o terminal padrão do VS Code no Windows):

```powershell
git clone https://github.com/Patrickfgf/claude-qa-setup.git "$HOME\claude-qa-setup"
cd "$HOME\claude-qa-setup"
py -3 install.py --dry-run   # mostra o que vai fazer, sem escrever nada
py -3 install.py
```

Depois, **reinicie o Claude Code**. Para testar, abra um projeto e rode `/resume`
(na primeira vez ele avisa que ainda não há log; o primeiro `/end-session` cria).

> Não mova a pasta depois de instalar: `~/.claude/scripts` e os skills `resume` e
> `end-session` são links para ela. Se mover, rode `py -3 install.py` de novo.

## O que o `install.py` faz

Primeiro confere tudo (packs pedidos, `settings.json` legível, git no PATH). Se algo falhar,
para sem escrever nada. Depois:

1. **Copia** `skills/`, `agents/`, `commands/`, `rules/` e `config/CLAUDE.md` para `~/.claude`.
   Arquivo que você editou lá, ou que já existia, vai antes para
   `~/.claude/backups/install-<data>/`. São cópias, então o que você muda em `~/.claude` não
   volta para este repo.
2. **Liga** `~/.claude/scripts`, `skills/resume` e `skills/end-session` a este repo (junction no
   Windows). Assim um `git pull` aqui atualiza o fluxo de sessão.
3. **Mescla** `config/settings.base.json` no seu `~/.claude/settings.json` (os seus valores
   ganham; listas são somadas; backup em `settings.json.bak-<data>`), e adiciona os hooks
   `secret_guard` (antes de cada comando Bash) e `SessionEnd` (auto-log da sessão).
4. **Cria** `~/obsidian-brain` como repositório git **sem remote**. Um vault que já existe nunca
   é alterado; se ele tiver remote, você é avisado.

Rodar de novo é seguro: o que não mudou não é tocado.

## Packs opcionais

Fora do padrão para não inflar o contexto. Instale só o que o projeto usa:

| Pack | Conteúdo |
|---|---|
| `ts-react` | testes e padrões de React/TypeScript/Vite, reviewers de TS e React, `/build-fix`, `/react-review`, `/react-test` |
| `django-fastapi` | padrões de Django e FastAPI; segurança, TDD e verificação de Django; reviewers e `/fastapi-review` |
| `jira` | skill e comando `/jira` (Jira da empresa via MCP ou REST) |
| `docker` | padrões de Docker, agents `docker-expert` e `devops-engineer` |
| `data-advanced` | agents `data-engineer` e `data-scientist` |
| `extras` | depurador interativo (DAP), testes E2E de app desktop Windows, plano de capability |

```powershell
py -3 install.py --with jira docker   # define a lista inteira de packs
py -3 install.py                      # sem --with: mantém os packs da última vez
py -3 install.py --with none          # remove todos os packs
```

Um pack que sai da lista tem os arquivos dele removidos de `~/.claude`; o que você tinha
editado vai antes para `~/.claude/backups/install-<data>/`.

## O que vem no padrão

- **Skills**: TDD, testes em Python, E2E com Playwright (`playwright-skill`, `e2e-testing`,
  `webapp-testing`, `browser-qa`), acessibilidade, regressão, verificação antes de entregar,
  revisão de segurança, padrões de API, Postgres e MySQL, migrations, tratamento de erros,
  onboarding em codebase, git.
- **Agents**: `qa-expert`, `test-automator`, `e2e-runner`, `tdd-guide`, `code-reviewer`,
  `python-reviewer`, `security-reviewer`, `debugger`, `error-detective`, `sql-pro`,
  `data-analyst`, `planner`, `architect` e outros (veja `agents/`). Só o `architect` usa Opus;
  os demais usam Sonnet.
- **Commands**: `/plan`, `/code-review`, `/python-review`, `/test-coverage`, `/red` (fase RED do
  TDD), `/eda`, `/sql-review`, `/notebook-review`, `/postmortem`, `/why-this`, `/aside`.
- **Rules**: comuns (estilo, testes, segurança, git e revisão, entre outras), Python,
  segurança e testes de TypeScript, e performance web.

## Segurança e privacidade

- O vault é **só local**. Nada de remote: dado da empresa não sai da máquina.
- `secret_guard` roda antes de todo `git commit` feito pelo Claude:
  - **bloqueia** quando o commit leva arquivo de segredo (`.env`, `*.pem`, `*.key`, chave privada)
    ou token de alta confiança (AWS, GitHub, Slack, Stripe live, Anthropic);
  - **pergunta** quando acha senha escrita no código, que em QA costuma ser dado de teste;
  - **pergunta** também quando não consegue entender o comando.

  Ele nunca repete o valor do segredo na mensagem.
- `settings.base.json` só libera `git status` sem perguntar. `pytest` fica de fora de propósito: ele
  executa o `conftest.py` de qualquer repo, então libere por projeto em `.claude/settings.json`.
- As regras de `settings.base.json` negam leitura de `.env`, `*.pem` e `*.key` e comandos
  destrutivos (`rm -rf`, `git push --force`, `git reset --hard`, ...). São regras por
  **prefixo** do comando: uma rede contra acidente, não uma barreira (`rm -r -v -f` passa).
- Este repo é público. Não faça push a partir do notebook da empresa.

## Plugins e MCP (opcional, se a TI permitir)

O setup funciona sem plugin nem MCP; alguns skills (os de navegador, por exemplo) rendem mais
com eles. Se a conta da empresa permitir:

- **MCP DuckDB**, para consultar CSV/Parquet local com SQL (precisa do `uv`):
  ```powershell
  claude mcp add --scope user duckdb -- uvx --python 3.12 mcp-server-motherduck --db-path :memory: --read-write
  ```
- **Plugins** (comando `/plugin`): Playwright MCP e chrome-devtools-mcp, para dirigir o
  navegador; superpowers, para os fluxos de TDD e depuração.

## Atualizar

```powershell
cd "$HOME\claude-qa-setup"; git pull; py -3 install.py
```

O `/resume` já faz um fast-forward deste repo quando ele está limpo. Se ele avisar que
avançou, rode `py -3 install.py` para copiar os itens novos.

## Desfazer

- Backups: `~/.claude/backups/install-*` (itens), `~/.claude/backups/link-*` (o que havia no
  lugar dos links) e `~/.claude/settings.json.bak-*`.
- Os links se removem **sem apagar o alvo** com
  `cmd /c rmdir "%USERPROFILE%\.claude\scripts"` (o mesmo vale para `skills\resume` e
  `skills\end-session`). Não use `Remove-Item -Recurse` num junction: ele pode apagar o
  conteúdo da pasta de destino.

## Testes

```powershell
py -3 -m pip install pytest
py -3 -m pytest tests
```

## Origem do conteúdo

A maior parte dos skills, agents, commands e rules vem de projetos open source (MIT e
Apache-2.0), adaptados para funcionar sem os plugins e serviços originais. Veja
[`third_party/README.md`](third_party/README.md).
