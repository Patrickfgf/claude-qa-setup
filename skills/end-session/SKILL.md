---
name: end-session
description: Use ao final de uma sessão de trabalho num projeto pra extrair Feito/Novos TODOs/Decisões/Próximo passo do transcript da sessão e gravar log estruturado em ~/obsidian-brain/logs/{projeto}/YYYY-MM-DD.md. Mantém também ~/obsidian-brain/logs/{projeto}/_open-todos.md (estado acumulado de pendências entre sessões). Triggers em `/end-session`, "salva contexto", "encerra sessão", "log this session", ou quando o usuário sinaliza fim de trabalho ("até amanhã", "vou parar").
---

# end-session

Encerra a sessão ativa do Claude Code: extrai 4 seções estruturadas do transcript, reconcilia TODOs em aberto contra o trabalho feito hoje (com confirmação humana), e persiste tudo no vault Obsidian.

## Quando invocar

- Usuário digita `/end-session` (com ou sem nome de projeto)
- Usuário diz "salva contexto", "encerra sessão", "log this session", "até amanhã", "vou parar por aqui"
- Usuário está claramente fechando o dia de trabalho num projeto

## Inputs

- Argumento posicional opcional: nome do projeto. Ex: `/end-session meu-projeto`. Se omitido, usa `session_end_log.py --project-name`: o `.brain-project` mais próximo subindo até a raiz do repo (1ª linha não vazia; `#` comenta) e, na falta dele, o nome da pasta raiz do repo. É a MESMA função que o hook `SessionEnd` usa e que o `/resume` chama: uma regra só, senão log e memória bifurcam.

## Execução passo a passo

### 1. Detectar o projeto

```bash
# O primeiro Python que RODA (no Windows, python3 pode ser o stub da Microsoft Store).
PYBIN="$(for c in python3 python py; do command -v "$c" >/dev/null 2>&1 && "$c" -c '' >/dev/null 2>&1 && { command -v "$c"; break; }; done)"
# O nome vem da MESMA função que o hook SessionEnd usa (session_end_log.py --project-name).
# Com cópias da regra em bash e em Python, uma sessão numa subpasta caía em dois nomes.
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
HERE="$(pwd -W 2>/dev/null || pwd)"   # Git Bash: C:/... (o Python do Windows não lê /c/...)
PROJECT="${1:-$("$PYBIN" "$HOME/.claude/scripts/session_end_log.py" --project-name "$HERE" 2>/dev/null)}"
PROJECT="${PROJECT:-$(basename "$REPO_ROOT")}"
echo "Projeto detectado: $PROJECT"
```

Aborte se:

- `$PROJECT` é vazio ou `/`
- `cwd` parece ser um monorepo (heurística: existem múltiplos `.git/` em subdirs, OU existe `packages/`, `apps/`, `services/`, `submodules/` no top-level) E nenhum arg foi passado. Mensagem: `"cwd parece ser um monorepo; passe o nome do subprojeto: /end-session NOME"`.

### 2. Localizar o transcript da sessão atual

