# Uso da interface e cobertura do terminal

Use `firmaos ferramentas` para saber o que a conexão autoriza agora. Em um escritório com restrições personalizadas, o MCP determina as ações disponíveis a partir do usuário, da autorização concedida e do registro. As telas usam a sessão do navegador. Em `firmaos api executar`, o padrão é OAuth do escritório pelo MCP. Para escolher a API nativa, informe explicitamente uma sessão da aplicação em `--sessao`. As permissões das duas sessões são independentes.

## Encontrar uma tela

```sh
firmaos web listar
firmaos web listar conciliacao
firmaos web abrir atendimentos/pipeline --url-only
firmaos web abrir atendimentos/board --url-only
firmaos web abrir atendimentos/indicators --url-only
firmaos web abrir tarefas/reviews --url-only
firmaos web listar --escopo portal
firmaos --json web listar --escopo central
firmaos web abrir conexoes-mcp
firmaos web abrir tarefas --atual
firmaos web abrir tarefas/kanban --escritorio meu-escritorio --url-only
firmaos web abrir processos --id 00000000-0000-4000-8000-000000000001 --atual
firmaos web abrir portal --escritorio meu-escritorio
firmaos --dry-run web abrir plataforma/escritorios
```

- `web listar` funciona offline. Os 85 destinos incluem 48 caminhos do escritório e do seletor de escritório, 32 atalhos de seção, quatro destinos da Central e uma entrada do Portal. Quatorze destinos também aceitam `--id UUID`. O nome do destino aparece na primeira coluna.
- `web abrir` abre a página oficial em uma aba. Use `--url-only` para imprimir o link. O terminal não anexa sessão, token ou código de aprovação ao endereço. Formulários e ações que exigem interação continuam no navegador.
- Sem subpasta, o navegador usa a seleção habitual. `--atual` lê a subpasta de `consultar_escritorio_atual` no MCP. Se a subpasta não estiver definida, a operação para antes de abrir a tela. Confira a identidade no navegador antes de qualquer ação.
- Para trabalhar offline, use `--escritorio SLUG` com o trecho do link após `/app/escritorio/`. Em `api executar`, a opção `--escritorio` tem outra função e recebe o UUID do escritório.
- Para a Central, use os nomes iniciados por `plataforma/`. No Portal, o acesso depende da conta do cliente e da subpasta. A sessão de um integrante da equipe não concede acesso como cliente.

## O que foi conferido

A versão 1.5.0 usa o servidor e a interface de `e9d33550`. O terminal oferece os dois atalhos do CRM, `atendimentos/pipeline` para o funil e `atendimentos/board` para o quadro anterior. A conta aberta no navegador determina a visão disponível. Consulte os [resultados por perfil](../tests/TEST.md).

O [inventário de contratos](paridade.csv) cruza a lista permitida do SaaS com as rotas locais de FastAPI e o catálogo empacotado. Uma linha representa um método e um modelo de caminho. O mesmo caminho pode admitir vários métodos. Uma única tarefa do usuário pode envolver várias linhas, validações, aprovações e respostas.

| Medida | Quantidade |
| --- | ---: |
| Combinações de caminho concreto e método verificadas no gerador | 849 |
| Modelos de caminho da API SaaS | 631 |
| Pares de método e modelo da API SaaS | 772 |
| Pares presentes em `api listar` | 744 |
| Caminhos distintos desses 744 pares | 608 |
| Pares com alias direto no catálogo de perfil do MCP do escritório | 627 |
| Pares em comum entre API do CLI e catálogo de perfil | 625 |

Os 744 pares incluem 697 do escritório, 30 da Central, 14 do Portal, dois do perfil e um do painel. O catálogo local informa quais contratos existem. A execução exige as permissões e os dados de entrada do servidor. A contagem exclui a descoberta dinâmica de ferramentas compostas, os métodos auxiliares do protocolo e a conferência manual de cada botão.

Para ver o contrato e distinguir as duas formas de acesso, use consultas como estas.

```sh
firmaos ferramentas tarefa
firmaos operacoes
firmaos api listar /office/tasks
firmaos api descrever GET /api/v1/office/tasks
```

O CLI 1.5.0 também traz 589 nomes de ferramentas dos três serviços e 627 operações com alias para validação local. Dessas operações, 21 admitem envio em lote. A descoberta online continua a usar o perfil real. `api descrever` informa a modalidade e a credencial. As rotas de bloco do CRM e as exportações que a interface compõe no navegador têm comandos específicos no [guia do terminal](../README.md).

## Diferenças relevantes

- Existem 119 pares da API do CLI sem um alias direto do MCP do escritório. Entre eles estão os contratos do Portal e da Central, que também oferecem ferramentas próprias. Alguns usam fluxos especializados, como os pedidos de aprovação e a entrega de arquivos.
- A API genérica exclui 28 pares relativos a credenciais e ativação, integrações privadas, autorização OAuth, callbacks e funções internas. Para funções reservadas, use `conexoes`, `api entrar`, `integracao`, `destino-teste` e o navegador. A listagem e a revogação de conexões pessoais têm aliases específicos no MCP do escritório. A gestão dessas conexões também fica em `web abrir conexoes-mcp`.
- A autorização no navegador, o aceite de convites, a exibição de credenciais privadas e o pareamento visual de canais podem depender de uma interação humana no fluxo oficial. Abrir a tela não executa a ação. Rotas reservadas à edição dedicada, como Drive, ficam fora do catálogo de navegação SaaS.
- O levantamento estático encontrou referências diretas a 173 dos 631 caminhos em `apps/frontend/src/services`. Outros 159 têm possíveis referências por composição de prefixos. Os 299 restantes não tiveram correspondência estática. Esses números classificam caminhos do servidor. Eles não medem a porcentagem de botões ou tarefas atendidas.
- As colunas `ui_direct` e `ui_candidates` mostram referências ao caminho, compartilhadas por seus métodos. O analisador identifica literais, constantes e algumas combinações de prefixo e argumento. Operações construídas em tempo de execução ou fora da pasta analisada podem não aparecer. O inventário não executa os endpoints nem comprova acesso por perfil. Use testes com contas fictícias por fluxo antes de afirmar equivalência funcional.
