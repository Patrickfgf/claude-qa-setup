---
name: resume
description: Use ao iniciar uma sessão de trabalho num projeto pra reorientar o assistente sobre o estado atual e perguntar por onde começar. Lê ~/obsidian-brain/logs/{projeto}/_open-todos.md (TODOs acumulados entre sessões) + último daily log + commits/working tree/vault deltas desde o último log, exibe um briefing E pergunta ao usuário qual TODO atacar antes de agir. Triggers em `/resume`, `/resume {projeto}`, "retoma X", "onde parei em X", "começar X", "continuar X".
---

# resume

Reorienta o assistente sobre o estado de um projeto no início de uma sessão: TODOs acumulados de sessões anteriores + contexto recente (último daily log) + delta desde então (commits, working tree sujo, notas no vault). Exibe o briefing pro usuário, pergunta por onde começar, e — após escolha do usuário — ataca a tarefa.

A Skill é executada DENTRO da sessão nova (não gera prompt pra colar em outro lugar). Quem roda `/resume` é o assistente que vai trabalhar.

## Quando invocar

- Usuário digita `/resume` ou `/resume {projeto}`
- Usuário diz "retoma {projeto}", "onde parei em {projeto}", "começar {projeto}", "continuar {projeto}"

## Inputs

- Argumento posicional opcional: nome do projeto. Ex: `/resume meu-projeto`. Se omitido, usa `session_end_log.py --project-name`: o `.brain-project` mais próximo subindo até a raiz do repo (1ª linha não vazia; `#` comenta) e, na falta dele, o nome da pasta raiz do repo.
  > Por que o marker existe: o mesmo repo clonado como `Documents\Alpha` num PC e `Documents/alpha-notes` no outro gerou **duas** pastas de log/memória que divergiram por 6 semanas sem aviso. O marker viaja no git, então os dois PCs concordam no nome.

## Execução passo a passo

### 0. Sincronizar o brain

Roda ANTES de ler qualquer arquivo. Com remote, sem isso você lê um `_open-todos.md`
desatualizado e trabalha em cima de estado velho — o pior modo de falha desse sistema,
porque é silencioso.

**Vault sem remote (o padrão deste setup):** o vault de trabalho fica só nesta máquina, de
propósito — log de sessão com nome de sistema, bug e commit da empresa não sai dela. Aí o
`sync` só commita local e imprime `sync: sem remote 'origin'; ...`. Isso é o esperado: não
repita como aviso e **nunca adicione um remote** ao vault sem o usuário pedir.

Mesmo script da step 9 do `/end-session` e do hook `SessionEnd`: `brain_sync.py`.
Regra de ouro: **nunca aborte o `/resume` por causa de sync**. Ler estado local velho é
ruim, mas não conseguir retomar o projeto é pior. O script sempre sai 0.

```bash
# O primeiro Python que RODA (no Windows, python3 pode ser o stub da Microsoft Store).
PYBIN="$(for c in python3 python py; do command -v "$c" >/dev/null 2>&1 && "$c" -c '' >/dev/null 2>&1 && { command -v "$c"; break; }; done)"
[ -n "$PYBIN" ] && "$PYBIN" "$HOME/.claude/scripts/brain_sync.py" setup-sync
[ -n "$PYBIN" ] && "$PYBIN" "$HOME/.claude/scripts/brain_sync.py" sync
```

`setup-sync` vem primeiro: `~/.claude/scripts` e os skills `resume`/`end-session` são
**links** para o repo de setup (`$BRAIN_SETUP_DIR`, gravado pelo `install.py`; padrão
`~/claude-code-setup`), então o que roda é aquele checkout. Limpo e atrás, ele avança
(fast-forward) para o que foi publicado no repo; com mudança local não commitada ou não
enviada, só avisa (`setup: AVISO ...`). Ele nunca faz push do repo de setup.
As skills `brainstorming` e `writing-plans` são **copiadas** pelo instalador e não mudam com
o fast-forward: se o `setup-sync` avançou, sugira ao usuário rodar `python3 install.py` de
novo no repo. A status line (`scripts/statusline.py`) vem pelo link e já fica atualizada.

O script commita tudo o que houver de local antes do pull, inclusive edição feita direto
no Obsidian e auto-logs de sessões anteriores. Com a árvore limpa o git faz merge em vez
de stash, e os daily logs de duas máquinas se juntam pelo driver `union` do `.gitattributes`.