```bash
# O Claude Code nomeia o dir de sessões usando o path NATIVO do SO com todo
# caractere [^a-zA-Z0-9] virando '-'.
#   C:\Users\user\Documents\Projeto_Café → C--Users-user-Documents-Projeto-Caf-
# No Git Bash (Windows) `pwd` devolve /c/Users/... (POSIX), o que produziria
# '-c-Users-...' e nunca acharia o dir. Daí o cygpath. Em Linux/macOS não existe
# cygpath e o próprio path já é o nativo.
#
# A RAIZ DO REPO, não o $PWD: numa sessão longa o shell costuma estar numa subpasta, e o
# slug calculado dali não existia; o fallback abaixo então pegava o .jsonl mais recente
# de QUALQUER projeto (auditoria de 26/09/2026). O slug sai do Python, por caractere
# (como o Claude Code): o `sed` num locale não-UTF-8 troca o "é" por DOIS traços.
PYBIN="$(for c in python3 python py; do command -v "$c" >/dev/null 2>&1 && "$c" -c '' >/dev/null 2>&1 && { command -v "$c"; break; }; done)"
BASE_DIR="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
if command -v cygpath >/dev/null 2>&1; then
  NATIVE_BASE="$(cygpath -w "$BASE_DIR" 2>/dev/null || printf '%s' "$BASE_DIR")"
else
  NATIVE_BASE="$BASE_DIR"
fi
ENCODED="$("$PYBIN" -c 'import re,sys; print(re.sub(r"[^a-zA-Z0-9]", "-", sys.argv[1]))' "$NATIVE_BASE" 2>/dev/null)"
SESSION_DIR="$HOME/.claude/projects/$ENCODED"

# Pelo id da sessão, em QUALQUER dir de projeto: o nome <id>.jsonl é único e não depende
# de onde o shell está nem de onde o Claude Code foi aberto.
if [ -n "$CLAUDE_CODE_SESSION_ID" ]; then
  BY_ID="$(command ls "$HOME"/.claude/projects/*/"$CLAUDE_CODE_SESSION_ID".jsonl 2>/dev/null | head -1)"
  [ -n "$BY_ID" ] && SESSION_DIR="$(dirname "$BY_ID")"
fi

# Último recurso: o dir cujo .jsonl foi tocado mais recentemente. Pode ser OUTRO projeto:
# o AVISO abaixo tem que chegar ao usuário.
if [ ! -d "$SESSION_DIR" ]; then
  NEWEST="$(command ls -t "$HOME"/.claude/projects/*/*.jsonl 2>/dev/null | head -1)"
  [ -n "$NEWEST" ] && SESSION_DIR="$(dirname "$NEWEST")"
  echo "AVISO: encoding calculado não existe ($ENCODED) — usando fallback: $SESSION_DIR"
fi
[ -d "$SESSION_DIR" ] || { echo "ERRO: sem dir de sessão (calculado: $ENCODED)"; exit 1; }

# O Claude Code exporta o id da sessão em curso. Use SEMPRE que existir: é o único
# critério exato. O resto abaixo é rede de segurança.
#
# ⚠️ POR QUE NÃO CONFIAR NO mtime (bug real, 27/08/2026): o dir acumula um .jsonl por
# sessão, inclusive as de 30 segundos que o usuário abriu e fechou. Naquele dia três
# arquivos tinham mtime dentro do mesmo minuto e o `ls -t | head -1` devolveu um de
# 22 linhas no lugar da sessão real, de 9.070. O log do dia quase foi escrito a partir
# do transcript errado — e a falha é SILENCIOSA: o subagente resume o que recebe, sem
# como saber que recebeu a sessão errada.
if [ -n "$CLAUDE_CODE_SESSION_ID" ] && [ -f "$SESSION_DIR/$CLAUDE_CODE_SESSION_ID.jsonl" ]; then
  SESSION_FILE="$SESSION_DIR/$CLAUDE_CODE_SESSION_ID.jsonl"
  PICKED="CLAUDE_CODE_SESSION_ID (exato)"
else
  # Fallback: o .jsonl cujo ÚLTIMO EVENTO é o mais recente. O timestamp interno é mais
  # fiel que o mtime, que qualquer processo que toque o arquivo desempata errado.
  SESSION_FILE="$(
    PYTHONIOENCODING=utf-8 "$PYBIN" -c '
import json, pathlib, sys
melhor, quando = None, ""
for p in pathlib.Path(sys.argv[1]).glob("*.jsonl"):
    ult = ""
    try:
        with p.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try: ts = json.loads(line).get("timestamp")
                except Exception: continue
                if ts: ult = ts
    except Exception: continue
    if ult > quando: melhor, quando = p, ult
print(melhor or "")
' "$SESSION_DIR" 2>/dev/null
  )"
  PICKED="último evento interno (fallback)"
fi

[ -n "$SESSION_FILE" ] && [ -f "$SESSION_FILE" ] || { echo "ERRO: nenhum .jsonl utilizável em $SESSION_DIR"; exit 1; }
SESSION_ID="$(basename "$SESSION_FILE" .jsonl)"
LINES="$(wc -l < "$SESSION_FILE")"
SIZE_MB=$(( $(wc -c < "$SESSION_FILE") / 1048576 ))
echo "Sessão: $SESSION_ID ($LINES linhas, ${SIZE_MB}MB) — escolhida por: $PICKED"
```

