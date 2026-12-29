# Comandos do FirmaOS

Esta versão oferece 111 formas de chamada, incluindo atalhos e nomes alternativos.
Para ver as opções, acrescente `--help`, como em `firmaos tarefas listar --help`.
Para conhecer as ferramentas do seu perfil, use `firmaos ferramentas`. Para verificar as operações disponíveis, use `firmaos operacoes`.

## Comandos gerais

| Comando | Função |
| --- | --- |
| `firmaos buscar TEXTO` | Localize ações por tema ou nome, com as permissões atuais. |
| `firmaos descrever NOME` | Mostre o contrato de uma ferramenta, ação da Central ou alias v1.*. |
| `firmaos destino-teste {autorizar&#124;revogar}` | Autorize ou revogue o destinatário privado de teste de um canal do CRM. |
| `firmaos diagnostico` | Confira a saúde e a descoberta OAuth públicas. Não inicia uma autorização. |
| `firmaos executar NOME` | Execute uma ferramenta pelo nome exato de tools/list. |
| `firmaos ferramentas [BUSCA]` | Liste as ferramentas disponíveis para a conexão. |
| `firmaos hoje` | Ferramenta `listar_meu_dia` |
| `firmaos integracao {consultar&#124;salvar&#124;prever-modelos&#124;prever-contas&#124;parear}` | Configure uma integração com o link privado emitido pelo MCP. |
| `firmaos login` | Entre pelo navegador. Escolha a conta, o escritório e o nível de acesso. |
| `firmaos logout` | Esqueça o acesso local. A revogação remota fica nas conexões da conta. |
| `firmaos operacao ALIAS` | Use uma operação v1.* ou consulte uma ação da Central pelo nome. |
| `firmaos operacoes [DOMINIO]` | Liste operações e ferramentas disponíveis no serviço atual. |
| `firmaos quem-sou` | Mostre a identidade autorizada ou o escopo da conexão na Central. |
| `firmaos repl` | Terminal interativo. Digite ajuda ou sair. Não salva histórico em disco. |
| `firmaos status` | Confirme o estado local da sessão OAuth sem imprimir credenciais. |
| `firmaos transferir {baixar-documento&#124;baixar-entrega&#124;enviar-arquivo&#124;enviar-logotipo&#124;baixar-envio-portal-escritorio&#124;baixar-extrato-original&#124;baixar-original-escritorio}` | Baixe originais e documentos do Portal ou envie arquivos privados. |

## Agenda

| Comando | Função |
| --- | --- |
| `firmaos agenda criar` | Ferramenta `cadastrar_compromisso` |
| `firmaos agenda editar IDENTIFICADOR` | Ferramenta `editar_compromisso` |
| `firmaos agenda listar` | Ferramenta `listar_compromissos` |
| `firmaos agenda ver IDENTIFICADOR` | Ferramenta `consultar_compromisso` |

## Andamentos

| Comando | Função |
| --- | --- |
| `firmaos andamentos lancar` | Ferramenta `lancar_andamento` |
| `firmaos andamentos listar IDENTIFICADOR` | Ferramenta `listar_andamentos` |
| `firmaos andamentos ver IDENTIFICADOR` | Ferramenta `consultar_andamento` |

## Api

| Comando | Função |
| --- | --- |
| `firmaos api conectar {escritorio&#124;plataforma&#124;portal&#124;equipe&#124;central}` | Emita uma conexão pessoal. Para escrever no escritório, use login OAuth. |
| `firmaos api descrever METODO ROTA` | Exiba os parâmetros, o corpo e os modelos OpenAPI da interface. |
| `firmaos api entrar {equipe&#124;portal&#124;titular}` | Login nativo opcional com o utilitário oficial do FirmaOS. Para OAuth use login. |
| `firmaos api executar METODO MODELO` | Use o OAuth do MCP ou a API da interface com --sessao. |
| `firmaos api listar [BUSCA]` | Consulte o catálogo local do SaaS. A API verifica a permissão ao executar. |
| `firmaos api renovar {equipe&#124;portal}` | Refaça o login da mesma conta e substitua a sessão. Nenhuma operação é repetida. |
| `firmaos api sessao` | Confira a validade local sem exibir a sessão nem consultar o servidor. |

## Aprovacao

| Comando | Função |
| --- | --- |
| `firmaos aprovacao candidatos ID` | Apresente todas as páginas da conferência de identidade individual. |
| `firmaos aprovacao consultar ID` | Mostre a prévia, o canal de confirmação e a validade deste pedido. |
| `firmaos aprovacao decidir REVISAO` | Decida a solicitação revisada. A execução individual é uma etapa separada. |