Repita ao usuário no briefing, ANTES de ele escolher um TODO, qualquer linha que comece
com `sync: CONFLITO`, `sync: offline`, `sync: RECUSADO`, `sync: ERRO`, `sync: AVISO`
(ex.: o sync em segundo plano do hook falhou) ou `setup: AVISO`. Nesses casos o estado
local pode estar velho. Num `CONFLITO` o script já deixou o repo limpo e diz como resolver;
não tente resolver sozinho, porque o conteúdo é TODO do usuário.

### 0.5. Memória do Claude: nada a importar

A memória de projeto do Claude (`~/.claude/projects/<slug>/memory`) é um **link** para
`~/obsidian-brain/claude-memory/<projeto>/`: o `git pull` da step 0 já a atualizou. O
`brain_sync.py` liga sozinho, a cada sync, o slug aberto pela primeira vez neste PC.

Uma versão antiga rodava aqui `memory_bridge.py import`, que copiava o vault para cada slug
com a data do arquivo como árbitro; cópia dupla de memória causou várias falhas de sync.
**Não rode o import.**

Duas linhas da step 0 falam da memória:
- `sync: memória de <projeto> ligada ao brain`: um slug passou a usar o vault. Basta
  mencionar ao usuário.
- `sync: AVISO (memória): RECUSADO <projeto>`: uma nota existe neste PC numa versão que
  o brain nunca teve, e o brain tem outra. Nada foi mexido nesse projeto: ele fica
  **congelado** (nem ligado, nem exportado, nem importado) até o usuário deixar no brain a
  versão certa. As linhas seguintes trazem o `git diff --no-index` de cada arquivo. Repita
  o aviso no briefing e não escolha a versão sozinho.
- `sync: memória de <projeto> ligada ao brain; versões locais que o brain já tinha ...`:
  cópias locais iguais a versões que o brain já publicou ficaram guardadas fora dele (no
  backup, ou na pasta antiga do link). Não há o que fazer; mencione.

### 1. Resolver projeto e localizar arquivos de estado

```bash
# O nome vem da MESMA função que o hook SessionEnd usa (session_end_log.py --project-name):
# .brain-project mais próximo subindo até a raiz do repo, senão o nome da raiz. Uma regra
# só: com cópias em bash e em Python, uma sessão numa subpasta caía em dois nomes.
PYBIN="$(for c in python3 python py; do command -v "$c" >/dev/null 2>&1 && "$c" -c '' >/dev/null 2>&1 && { command -v "$c"; break; }; done)"
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
HERE="$(pwd -W 2>/dev/null || pwd)"   # Git Bash: C:/... (o Python do Windows não lê /c/...)
PROJECT="${1:-$("$PYBIN" "$HOME/.claude/scripts/session_end_log.py" --project-name "$HERE" 2>/dev/null)}"
PROJECT="${PROJECT:-$(basename "$REPO_ROOT")}"
LOG_DIR="$HOME/obsidian-brain/logs/$PROJECT"
[ -d "$LOG_DIR" ] || { echo "ERRO: sem dir de log pra '$PROJECT'. Rode /end-session primeiro."; exit 1; }
OPEN_TODOS_FILE="$LOG_DIR/_open-todos.md"
LAST_LOG="$(command ls -t "$LOG_DIR"/*.md 2>/dev/null | grep -v '_open-todos.md' | head -1)"
[ -n "$LAST_LOG" ] || { echo "ERRO: sem daily logs em $LOG_DIR"; exit 1; }
LAST_DATE="$(basename "$LAST_LOG" .md)"
echo "Último daily log: $LAST_LOG ($LAST_DATE)"
echo "Open TODOs: $OPEN_TODOS_FILE (existe: $([ -f "$OPEN_TODOS_FILE" ] && echo sim || echo não))"
```

### 2. Ler daily log + open-todos

Use `Read` pra carregar `$LAST_LOG`. Parse o markdown e extraia:

- `feito_hoje` → conteúdo sob `## Feito hoje`
- `decisoes` → conteúdo sob `## Decisões`
- `proximo_passo` → conteúdo sob `## Próximo passo`

Use `Read` pra carregar `$OPEN_TODOS_FILE` se existir. Extraia a lista de bullets sob `# Open TODOs — {PROJECT}` como `open_todos_block` (verbatim, com `aberto em {date}` em cada item). Se o arquivo não existe, use `_(nenhum TODO em aberto — projeto sem histórico de pendências)_`.

### 3. Detectar repo do projeto

Heurística em ordem:

1. Se `basename "$(pwd)"` == `$PROJECT` E `pwd/.git` existe → use `pwd`
2. Senão, cheque `~/Documents/projects/$PROJECT/.git`, `~/Documents/$PROJECT/.git`. Primeiro que existir vence.
3. Se nenhum → pule step 4 silenciosamente.