### 2b. Destilar o transcript ANTES de mandar pro subagente

**Nunca passe o `.jsonl` cru.** Uma sessão longa passa de 90 MB — a de 27/08/2026 tinha
**92 MB em 9.348 eventos**, a maioria `attachment` — e estoura o contexto do subagente
antes de ele ler qualquer coisa útil.

O destilado sai em poucos KB e guarda o que importa: os turnos do usuário, que são o
esqueleto da sessão — prompts digitados, `/comandos args` e comandos `!` do shell (com
um resumo da saída). Os commits vêm do git, que é fonte exata e não precisa de resumo.

> ⚠️ **Bug corrigido em 25/09/2026:** a versão anterior (heredoc inline) descartava todo
> turno começando com `<` — e com isso os `<bash-input>` e `<command-args>`. Numa sessão
> tocada a comandos `!`, o subagente recebeu 2 prompts em 508 bytes e não viu o trabalho;
> o mesmo filtro por prefixo deixava vazar corpo de skill injetado. O parser agora mora em
> `scripts/session_digest.py` (testes em `tests/test_session_digest.py`) e descarta
> o que o harness injetou pela flag `isMeta`, não pelo primeiro caractere.
>
> Turno de slash command (`<command-message>`/`<command-name>`) **é mantido**: entra como
> `/comando args` (+ texto digitado depois do bloco, se houver). O corpo expandido do skill
> (`Base directory for this skill…`, sempre `isMeta`) fica de fora. Sessão aberta por um
> `/resume` sem args vira `1. /resume` — o digest só tem o que o usuário fez; o resto do
> trabalho vem dos commits do git (bloco abaixo).

```bash
DIGEST="$(mktemp -t end-session-digest-XXXXXX.md)"
DIGESTER="$HOME/.claude/scripts/session_digest.py"
[ -f "$DIGESTER" ] || { echo "ERRO: $DIGESTER não existe — rode python install.py no repo de setup"; exit 1; }
# Cada bloco calcula o seu: variável de shell não sobrevive entre blocos. Um `python` solto
# falha no macOS (só há python3) e aborta o /end-session antes de gravar o log.
PYBIN="$(for c in python3 python py; do command -v "$c" >/dev/null 2>&1 && "$c" -c '' >/dev/null 2>&1 && { command -v "$c"; break; }; done)"
PYTHONIOENCODING=utf-8 "$PYBIN" "$DIGESTER" "$SESSION_FILE" "$DIGEST" || { echo "ERRO: falha ao destilar $SESSION_FILE"; exit 1; }
echo "Destilado: $DIGEST ($(wc -c < "$DIGEST") bytes)"

# Commits do dia: fonte exata, direto do git — não dependem do transcript.
COMMITS="$(git log --since="$(date +%Y-%m-%d)T00:00:00" --pretty=format:'- %h %s' 2>/dev/null)"
echo "$COMMITS"
```

### 3. Dispatch subagent #1 (Sonnet) — extrair seções do transcript

Use a tool `Agent` com `subagent_type: "general-purpose"` e `model: "sonnet"`. Sonnet é necessário porque transcripts pós-`/clear` têm um bloco de "resume summary" no início referente a sessões anteriores; Haiku confunde esse bloco com trabalho atual. Prompt verbatim, substituindo `{SESSION_FILE}` e `{PROJECT}`:

⚠️ Passe o **`{DIGEST}`** da step 2b, **nunca** o `{SESSION_FILE}`. O `.jsonl` cru chega a
90+ MB e o subagente morre antes de produzir qualquer coisa.

