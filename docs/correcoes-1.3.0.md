# FirmaOS SaaS CLI 1.3.0

A edição 1.3.0 trata as 19 pendências da auditoria do CLI `f7648af1`. Os catálogos usam a revisão `af4a20f2` do SaaS. A instalação preserva as sessões OAuth e os recibos existentes. Instalar ou simular não inicia uma importação.

## Antes de retomar um trabalho

1. Confira o escritório e o perfil em `firmaos quem-sou`. Guarde o arquivo original, os recibos e a ordem dos registros. Uma interrupção de rede não prova uma recusa.
2. Nos lotes de clientes da versão 1.2.0 com justificativa, uma retomada idêntica pode recuperar as chaves pelo recibo da pasta padrão. Se o arquivo estiver em outro local ou tiver sido removido, recupere o recibo original, confira o resultado e preserve cada `idempotency_key` explicitamente. Pare se faltar essa informação.
3. No histórico, a opção `--nova-tentativa` exige uma recusa definitiva com recibo compatível. Confira a causa e a autorização antes de escrever. Se houve resposta perdida, preserve a chave e o recibo de origem mesmo após recuperar as permissões. Se a situação permanecer incerta, confira o resultado antes de continuar.
4. Confira integrações que usam `status`. Com o cofre fechado ou ainda não consultado, `authenticated` pode ser `null`. A consulta de estado local não abre o cofre. Verifique a identidade ativa com `quem-sou`.

## Prioridade alta

| ID | Comportamento da versão | Teste de regressão |
| --- | --- | --- |
| U1 | Tarefas, contatos e oportunidades exigem a revisão na URL. Restaure com `--filtro archived=false` e `--filtro expected_updated_at=DATA_COM_FUSO`. O comando rejeita um corpo em rotas sem corpo e mostra a decisão na prévia. | Três rotas, JSON inclusive nulo, formulário, arquivo, binário e controles de restauração. |
| L1 | Os dois caminhos de histórico conferem a grafia de cada UUID antes de iniciar o envio. A grafia legítima é preservada para a chave original. | Seis variações inválidas na linha 501 interrompem o arquivo antes de chamar o cliente, inclusive em prévia. |
| L2 | `historico importar` registra o grupo, a chave e o desfecho. A nova tentativa exige os mesmos dados, origem, escritório, conexão e prefixo de recibos. Uma recusa comprovada muda apenas a chave do grupo recusado. | Recusas 403 e 409 de origem, conflitos incertos, perda de resposta, múltiplas recusas, recibo editado e troca de conexão. |

Uma conferência da retomada pode ser feita offline com `firmaos --dry-run historico importar entrada.jsonl --origem SISTEMA --nova-tentativa recusa.json`. O servidor ainda precisa confirmar o escopo na execução. Sem identificação da conexão no recibo, a troca de chave fica bloqueada. Esse comando de importação grava diretamente ao receber `--confirmar` fora da simulação.

## Controle de entradas, aprovações e arquivos

| ID | Comportamento da versão |
| --- | --- |
| F13 | A geração aplica as regras fixas do SaaS às ferramentas de processos e CRM e a dez contratos de operação MCP. `api descrever` separa o contrato da sessão da projeção MCP. No cadastro de processos, a categoria é obrigatória. A criação de oportunidade no MCP requer contato e funil. |
| L3 | A chave automática considera a justificativa efetiva de telefone. Uma alteração após execução conhecida pede conferência e chave explícita. |
| L4 | A decisão confere o início, continuidade, identidade, totais, resumo, fim da paginação e comprovante da revisão. A última página sozinha não basta. |
| L5 | A aprovação do plano de tarefas exige etapas separadas. A preparação confere a revisão e os totais disponíveis. A execução exige o identificador da aprovação. |
| L6 | O GED rejeita tamanhos e resumos divergentes na conclusão. Em uma repetição sem metadados, consulta o progresso uma vez. Se não houver prova suficiente, interrompe e exige conferência. |
| M1 | Os atalhos para criar ou editar compromissos e despesas e criar prazo manual aceitam `--preparar`. Para executar após aprovação, repita os dados e a chave com `--confirmar --aprovacao UUID`. Em compromissos a chave corresponde ao UUID de `request_id`. |
| U2 | Três downloads do Portal exigem saída nova e validam resposta completa, tipo e tamanho. O terminal descarta HTML, arquivo vazio e resposta parcial. |
| U3 | O extrato da sessão nativa deve ter de 1 byte a 10 MiB, com formato CSV ou OFX. A chamada MCP continua limitada a 512 KiB incluindo a codificação. |
| U4 | A sessão nativa valida chaves UUID nas quatro criações manuais, filtros e intervalo da agenda, e o corpo privado do Asaas. |
| T1 | A simulação do logotipo verifica o mesmo arquivo local do envio, inclusive assinatura PNG ou JPEG, limite de 10 MiB, tamanho e SHA-256 quando informados. A troca continua sujeita à conferência pelo titular. |
| T2 | Erros de protocolo, ferramentas sem nome e cursores malformados retornam erro estruturado de código 5. Erros de domínio válidos mantêm o código 4. |

## Outros ajustes

| ID | Comportamento da versão |
| --- | --- |
| M2 | O terminal exige chaves válidas nas ferramentas e rejeita chaves repetidas no lote genérico. |
| M3 | Consultas de aprovações, campos importados, painel de migração e prévia de reversão aceitam limites de 1 a 100 e deslocamento não negativo. |
| T3 | `status` informa `local_record`, `credentials_state` e `online_verified`. Credenciais ausentes em arquivo resultam em `incomplete`. O estado `vault_unchecked` identifica um cofre ainda não consultado. |
| T4 | `web abrir` aceita `atendimentos/tasks`, `atendimentos/indicators`, `tarefas/archived`, `tarefas/reviews` e `tarefas/fatal`, com seleção opcional de escritório. |
| T5 | O inventário calcula os 119 pares da API sem alias direto do escritório e atualiza o guia durante a geração. |

Consulte os [resultados da suíte](../tests/TEST.md) e os [limites de cobertura](paridade.md). A autorização efetiva continua sendo decidida pelo servidor para cada operação.
