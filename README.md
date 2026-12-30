# FirmaOS SaaS CLI

Use o FirmaOS pelo terminal com sua própria conta. O login abre o navegador e o escritório autoriza as ferramentas conforme seu perfil. A mesma instalação atende o terminal interativo, scripts com saída JSON e agentes que usam o padrão CLI-Anything.

## Instalação no Windows, macOS e Linux

Acesse a [página de instalação do FirmaOS](https://app.firmaos.com.br/cli) ou baixe o instalador da sua plataforma na [versão 1.5.0 no GitHub](https://github.com/bbpropulse/firmaos-saas-cli/releases/tag/v1.5.0). Execute-o com sua conta de usuário. Para atualizar, execute o instalador novamente.

| Plataforma | Download | Como executar |
|---|---|---|
| Windows | [instalar-windows.cmd](https://github.com/bbpropulse/firmaos-saas-cli/releases/download/v1.5.0/instalar-windows.cmd) | Abra a pasta Downloads e dê dois cliques no arquivo. |
| macOS | [instalar-macos.command](https://github.com/bbpropulse/firmaos-saas-cli/releases/download/v1.5.0/instalar-macos.command) | No Terminal, execute `sh "$HOME/Downloads/instalar-macos.command"`. |
| Linux | [instalar-linux.sh](https://github.com/bbpropulse/firmaos-saas-cli/releases/download/v1.5.0/instalar-linux.sh) | Na pasta do download, abra o terminal e execute `sh instalar-linux.sh`. |

Os instaladores usam o uv, obtêm o Python 3.13 quando necessário e conferem o SHA-256 do pacote do CLI antes da instalação. Você pode conferir os arquivos em `SHA256SUMS-installers` na mesma versão. Ao concluir, abra um novo terminal e execute `firmaos --version` e `firmaos login`. Se o computador tiver restrições a scripts, consulte o administrador ou use a instalação manual abaixo.

### Instalação manual

Instale o [uv](https://docs.astral.sh/uv/getting-started/installation/) e execute no PowerShell ou no terminal. O comando abaixo instala a versão 1.5.0 isoladamente e permite que o uv obtenha o Python 3.13.

```sh
uv tool install --python 3.13 "https://github.com/bbpropulse/firmaos-saas-cli/releases/download/v1.5.0/firmaos_saas_cli-1.5.0-py3-none-any.whl"
firmaos --version
```

Se o shell não localizar o executável, rode `uv tool update-shell` e abra um terminal novo. Se já houver uma instalação pelo uv, acrescente `--force` ao comando de instalação. Consulte os [arquivos da versão e o manifesto SHA-256](https://github.com/bbpropulse/firmaos-saas-cli/releases/tag/v1.5.0) para instalação local. O pacote requer Python 3.11 ou posterior. Para instalar a partir das fontes, use `uv tool install --python 3.13 .` na pasta que contém `setup.py`.

A instalação não transfere dados de escritórios. Os executáveis `firmaos`, `firmaos-saas-cli`, `firmaos-saas` e `cli-anything-firmaos` usam o mesmo cliente. O pacote inclui a [skill do FirmaOS](src/cli_anything/firmaos/skills/SKILL.md).

No Windows, use uma pasta pessoal em NTFS. O CLI verifica a propriedade e as permissões dos arquivos privados e usa o cofre de credenciais do Windows para o OAuth. No macOS usa o Acesso às Chaves. No Linux, disponibilize o Secret Service da sessão gráfica. Onde estiver indicado 0600, no Windows use um arquivo de acesso restrito à sua conta, ao sistema e aos administradores. Não use diretórios compartilhados para recibos, credenciais ou arquivos de aprovação.

## Atualização para 1.5.0

Leia as [19 correções e orientações de retomada](docs/correcoes-1.5.0.md) antes de retomar lotes anteriores. Um conflito na escrita agora devolve código 1 e preserva o recibo. Se o resultado for incerto, confira a operação antes de repetir. Em notas e clientes, use os nomes indicados em `api descrever`.

## Comece por aqui

Se o comando já está instalado neste computador, abra um terminal e execute

```sh
firmaos diagnostico
firmaos login
firmaos quem-sou
firmaos tarefas listar --limite 10
firmaos processos listar --categoria judicial --limite 10
```

No navegador, confirme a conta, escolha o escritório e selecione **Operar com as permissões do meu perfil**. Conclua o consentimento e volte ao terminal. O navegador retorna ao endereço local temporário do CLI. Se a janela não abrir, use `firmaos login --sem-navegador` e abra o endereço na mesma máquina. O prazo padrão é de cinco minutos.

- Para limitar a sessão a consultas, use `firmaos login --modo consulta`. O servidor pode conceder um escopo mais restrito que o solicitado.
- Para um segundo escritório, use `firmaos --perfil filial login` e depois `firmaos --perfil filial quem-sou`. O nome identifica a sessão local. Seu papel e seus acessos vêm do FirmaOS.
- Para abrir o terminal interativo, execute `firmaos`. Digite `ajuda tarefas`, `hoje` ou `sair`. O histórico fica em memória.
- Para automatizar, use `firmaos --json COMANDO`. Opções globais como `--perfil`, `--timeout`, `--json` e `--dry-run` ficam antes do comando. Use `--help` após qualquer grupo ou ação.

O comando `status` informa o estado local. Se `credentials_state` for `vault_unchecked`, a verificação local devolve `authenticated` nulo. Use `quem-sou` para verificar a conexão ativa. Uma verificação online não muda a política de acesso ao cofre no comando `status`.

## Escolher o comando

Veja a [referência de comandos](docs/comandos.md) e as [correções da versão 1.5.0](docs/correcoes-1.5.0.md).

| Objetivo | Exemplo |
| --- | --- |
| Conferir o acesso atual | `firmaos status` e `firmaos quem-sou` |
| Encontrar ferramentas por nome | `firmaos ferramentas tarefa` |
| Buscar uma ação por assunto | `firmaos buscar andamentos` |
| Ver a entrada exigida | `firmaos descrever cadastrar_tarefa` |
| Usar qualquer ferramenta anunciada | `firmaos executar consultar_escritorio_atual` |
| Consultar uma operação do catálogo | `firmaos operacao v1.tasks.list --filtro scope=all` |
| Ver operações em lote | `firmaos operacoes --em-lote` |
| Ver os prazos e as tarefas do dia | `firmaos hoje` |
| Consultar os andamentos de um processo | `firmaos andamentos listar UUID_DO_PROCESSO` |
| Consultar os documentos de um cliente | `firmaos ged listar --cliente UUID_DO_CLIENTE` |
| Abrir o detalhe de uma tarefa no navegador | `firmaos web abrir tarefas --id UUID_DA_TAREFA --atual` |

Os grupos `agenda`, `andamentos`, `clientes`, `conhecimento`, `crm`, `financeiro`, `prazos`, `processos` e `tarefas` oferecem atalhos. A descoberta de ferramentas é dinâmica. Quando o MCP publica uma nova ferramenta no seu perfil, use `firmaos descrever NOME` e `firmaos executar NOME` mesmo sem um atalho específico.

**Confira os filtros antes de comparar totais.** O atalho `tarefas listar` inclui tarefas visíveis. A operação `v1.tasks.list` e o GET de tarefas usam as suas por padrão. Use `--filtro scope=all` para incluir todas as visíveis nessas duas consultas. Em `processos listar` o servidor usa a categoria administrativa por padrão. Use `--categoria judicial` para processos judiciais.

## Alterar dados com controle

A simulação local confere os nomes, opções e limites com o catálogo da versão instalada. As operações genéricas validam os filtros obrigatórios, os tipos, os limites e o corpo documentado. Para paginação em JSON, use números inteiros. Em `api descrever`, confira também `filtros_obrigatorios_mcp` quando houver restrições adicionais do perfil. A simulação de um lote verifica a rota, as chaves e o tamanho dos grupos. O servidor valida o corpo de cada registro. O servidor só valida permissões e regras comerciais quando recebe uma solicitação. Exemplo com dados fictícios

```sh
firmaos --dry-run tarefas criar --dados '{"title":"Conferir requerimento"}' --chave exemplo-tarefa-001
firmaos --dry-run executar listar_tarefas --campo limit:=5
```

Em `executar`, use `--args @entrada.json` para o objeto completo, `--dados @dados.json` para o campo `dados`, ou `-` como valor para ler da entrada padrão. Um valor com `=` é texto. Com `:=`, o CLI lê JSON. Em `operacao`, use `--rota`, `--filtro` e `--corpo` de acordo com o contrato.

- `--dry-run` mantém a simulação no computador. Os dados exibidos podem incluir informações pessoais. Proteja também as prévias.
- `--preparar` envia uma proposta ao servidor onde o contrato permitir. Pode criar uma solicitação de aprovação.
- `--confirmar` permite enviar a alteração. As aprovações exigidas pelo servidor continuam valendo. Em ações protegidas, use `aprovacao consultar`, `aprovacao decidir` e o identificador retornado em `--aprovacao`, conforme o contrato.
- No MCP, use uma `--chave` única por alteração quando o contrato exigir. Em `api executar --sessao`, só os cadastros manuais de tarefa, compromisso, contato e oportunidade aceitam o cabeçalho com UUID. Consulte `api descrever` para contratos com chave no corpo. Em notas, confira o registro antes de repetir uma tentativa interrompida. Uma segunda chamada pode criar outra nota.

Em compromissos, despesas, prazos manuais e aprovação de planos de tarefas, envie a proposta com `--preparar`. Depois da decisão, repita os mesmos dados e chave com `--confirmar --aprovacao UUID`. Em compromissos, forneça o UUID de `request_id` em `--chave` ou nos argumentos, uma única vez.

Para restaurar tarefas, contatos ou oportunidades na API, informe `--filtro archived=false` e `--filtro expected_updated_at=DATA_COM_FUSO` sem corpo. Confira a ação na prévia local.

## Lotes, GED e histórico

Ao retomar clientes da 1.2.0 com telefone compartilhado, preserve a justificativa e as chaves originais. Recibos antigos fora da pasta padrão não são encontrados automaticamente. Confira os [cuidados na atualização](docs/correcoes-1.3.0.md) antes de reenviar qualquer item.

Use JSON com uma lista de objetos ou JSONL com um objeto por linha. Este exemplo verifica localmente o tamanho de um grupo de tarefas.

```sh
printf '%s\n' '{"body":{"title":"Conferir requerimento"},"idempotency_key":"tarefa-exemplo-01"}' \
  | firmaos --json --dry-run lote enviar v1.tasks.create - --preparar
```

Para conferir a retomada do GED sem enviar o manifesto, use `firmaos --json --dry-run ged lote manifesto.jsonl --retomar anterior.json`. Guarde o recibo em uma pasta privada. Lotes simultâneos da mesma operação de clientes compartilham um bloqueio quando usam o mesmo escritório e a mesma pasta de recibos.

O arquivo pode conter `body`, `path_parameters` e `idempotency_key` por item. Guarde chaves estáveis para a retomada. Os grupos têm até 100 itens e são divididos também por tamanho. Para telefones compartilhados em lotes de clientes, confira a opção `--justificativa`.

Para transferir documentos, use `ged enviar` ou `ged lote`. Cada original pode ter até 50 MiB. O cliente confere a integridade e envia os arquivos grandes em partes. Para retomar, mantenha arquivos, metadados e identificadores. Exemplo de uma linha do manifesto, com o caminho relativo à pasta do manifesto

```json
{"arquivo":"originais/exemplo.pdf","dados":{"name":"Exemplo"}}
```

**O fluxo abaixo se comunica com o servidor.** Use apenas para um lote autorizado. Ao preparar documentos, o CLI já transfere os originais. Guarde recibos e revisões em uma pasta privada e use nomes novos.

```sh
umask 077
firmaos --json ged lote manifesto.jsonl --confirmar --recibo recibo.json
firmaos --json lote revisar recibo.json --grupo 1 > revisao.json
```

O GED prepara um grupo por vez, conforme as reservas disponíveis. O teto é de 100 arquivos pendentes e 1.000 MiB. Confira `phase`, `remaining`, `next_item` e `approval_batches`. Se o grupo aguardava aprovação, decida e confira a execução antes de iniciar o próximo. Repita o mesmo manifesto para continuar. Escolha um novo nome em `--recibo` ou omita a opção para receber um caminho automático em `receipt_file`. Por exemplo, para 118 arquivos pequenos e todas as reservas livres, a primeira aprovação cobre 100 arquivos e a segunda cobre 18.

`lote enviar`, `ged enviar`, `ged lote`, `historico importar` e `historico executar` atualizam um recibo privado (0600) em cada etapa. Em caso de interrupção, confira o escritório, a posição indicada e o resultado do servidor antes de repetir. Preserve os dados, a ordem e as chaves. Em `--json`, o progresso parcial também pode aparecer na saída padrão quando o comando termina com erro.

Leia a revisão integral, confira os itens e apresente a prévia ao usuário. Para aprovar um grupo após a decisão explícita, use `firmaos lote decidir revisao.json --aprovar --executar`. Informe a frase exata na entrada oculta. Para recusar, use `--recusar`. Confira cada grupo e o resultado de cada item. `lote retomar` usa a revisão para prosseguir quando o servidor permitir. O CLI não inventa aprovações.

Para aprovar um plano de tarefas, consulte `tarefas planos`. Guarde `plan_id`, `revision`, `batches`, `total` e `created` em um objeto JSON. Use `tarefas aprovar-plano --dados @resumo.json --chave UUID --preparar` para conferir a revisão e solicitar a prévia. Depois de aprovado, repita os dados e a mesma chave, substituindo `--preparar` por `--aprovacao UUID --confirmar`.

### Envio de histórico para conferência

`firmaos --dry-run historico enviar arquivo.jsonl` valida o JSONL inteiro localmente. Para um envio autorizado, use `firmaos historico enviar arquivo.jsonl --origem SISTEMA --sessao ARQUIVO --escritorio UUID --confirmar`. O OAuth obtém o link privado e a sessão da mesma conta envia o arquivo. Se já houver um link de `historico link SISTEMA --saida link.json`, use `--link-arquivo link.json` no lugar de `--origem`. O arquivo temporário de conferência requer espaço em disco equivalente ao original, limitado a 1 GiB.

Confira o identificador, os totais e o SHA-256 no recibo e em `historico manifesto UUID`. O envio termina antes da aprovação, ativação e execução. **`historico importar` grava diretamente.** No processamento de planos aprovados, `historico executar --ate-concluir` separa os totais desta execução (`inserted`, `already_present`), a última resposta (`last_call`) e o avanço acumulado no servidor (`processed_rows`, `next_batch`).

Se a resposta se perder, confira o progresso e repita o comando com a mesma chave e o mesmo recibo de origem. Escolha outro destino se usou `--recibo`. Se houver uma recusa definitiva (`attempt.outcome=refused`), corrija a causa e use `historico executar UUID --nova-tentativa RECIBO_DA_RECUSA.json --confirmar` apenas quando autorizado. O CLI confere a conexão, o manifesto e o progresso antes de gerar a chave dessa nova tentativa. Pare para conferir o resultado se houver `needs_review`.

Na importação direta, simule a retomada com `firmaos --dry-run historico importar entrada.jsonl --origem SISTEMA --nova-tentativa recusa.json`. Mantenha o arquivo e a origem. O CLI preserva os grupos concluídos. Só é permitido trocar a chave do grupo recusado se o recibo tiver escopo e recusa verificáveis.

O ticket de envio é privado. Para obtê-lo separadamente use apenas `historico link SISTEMA --saida link.json`. As chamadas genéricas que tentam emiti-lo são bloqueadas antes do envio, inclusive com `--bruto`.

### Exportações e originais pelo MCP

Use o UUID de cada recurso autorizado. Os arquivos de destino são privados e devem ter nomes novos. Para o CRM, use um objeto JSON com `case_id`, `conversation_id`, `channel_id` e `service_id`. O checklist também aceita `participant_id`.

```sh
firmaos crm baixar-documento VERSAO --vinculo @vinculo.json --saida original.pdf
firmaos crm baixar-componente PACOTE COMPONENTE --vinculo @vinculo.json --saida componente.pdf
firmaos exportar campos-importados processes --saida conferencia.json
firmaos exportar transcricao REUNIAO --saida reuniao.txt
firmaos exportar recibo-saida PEDIDO --saida recibo.txt
firmaos exportar funil-crm --consulta '{"board_view":"Comercial","limit":100,"offset":0}' --saida funil.csv
```

O relatório aceita `tasks` ou `processes` e os filtros `--registro`, `--lote`, `--origem`, `--campo` e `--valor`. A coleta para se encontrar um registro repetido, salto na paginação ou divergência no total.

O funil exporta a página filtrada com a marca UTF-8 da interface. O recibo indica `exportados`, `total` e `proximo_offset`. Use outro arquivo para a próxima página e preserve os filtros. Também é possível usar `executar exportar_funil_crm --args @pedido.json --saida funil.csv` com os filtros dentro de `consulta`. A consulta pode ser registrada na auditoria do servidor.

Em `api executar --sessao`, os downloads do GED e dos comprovantes de recursos exigem `--saida`. O CLI usa o link temporário sem expô-lo. A segunda chamada fica restrita ao armazenamento do FirmaOS e não recebe credenciais da sessão. No comprovante informe `--filtro client_id=UUID` e, quando aplicável, `--filtro process_id=UUID`. Com OAuth use `ged baixar UUID --saida ARQUIVO` para obter o original com conferência do SHA-256 do servidor.

### Extrato bancário

`firmaos operacao v1.finance.preview_hosted_statement --arquivo extrato.csv --form account_id=UUID --form format=csv` envia o arquivo para conferência. Para preparar a importação, use `v1.finance.commit_hosted_statement` com o mesmo arquivo e conta, acrescentando `--form preview_digest=HASH --chave UUID --preparar`. Se a conta exigir confirmação de identidade, confira os dados antes de informar `--form confirm_account_identity:=true`. Após a aprovação exigida pelo servidor, mantenha a chave e os dados e troque `--preparar` por `--confirmar --aprovacao UUID`. O limite do MCP é 512 KiB para o pedido inteiro em JSON. Para arquivos maiores, consulte `api descrever` e o fluxo de formulário com sessão nativa.

## Interface, Portal e Central

O [mapa de cobertura](docs/paridade.md) e a [planilha de contratos](docs/paridade.csv) mostram quais operações foram identificadas e quais têm equivalente direto no MCP. O catálogo da API é local. Sua presença na lista não concede acesso.

```sh
firmaos api listar /office/tasks
firmaos api descrever GET /api/v1/office/tasks
firmaos api executar GET /api/v1/office/tasks --filtro scope=all
firmaos web listar --escopo central
firmaos web abrir tarefas --escritorio meu-escritorio --url-only
```

Por padrão, `api executar` procura a operação autorizada pelo OAuth do escritório. Se o perfil não permitir, o CLI encerra a ação. Para funções específicas da sessão da interface, use o login nativo explícito em um terminal privado. Em um computador Unix, por exemplo

```sh
umask 077
mkdir -p "$HOME/.config/firmaos-local"
firmaos api entrar equipe --saida "$HOME/.config/firmaos-local/equipe"
firmaos api executar GET /api/v1/office/hosted-workspaces --sessao "$HOME/.config/firmaos-local/equipe"
```

Confira a validade local com `firmaos api sessao --sessao ARQUIVO`. Para renovar, execute `firmaos api renovar equipe --sessao ARQUIVO` ou `firmaos api renovar portal --escritorio SLUG --sessao ARQUIVO` em um terminal interativo. Só um login da mesma conta substitui o arquivo e o CLI não reenvia operações.

Para CSV de auditoria use `--filtro format=csv --saida pagina1.csv` e os filtros do período. Se `truncated` for verdadeiro, repita os filtros em um arquivo novo acrescentando `--filtro offset=NEXT_OFFSET --filtro snapshot_at=INSTANTE` com os valores recebidos. Links de ativação também exigem arquivo privado novo em `--saida`. Confira o modo e a credencial em `api descrever METODO MODELO`.

A sessão nativa tem validade própria. Para rotas do escritório, informe também `--escritorio UUID`. Para downloads nativos use `--saida`, com um arquivo novo. Para formulários use `--form` e `--arquivo`. Para arquivos com comandos dedicados consulte `ged enviar`, `historico enviar` e `transferir`. Use `api entrar portal --escritorio SLUG` para acesso de cliente. A primeira ativação do titular e o aceite de convites têm opções próprias em `api entrar --help`.

Na Central, `operacoes` distingue ações de ferramentas. Use `descrever NOME` ou `operacao NOME` para conhecer uma ação habilitada. A preparação exige `--preparar`, `--corpo` e `--chave`. A aprovação e a execução permanecem separadas. Na Central, `quem-sou` indica o escopo da conexão quando o serviço não expõe a identidade. Os comandos `buscar` e `operacoes` usam o catálogo da conexão selecionada. As conexões pessoais do escritório, Portal e Central são gerenciadas em `conexoes listar|emitir|revogar`. Escolha a credencial pessoal com `firmaos --credencial-mcp ARQUIVO ferramentas`. Para pareamento e configuração privada use `integracao`. Para destino privado de teste do CRM use `destino-teste`. Use `transferir` para os originais, os arquivos do Portal e o logotipo.

Os links de `web abrir` usam a conta conectada no navegador. Confira a conta antes de agir. O cofre de credenciais de clientes é reservado ao titular dentro do aplicativo. Use `firmaos web abrir clientes --id UUID_DO_CLIENTE --atual` e conclua a ação na ficha. Consentimento, pareamento visual e outras interações do navegador continuam manuais. Não foi comprovada equivalência automática com cada botão da interface.

## Privacidade e diagnóstico

O login OAuth usa PKCE S256, valida o retorno local e guarda as credenciais no chaveiro do sistema. A renovação usa a sessão do perfil selecionado. `FIRMAOS_PERFIL` seleciona o perfil e `FIRMAOS_CLI_HOME` define um diretório absoluto de configuração. Em Unix, `FIRMAOS_CLI_STORAGE=file` opta pelo armazenamento local em texto simples com modo 0600, se necessário. Evite incluir segredos em argumentos, histórico ou logs.

Use `firmaos logout` para apagar a sessão OAuth local. Para revogar a conexão no servidor, abra `firmaos web abrir conexoes-mcp` ou use `conexoes revogar`. Exclua separadamente os arquivos de sessão nativa ou credenciais pessoais que tiver criado. Para desinstalar use `uv tool uninstall firmaos-saas-cli`.

Em scripts, trate saída diferente de zero como falha. Há códigos para entrada incorreta (2), autenticação ou permissão (3), operação recusada (4), falha de comunicação (5) e interrupção (130). Algumas ações especializadas retornam 1. Com `--json`, o erro final segue para stderr. Leia também o estado de cada item nos lotes.

## Desenvolvimento e licença

Na pasta que contém `setup.py`, com o uv instalado, execute

```sh
uv venv --python 3.13
uv pip install -e ".[test]"
uv run --no-project python -m pytest -q tests
uv build
```

Os testes do serviço hospedado e a geração de contratos usam uma árvore de desenvolvimento separada. A distribuição contém os catálogos e os módulos do terminal necessários para operar o cliente. Consulte a [cobertura](docs/paridade.md) e os [termos do CLI](LICENSE). A interface do terminal interativo vem do [CLI-Anything](https://github.com/HKUDS/CLI-Anything), com a [licença Apache 2.0](CLI-ANYTHING-LICENSE).

### Conferir os instaladores publicados

Depois de atualizar a página e os anexos da versão, execute [Verificar downloads publicados](https://github.com/bbpropulse/firmaos-saas-cli/actions/workflows/downloads.yml) no GitHub Actions. O teste abre o guia em Chromium, Firefox e WebKit e compara os três downloads com os arquivos gerados por `python installers/package.py`. Ele não executa os arquivos baixados nem acessa um escritório.