## Clientes

| Comando | Função |
| --- | --- |
| `firmaos clientes criar` | Ferramenta `cadastrar_cliente` |
| `firmaos clientes editar IDENTIFICADOR` | Ferramenta `editar_cliente` |
| `firmaos clientes listar` | Ferramenta `listar_clientes` |
| `firmaos clientes pessoas` | Ferramenta `listar_pessoas_do_escritorio` |
| `firmaos clientes ver IDENTIFICADOR` | Ferramenta `consultar_cliente` |

## Conexoes

| Comando | Função |
| --- | --- |
| `firmaos conexoes emitir {escritorio&#124;plataforma&#124;portal&#124;equipe&#124;central}` | Emita uma conexão pessoal. Para escrever no escritório, use login OAuth. |
| `firmaos conexoes listar {escritorio&#124;plataforma&#124;portal&#124;equipe&#124;central}` | Liste as próprias conexões sem expor credenciais. |
| `firmaos conexoes revogar {escritorio&#124;plataforma&#124;portal&#124;equipe&#124;central}` | Revogue somente a conexão pessoal identificada pelo UUID. |

## Conhecimento

| Comando | Função |
| --- | --- |
| `firmaos conhecimento artigos` | Ferramenta `buscar_artigos` |
| `firmaos conhecimento procedimentos` | Ferramenta `buscar_procedimentos` |

## Crm

| Comando | Função |
| --- | --- |
| `firmaos crm acao` | Ferramenta `processa_crm_v1` |
| `firmaos crm baixar-componente PACOTE COMPONENTE` | Salve um componente PDF de um pacote específico do CRM. |
| `firmaos crm baixar-documento VERSAO` | Salve o original de uma versão disponível no checklist do CRM. |
| `firmaos crm contato IDENTIFICADOR` | Ferramenta `consultar_contato` |
| `firmaos crm contatos` | Ferramenta `listar_contatos` |
| `firmaos crm funis` | Ferramenta `listar_funis_crm` |
| `firmaos crm oportunidade IDENTIFICADOR` | Ferramenta `consultar_oportunidade` |
| `firmaos crm oportunidades` | Ferramenta `listar_oportunidades` |
| `firmaos crm quadro` | Ferramenta `consultar_quadro_crm` |

## Exportar

| Comando | Função |
| --- | --- |
| `firmaos exportar campos-importados {tasks&#124;processes}` | Reúna todas as páginas do relatório de conferência em JSON. |
| `firmaos exportar funil-crm` | Exporte uma página do funil em CSV UTF-8, com a mesma marca da interface. |
| `firmaos exportar recibo-saida PEDIDO` | Salve o recibo de conferência da entrega em texto UTF-8. |
| `firmaos exportar transcricao REUNIAO` | Salve a transcrição original da reunião em texto UTF-8. |

## Financeiro

| Comando | Função |
| --- | --- |
| `firmaos financeiro despesas` | Ferramenta `listar_despesas` |
| `firmaos financeiro editar-despesa IDENTIFICADOR` | Ferramenta `editar_despesa` |
| `firmaos financeiro honorario IDENTIFICADOR` | Ferramenta `consultar_honorario` |
| `firmaos financeiro honorarios` | Ferramenta `listar_honorarios` |
| `firmaos financeiro lancar-despesa` | Ferramenta `cadastrar_despesa` |
| `firmaos financeiro movimentacoes` | Ferramenta `listar_movimentacoes` |

## Ged

| Comando | Função |
| --- | --- |
| `firmaos ged baixar DOCUMENTO` | Baixe o original e valide o SHA-256. Nunca sobrescreve o destino. |
| `firmaos ged concluir UPLOAD_ID` | Prepare a conclusão individual ou execute-a após a aprovação. |
| `firmaos ged consultar UPLOAD_ID` | Confira a validade, as partes faltantes ou o recibo de um envio. |
| `firmaos ged detalhes DOCUMENTO` | Consulte os metadados e vínculos da versão. |
| `firmaos ged enviar ARQUIVO` | Transfira até 50 MiB e prepare a aprovação pelo chat. |
| `firmaos ged listar` | Liste os documentos mais recentes visíveis nesta conexão. |
| `firmaos ged lote MANIFESTO` | Transfira um manifesto JSON ou JSONL e prepare grupos de até 100 arquivos. |

## Historico