```
Você está extraindo um log estruturado de sessão a partir de um destilado de transcript
do Claude Code.

Leia o arquivo em: {DIGEST}

Ele contém os turnos do usuário desta sessão, em ordem, já limpos do ruído do harness:
prompts digitados, `/comandos` com argumentos e comandos de shell `! ...` que o usuário
rodou (a linha `↳` logo abaixo resume a saída deles — é evidência do que aconteceu).
São o esqueleto da sessão: mostram o que foi pedido e em que ordem.

Os commits do dia já vêm prontos e são fonte exata — use-os verbatim em `feito_hoje`:

{COMMITS}

ATENÇÃO especial: a sessão pode começar com um bloco "resume summary" delimitado por `═══` que descreve o trabalho de SESSÕES ANTERIORES (impresso por `/clear` ou `/resume`). Esse bloco não é trabalho da sessão atual — IGNORE seu conteúdo ao extrair `feito_hoje`, `novos_todos` e `decisoes`. Use-o apenas como contexto pra entender continuidade.

Produza APENAS um objeto JSON com estes 4 campos string. Sem prosa, sem fences markdown. Cada valor são bullets em markdown plain (um por linha).

{
  "feito_hoje": "- ação concreta 1\n- ação concreta 2\n...",
  "novos_todos": "- [ ] tarefa nova 1\n- [ ] tarefa nova 2\n...",
  "decisoes": "- decisão tomada + motivo numa frase\n...",
  "proximo_passo": "uma única frase: o próximo bloco de trabalho natural"
}

Regras:
- "feito_hoje": commits do dia (sha + mensagem) + ações-chave não-commit (refactors decididos, bugs investigados mesmo que não resolvidos). Máximo 5-10 bullets.
- "novos_todos": apenas itens que SURGIRAM nesta sessão como pendentes (usuário ou assistente disse TODO/pendente/falta/preciso/próximo/depois E não foi feito). NÃO inclua o que já foi concluído. Se nenhum, retorne "- (nenhum TODO novo identificado)".
- "decisoes": decisões arquiteturais ou de escopo explicitamente tomadas. Se nenhuma, "- (nenhuma decisão explícita registrada)".
- "proximo_passo": derive do ÚLTIMO turno user/assistant. Uma frase. Se não estiver claro, "(retomar conforme TODOs em aberto)".

Nome do projeto (contexto apenas): {PROJECT}
```

Parse o JSON retornado. Se inválido, retry uma vez. Se ainda inválido, abortar com mensagem clara — NÃO gravar nada.

### 4. Carregar `_open-todos.md` existente

```bash
OPEN_TODOS_FILE="$HOME/obsidian-brain/logs/$PROJECT/_open-todos.md"
[ -f "$OPEN_TODOS_FILE" ] && OPEN_TODOS_CONTENT="$(cat "$OPEN_TODOS_FILE")" || OPEN_TODOS_CONTENT=""
```

Se vazio, este é provavelmente o primeiro `/end-session` deste projeto — pule pra step 6 (sem reconciliação).

### 5. Dispatch subagent #2 (Sonnet) — propor fechamentos (se houver TODOs prévios)

Apenas se `OPEN_TODOS_CONTENT` não-vazio. Use `Agent` com `subagent_type: "general-purpose"` e `model: "sonnet"`. Prompt:

```
Você está reconciliando TODOs em aberto contra o trabalho concluído hoje.

TODOs em aberto (estado atual, antes desta sessão):
{OPEN_TODOS_CONTENT}

Trabalho concluído hoje (extraído da sessão):
{feito_hoje}

Para cada TODO em aberto, decida se foi claramente concluído pelo trabalho de hoje. Seja CONSERVADOR: marque como fechado APENAS se o match for inequívoco. Paráfrase, escopo parcial ou trabalho relacionado-mas-diferente = MANTER ABERTO.

Produza APENAS este JSON. Sem prosa, sem fences.

{
  "to_close": ["texto exato do TODO 1 a fechar", "texto exato do TODO 2 a fechar"],
  "rationale": {"texto exato do TODO 1": "motivo numa linha"}
}

Se nada deve fechar, retorne {"to_close": [], "rationale": {}}.
```

Se JSON inválido, assuma `to_close = []` (nenhum fechamento silencioso) e siga.

### 6. Mostrar plano ao usuário e AGUARDAR confirmação

Imprima:

```
═══════════════════════════════════════════════════
END-SESSION — projeto {PROJECT}, sessão {SESSION_ID}

Vou FECHAR estes TODOs (Haiku detectou como concluídos hoje):
- [x] {TODO 1} — _motivo: {rationale}_
- [x] {TODO 2} — _motivo: {rationale}_

Vou MANTER abertos:
- [ ] {TODO 3}
- [ ] {TODO 4}

Vou ADICIONAR (novos hoje):
- [ ] {novo_todo 1}
- [ ] {novo_todo 2}

Próximo passo gravado: {proximo_passo}

OK gravar? (responda "ok" pra confirmar, ou aponte ajustes)
═══════════════════════════════════════════════════
```

**PARE e aguarde resposta do usuário.** Não escreva NADA no vault até receber resposta.

- Se usuário diz "ok"/"sim"/"pode"/"manda" → siga pra step 7
- Se usuário aponta ajustes (ex: "não fecha o TODO 2, só fiz parte") → aplique e re-mostre o plano (volte ao início desta step 6)
- Se usuário diz "não"/"cancela" → imprima `"Nada gravado."` e termine

Casos especiais:

- Se `to_close` e `novos_todos` estão ambos vazios E `OPEN_TODOS_CONTENT` está vazio (primeira sessão sem TODOs novos), pule confirmação e vá direto pra step 7 (escreve só o daily log).

### 7. Escrever os 2 arquivos (após confirmação)

```bash
DATE="$(date +%Y-%m-%d)"
TARGET_DIR="$HOME/obsidian-brain/logs/$PROJECT"
mkdir -p "$TARGET_DIR"
DAILY_LOG="$TARGET_DIR/$DATE.md"
```

Use `Write` pra criar o daily log:

```markdown
---
tags: [log, projeto/{PROJECT}]
date: {DATE}
session_id: {SESSION_ID}
---

## Feito hoje
{feito_hoje}

## Novos TODOs
{novos_todos}

## TODOs fechados hoje
{to_close formatado como "- [x] texto" um por linha; ou "- (nenhum)" se vazio}

## Decisões
{decisoes}

## Próximo passo
{proximo_passo}
```

Se o daily log já existe (re-run no mesmo dia), use `Read` pra carregar conteúdo, anexe `\n\n## Sessão adicional ({HH:MM})\n` + as 5 seções novas, e `Write` o conteúdo combinado. NÃO sobrescreva o conteúdo anterior.

Use `Write` pra reescrever `$OPEN_TODOS_FILE` do zero. O conteúdo final é a união de:

- TODOs anteriores que NÃO estão em `to_close` (mantenha o `aberto em {date}` original)
- TODOs novos da seção `novos_todos`, anotados com `aberto em {DATE}, projeto {PROJECT}` (DATE = hoje)

```markdown
---
tags: [open-todos, projeto/{PROJECT}]
project: {PROJECT}
updated: {DATE}
---

# Open TODOs — {PROJECT}

- [ ] {texto} — _aberto em {data_de_abertura}, projeto {PROJECT}_
- [ ] {texto} — _aberto em {data_de_abertura}, projeto {PROJECT}_
```

Se a lista final fica vazia, ainda escreva o arquivo com `_(sem TODOs em aberto)_` no lugar dos bullets.

### 8. Confirmar conclusão

Imprima:

```
Log salvo: {DAILY_LOG}
Estado atualizado: {OPEN_TODOS_FILE}
- {N} TODOs em aberto agora ({K} novos, {M} fechados hoje)
- Próximo passo: {primeira frase do proximo_passo, truncada a 80 chars}
```

### 9. Sincronizar o brain

Roda SEMPRE após a step 8. Com remote, o objetivo é a memória não depender do PC.

**Vault sem remote (o padrão deste setup):** o vault de trabalho fica só nesta máquina, de
propósito, porque o log carrega nome de sistema, bug e commit da empresa. Aí o `sync` só
commita local (`sync: sem remote 'origin'; ...`), o que é o esperado. **Nunca adicione um
remote ao vault** sem o usuário pedir, e não escreva no log segredo, credencial, dado de
cliente ou PII: registre o que foi feito, não os dados.