### 4. Computar delta git desde o último log

Se um repo foi encontrado:

```bash
cd "$REPO"
SINCE="${LAST_DATE}T00:00:00"
GIT_DELTA="$(git log --since="$SINCE" --pretty=format:'- %h %s (%an)')"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
WORKING_TREE="$(git status --short)"
```

Se `GIT_DELTA` está vazio, defina como `"_(nenhum commit desde o último log)_"`.
Se `WORKING_TREE` está vazio, defina como `"_(working tree limpo)_"`.

### 5. Computar delta do vault

Procure `.md` em `~/obsidian-brain/01-Projetos/` modificados desde o último log E que mencionem o projeto (case-insensitive):

```bash
VAULT_DELTA=""
while IFS= read -r f; do
    if grep -qi "$PROJECT" "$f" 2>/dev/null; then
        REL=$(echo "$f" | sed "s|$HOME/obsidian-brain/||")
        VAULT_DELTA="$VAULT_DELTA- $REL\n"
    fi
done < <(find "$HOME/obsidian-brain/01-Projetos" -name "*.md" -newer "$LAST_LOG")
[ -z "$VAULT_DELTA" ] && VAULT_DELTA="_(nenhuma nota relevante atualizada)_"
```

### 6. Computar estatísticas dos TODOs em aberto

Parse `open_todos_block` pra extrair:

- `N` → contagem total de bullets `- [ ]` no bloco
- `data_mais_antiga` → menor data encontrada nos sufixos `_aberto em YYYY-MM-DD_`
- `data_mais_recente` → maior data idem

Se `open_todos_block` é o placeholder `"_(nenhum TODO...)_"`, defina `N=0` e omita as datas.

### 7. Exibir briefing pro usuário

Você (assistente) está sendo briefado sobre o projeto que vai trabalhar AGORA. Imprima o bloco abaixo e numere os TODOs em aberto pra facilitar a referência. NÃO diga "prompt pronto pra colar" — você é quem vai agir.

```
Estado do projeto **{PROJECT}** — última sessão registrada {LAST_DATE}.

NA ÚLTIMA SESSÃO
────────────────
Feito:
{feito_hoje}

Decisões:
{decisoes}

Próximo passo planejado:
{proximo_passo}

DESDE ENTÃO
───────────
Commits no repo:
{GIT_DELTA}

Working tree (branch {BRANCH}):
{WORKING_TREE}

Notas atualizadas no vault:
{VAULT_DELTA}

TAREFAS EM ABERTO ({N} acumuladas)
──────────────────────────────────
1. [ ] {TODO 1 texto} — _aberto em {date}_
2. [ ] {TODO 2 texto} — _aberto em {date}_
...
```

Quando `N=0`, substitua a seção TAREFAS EM ABERTO por `_(nenhum TODO acumulado — siga o próximo passo planejado)_`.

### 8. Perguntar e agir

Após o briefing, **pergunte ao usuário por onde começar** com este formato:

```
Por onde quer começar?
- "próximo passo" / "ok" → segue o próximo passo planejado: {primeira frase do proximo_passo}
- número (ex: "1", "3") → ataca o TODO específico da lista
- texto livre → você indica direção/ajuste
```

**PARE e aguarde resposta do usuário.**

Quando o usuário responder:

- Se "ok" / "próximo passo" / "vai" / "manda" → comece a trabalhar no `proximo_passo` planejado. Se ele depender de informação que você não tem (arquivos não lidos, contexto técnico ausente), faça os Reads/Greps necessários ANTES de propor mudanças.
- Se um número (ex: "3") → ataque o TODO #3 da lista. Mesma regra: explore antes de mudar.
- Se texto livre → siga a direção do usuário.

Casos especiais antes de começar:

- Se o working tree está sujo (`WORKING_TREE` não-vazio) E o usuário escolhe atacar um TODO que vai mexer em código, **avise ele** antes ("working tree tem X arquivos modificados — quer commitar/stashear antes de começar?"). Não ignore working tree sujo silenciosamente.
- Se há commits novos no `GIT_DELTA` que o usuário pode não saber (ex: outro dev/máquina pushou), pontue isso na resposta antes de agir.

## Failure modes

- Log dir não existe → sugira rodar `/end-session` no fim da próxima sessão de trabalho.
- Sem daily logs → mesmo que acima.
- Repo git não encontrado → pule git delta silenciosamente; vault delta ainda funciona.
- `~/obsidian-brain/` não existe → falhe ruidosamente.