| Comando | Função |
| --- | --- |
| `firmaos historico ativar MIGRACAO` | Ative o arquivo após a aprovação individual do manifesto. |
| `firmaos historico enviar ARQUIVO` | Envie o JSONL para conferência, sem aprovar ou importar registros. |
| `firmaos historico executar MIGRACAO` | Processe o arquivo já aprovado. Repita o comando para retomar do servidor. |
| `firmaos historico importar ENTRADA` | Importação direta, sem aprovação intermediária. Aceita JSON, JSONL ou -. |
| `firmaos historico link ORIGEM` | Grave o link privado para uso com historico enviar --link-arquivo. |
| `firmaos historico manifesto MIGRACAO` | Confira o resumo e os totais calculados pelo servidor. |
| `firmaos historico preparar MIGRACAO` | Prepare o pedido de aprovação do manifesto já conferido. |
| `firmaos historico progresso MIGRACAO` | Consulte a posição do plano ativado e o estado da execução. |

## Lote

| Comando | Função |
| --- | --- |
| `firmaos lote decidir REVISAO` | Após mostrar a prévia integral, use a frase exata do usuário. |
| `firmaos lote enviar OPERACAO ENTRADA` | Leia JSON ou JSONL com body, path_parameters e idempotency_key por item. |
| `firmaos lote retomar REVISAO` | Recupere recibos ou continue o manifesto já aprovado com execução. |
| `firmaos lote revisar ENTRADA` | Leia um recibo ou lista de IDs e apresente todas as páginas da prévia. |

## Prazos

| Comando | Função |
| --- | --- |
| `firmaos prazos calcular` | Ferramenta `calcular_prazo_juridico` |
| `firmaos prazos criar` | Ferramenta `cadastrar_prazo_manual` |
| `firmaos prazos escritorio` | Ferramenta `listar_prazos_do_escritorio` |
| `firmaos prazos listar IDENTIFICADOR` | Ferramenta `listar_prazos` |
| `firmaos prazos ver IDENTIFICADOR` | Ferramenta `consultar_prazo` |

## Processos

| Comando | Função |
| --- | --- |
| `firmaos processos atribuir IDENTIFICADOR` | Ferramenta `definir_responsavel_do_processo` |
| `firmaos processos criar` | Ferramenta `cadastrar_processo` |
| `firmaos processos dossie IDENTIFICADOR` | Ferramenta `consultar_dossie_processo` |
| `firmaos processos editar IDENTIFICADOR` | Ferramenta `editar_processo` |
| `firmaos processos instancia IDENTIFICADOR` | Ferramenta `cadastrar_instancia_do_processo` |
| `firmaos processos listar` | Ferramenta `listar_processos` |
| `firmaos processos relacionar IDENTIFICADOR` | Ferramenta `relacionar_processos_judiciais` |
| `firmaos processos responsavel IDENTIFICADOR` | Ferramenta `consultar_responsavel_do_processo` |
| `firmaos processos ver IDENTIFICADOR` | Ferramenta `consultar_processo` |

## Tarefas

| Comando | Função |
| --- | --- |
| `firmaos tarefas adicionar-lote` | Ferramenta `adicionar_lote_ao_plano_de_tarefas` |
| `firmaos tarefas aprovar-plano` | Ferramenta `aprovar_plano_de_tarefas` |
| `firmaos tarefas arquivar IDENTIFICADOR` | Ferramenta `arquivar_tarefa` |
| `firmaos tarefas arquivos IDENTIFICADOR` | Ferramenta `listar_arquivos_da_tarefa` |
| `firmaos tarefas comentar IDENTIFICADOR` | Ferramenta `comentar_tarefa` |
| `firmaos tarefas comentarios IDENTIFICADOR` | Ferramenta `listar_comentarios_da_tarefa` |
| `firmaos tarefas concluir IDENTIFICADOR` | Ferramenta `concluir_tarefa` |
| `firmaos tarefas criar` | Ferramenta `cadastrar_tarefa` |
| `firmaos tarefas editar IDENTIFICADOR` | Ferramenta `editar_tarefa` |
| `firmaos tarefas kanban` | Ferramenta `consultar_kanban_de_tarefas` |
| `firmaos tarefas listar` | Ferramenta `listar_tarefas` |
| `firmaos tarefas planos` | Ferramenta `consultar_planos_de_tarefas` |
| `firmaos tarefas retomar-plano` | Ferramenta `retomar_plano_de_tarefas` |
| `firmaos tarefas ver IDENTIFICADOR` | Ferramenta `consultar_tarefa` |

## Web

| Comando | Função |
| --- | --- |
| `firmaos web abrir ROTA` | Abra uma tela de 'web listar', como em 'web abrir tarefas --atual'. |
| `firmaos web listar [BUSCA]` | Consulte o catálogo offline de destinos. A lista não concede acesso. |