**Regra de ouro: este passo nunca pode quebrar o `/end-session`.** Os arquivos já
foram gravados na step 7 — se a rede cair, faltar auth ou houver conflito, avise
e saia com `exit 0`. Nunca perca a sessão por causa de sync.

```bash
PYBIN="$(for c in python3 python py; do command -v "$c" >/dev/null 2>&1 && "$c" -c '' >/dev/null 2>&1 && { command -v "$c"; break; }; done)"
[ -n "$PYBIN" ] || { echo "sync: sem python, pulando"; exit 0; }
# Fetch, liga ao vault a memória de slug novo (claude-memory/ é a própria memória do
# Claude), commit de logs/$PROJECT com mensagem própria, commit do resto, rebase e push.
# Em conflito: rebase --abort, repo limpo e os arquivos nomeados. Sempre sai 0.
"$PYBIN" "$HOME/.claude/scripts/brain_sync.py" sync --project "$PROJECT" --date "$DATE"
```

`brain_sync.py` é o mesmo script do `/resume` (step 0) e do hook `SessionEnd`: um só
caminho de git para os três, porque git inline com comportamentos diferentes causava
incidentes de sync. Ele faz dois commits: `log($PROJECT): $DATE` só com
`logs/$PROJECT` (a mensagem descreve exatamente o que está dentro), e
`chore(vault): sync de <HOST>` com o resto, para nada ficar fora do versionamento.

Reporte ao usuário a linha `sync:` impressa, para ele saber se a memória subiu ou ficou
só local.

## Failure modes

- **Transcript errado (CORRIGIDO em 27/08/2026 — mantido aqui porque a falha é silenciosa).**
  A versão anterior escolhia o `.jsonl` por `ls -t | head -1`. O diretório guarda um arquivo
  por sessão, inclusive as de 30 segundos, e basta outro processo tocar qualquer um deles
  para o "mais recente" deixar de ser a sessão em curso. Reproduzido: com um `touch` num
  transcript de 25 linhas, o método antigo o escolhia no lugar da sessão real, de 9.538 —
  e o log do dia sairia resumindo a sessão errada, **sem nenhum erro na tela**. Hoje a
  escolha usa `$CLAUDE_CODE_SESSION_ID`, que o Claude Code exporta com o id exato; o
  fallback compara o *timestamp interno do último evento*, não o mtime. Ambos verificados
  contra a condição de falha.
- `.jsonl` não encontrado → diga ao usuário e sugira passar o nome do projeto explicitamente.
- Monorepo sem arg → abortar com mensagem `"cwd parece ser monorepo; passe /end-session NOME"`.
- Subagent #1 retorna JSON inválido → retry 1x; se falhar, abortar (NÃO escrever estado parcial).
- Subagent #2 retorna JSON inválido → assuma `to_close = []` e prossiga.
- Usuário declina confirmação na step 6 → exit sem escrever nada.
- `~/obsidian-brain/` não existe → falar pro usuário; não criar.
- Step 9 sem rede / sem auth / sem remote → **nunca aborte o end-session**: os arquivos da step 7 já estão em disco. Avise que ficou local e siga com `exit 0`.
- Step 9 com conflito de rebase (mesmo arquivo editado em 2 PCs, tipicamente `_open-todos.md` do mesmo projeto no mesmo dia) → o `brain_sync.py` já faz `git rebase --abort` e imprime os arquivos e os comandos; repasse isso ao usuário. NÃO tente resolver o conflito automaticamente: o conteúdo é TODO do usuário, não código.

## Custo

Até 2 calls Sonnet por invocação (extração + diff de fechamento). Tipicamente $0.10-$0.30 por sessão (varia com tamanho do transcript; ~$0.15 por sessão de 700KB). Primeira sessão de um projeto pula subagent #2.

Sonnet foi escolhido em vez de Haiku após smoke test mostrar Haiku confundindo blocos de "resume summary" iniciais com trabalho atual. Se field test (Task 3 do plano S2) mostrar que o transcript tem volume baixo de ruído, considerar baixar pra Haiku com instrução robusta de "ignore resume blocks" — economia de ~150x.
