# claude-qa-setup

Leva três coisas do meu Claude Code para o notebook **Linux** do trabalho:

1. o **fluxo de sessão** `/resume` + `/end-session`, com um log automático no fim de cada
   sessão, tudo guardado num vault Obsidian **só local** (`~/obsidian-brain`);
2. as skills **`brainstorming`** e **`writing-plans`** (do [superpowers](https://github.com/obra/superpowers));
3. a **status line**:

   ```
   📁 projeto | 🌿 main | 🟨 (+0,-0) | 🍎 Opus 5.5 | 🧠 xhigh | 📊 42.0% | 🗓️ 81.0% | 🔋 0.0%
   ```

A conta do Claude da empresa já vem com skills e configurações dela. O instalador **não mexe
em nada que não foi ele que pôs** (veja [O que nunca é tocado](#o-que-nunca-é-tocado)).

## Pré-requisitos

- **Claude Code** (CLI ou extensão do VS Code) já logado.
- **git** e **Python 3.8+**. O Ubuntu 22.04 ou mais novo já traz o Python; confira com
  `python3 --version` e `git --version`. Se faltar algum: `sudo apt install git python3`.

## Instalar

No terminal (pode ser o integrado do VS Code):

```bash
git clone https://github.com/Patrickfgf/claude-qa-setup.git ~/claude-qa-setup
cd ~/claude-qa-setup
python3 install.py --dry-run   # mostra o que vai fazer, sem escrever nada
python3 install.py
```

Depois, **reinicie o Claude Code** (no VS Code: `Developer: Reload Window`). Para testar,
abra um projeto e rode `/resume`: na primeira vez ele avisa que ainda não há log, e o
primeiro `/end-session` cria um.

> Não mova a pasta depois de instalar: `~/.claude/scripts` e as skills `resume` e
> `end-session` são links para ela. Se mover, rode `python3 install.py` de novo.

## O que vem

### Fluxo de sessão (`/resume`, `/end-session`)

- **`/resume`** no começo: lê os TODOs em aberto e o último log do projeto, mostra o que mudou
  desde então (commits, working tree, notas) e pergunta por onde começar.
- **`/end-session`** no fim: grava em `~/obsidian-brain/logs/<projeto>/AAAA-MM-DD.md` o que foi
  feito, os TODOs novos, as decisões e o próximo passo, e atualiza `_open-todos.md`.
- **Hook `SessionEnd`**: ao fechar qualquer sessão, grava um log mínimo (branch e commits) como
  rede de segurança, mesmo sem `/end-session`.
- A memória de projeto do Claude (`~/.claude/projects/<pasta>/memory`) passa a morar no vault,
  em `claude-memory/<projeto>/`: a cada sync, a pasta `memory` de um projeto vira um link para lá
  (o que havia nela vai junto, e uma versão que conflite fica intacta, com aviso).
- O nome do projeto vem do arquivo `.brain-project` na raiz do repo (primeira linha) ou, na
  falta dele, do nome da pasta.

O vault é um repositório git **sem remote**: log com nome de sistema, bug e commit da empresa
não sai da máquina. Não adicione um remote a ele. Mesmo que um vault chegue com remote, o
`BRAIN_LOCAL_ONLY=1` que o instalador põe no `settings.json` faz o sync só commitar localmente,
sem buscar nem enviar nada.

### `brainstorming` e `writing-plans`

- **`brainstorming`**: antes de construir algo, levanta as abordagens, escreve um design curto e
  só segue depois da sua aprovação.
- **`writing-plans`**: transforma o design num plano de tarefas pequenas, com arquivos, testes e
  commits.

Por padrão, os dois salvam em `docs/superpowers/` **dentro do repo aberto**, para commitar. Num
repo da empresa em que isso não caiba, diga onde salvar (por exemplo, no vault).

O plugin superpowers tem mais skills (execução do plano com subagentes, TDD, depuração). Aqui
vão só essas duas. Onde elas citam uma skill ausente, o texto diz o que fazer sem ela. O
"companion visual" do brainstorming (mockups no navegador) precisa de **Node** e só escuta em
`127.0.0.1`. Sem Node, o brainstorming funciona igual, só em texto. A página do companion
carrega um logo de `primeradiant.com` (o autor usa isso para contar uso). Para não sair nem esse
pedido da máquina, ponha `"SUPERPOWERS_DISABLE_TELEMETRY": "1"` no `env` do `settings.json`.
Duas correções de segurança deste repo ao companion estão em
[`third_party/README.md`](third_party/README.md).

### Status line

| Segmento | De onde vem |
|---|---|
| 📁 | nome da pasta raiz do repo git (fora de um repo, a pasta da sessão) |
| 🌿 | branch atual (`HEAD@<sha>` com HEAD destacado) |
| 🟨 | linhas inseridas e removidas, não staged + staged |
| 🍎 / 🧠 | modelo e nível de esforço da sessão |
| 📊 | uso da janela de contexto |
| 🗓️ / 🔋 | uso do limite semanal e do limite de 5 horas |

É um script Python (`scripts/statusline.py`). Ele lê só o JSON que o Claude Code manda e o git
da pasta: sem Node, sem rede, sem credencial. Um segmento sem dado não aparece. Os limites (🗓️ e
🔋) só chegam depois da primeira resposta da sessão e só em conta claude.ai.

Nas máquinas pessoais a mesma linha vem do pacote npm `ccstatusline`. Ele não veio para cá
porque, quando os limites ainda não chegaram, lê o token de login em
`~/.claude/.credentials.json` para consultar a API de uso.

## O que o `install.py` faz

Primeiro confere tudo (Python, git, `settings.json` legível). Se algo falhar, para sem
escrever nada. Depois:

1. **Copia** `brainstorming` e `writing-plans` para `~/.claude/skills/`.
2. **Liga** `~/.claude/scripts`, `~/.claude/skills/resume` e `~/.claude/skills/end-session` a
   este repo (links simbólicos), então um `git pull` aqui já atualiza o que roda.
3. No `~/.claude/settings.json`, numa escrita só, com backup do arquivo antigo ao lado
   (`settings.json.bak-<data>`), põe só: `env.BRAIN_SETUP_DIR` (o caminho deste repo),
   `env.BRAIN_LOCAL_ONLY=1`, a `statusLine` e o hook `SessionEnd`. O resto do arquivo fica
   como está, inclusive as permissões dele (e, se for um link, ele continua link).
4. Cria o vault `~/obsidian-brain` (git local, sem remote), com identidade de commit própria
   quando a máquina não tem uma global. Um vault que já existe não é tocado.

Rodar de novo é seguro: o que já está certo fica igual.

## O que nunca é tocado

- **Skills da conta ou da organização.** Se a conta (`~/.claude/skills/synced/`) ou a
  organização (`/etc/claude-code/.claude/skills/`) já tem uma skill com o nome de uma das
  nossas, a nossa é pulada e a delas fica com o nome. Se a delas chegar depois, a próxima
  execução tira a nossa.
- **Pastas e links que não são nossos.** Uma `~/.claude/skills/<nome>` criada por outro, ou um
  link apontando para outro lugar, é pulado e listado, nunca apagado nem substituído.
- **Uma `statusLine` que já existe.** Ela fica, e o instalador diz como trocar se você quiser.
- **O resto de `~/.claude`.** O instalador nunca escreve em `~/.claude/plugins/`,
  `~/.claude.json`, `/etc/claude-code/` nem em outras chaves do `settings.json`. A única outra
  coisa que muda em `~/.claude` vem do fluxo de sessão, não do instalador: a pasta `memory` de
  cada projeto vira link para o vault (veja [Desfazer](#desfazer)).

O que foi pulado aparece no fim como `AVISO`. Se a empresa bloquear hooks ou skills pessoais
por política (`allowManagedHooksOnly`, `strictPluginOnlyCustomization`), o `/status` do Claude
Code mostra isso, e a decisão é do administrador da conta.

## Atualizar

```bash
cd ~/claude-qa-setup && git pull && python3 install.py
```

O `/resume` já faz um fast-forward deste repo quando ele está limpo, e assim o fluxo de sessão
e a status line se atualizam sozinhos. Se ele avisar que avançou, rode `python3 install.py`
para recopiar as duas skills.

Este repo é público: não faça push a partir do notebook da empresa.

## Desfazer

- Os links saem com `rm ~/.claude/scripts ~/.claude/skills/resume ~/.claude/skills/end-session`
  (**sem** barra no fim e sem `-r`: assim só o link sai, nunca o conteúdo deste repo).
- As skills copiadas estão listadas em `~/.claude/.claude-qa-setup.json`.
- `~/.claude/settings.json.bak-<data>` é o `settings.json` de antes. Para tirar só o que o
  instalador pôs, apague `env.BRAIN_SETUP_DIR`, `env.BRAIN_LOCAL_ONLY`, o hook `SessionEnd`
  que roda `session_end_log.py` e a `statusLine` **só se o `command` dela roda
  `statusline.py`** (uma que já existia antes é da conta e ficou como estava).
- A memória de um projeto volta para `~/.claude` assim (troque `<pasta>` e `<projeto>`):
  `rm ~/.claude/projects/<pasta>/memory && cp -r ~/obsidian-brain/claude-memory/<projeto> ~/.claude/projects/<pasta>/memory`.
  Faça isso depois de tirar o hook, senão o próximo sync liga de novo.
- O vault `~/obsidian-brain` é seu: o instalador nunca o apaga.

## Testes

```bash
python3 -m venv .venv && .venv/bin/pip install pytest
.venv/bin/python -m pytest tests
```

O CI roda a suíte no Ubuntu 22.04, no 24.04 e no Windows, e faz uma instalação real num Ubuntu
limpo.

## Origem do conteúdo

`brainstorming` e `writing-plans` são do superpowers (MIT), com mudanças pequenas listadas em
[`third_party/README.md`](third_party/README.md). O resto foi escrito para este setup.
