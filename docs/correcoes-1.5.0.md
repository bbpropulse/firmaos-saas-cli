# FirmaOS CLI 1.5.0

Esta versão muda a forma como o CLI informa conflitos, confirma gravações e retoma documentos. A instalação não envia registros ao FirmaOS.

## Antes de atualizar uma automação

- Em uma escrita recusada por conflito, a saída passa a ser **1**. O recibo continua disponível, inclusive em `--bruto`. Guarde o resultado antes de decidir se é preciso corrigir a entrada. O código **5** indica, entre outras possibilidades, que a resposta foi inconclusiva. Confira a gravação e preserve a chave original antes de repetir.
- Consulte `api descrever` para preencher os nomes aceitos. Em clientes, use `phone` e `notes`. Para vincular a nota ao processo, use `process_id`. As chaves não reconhecidas em objetos de cadastro agora geram erro. Dicionários livres continuam disponíveis quando previstos no contrato.
- Ao retomar o GED, use o mesmo manifesto, arquivos e ordem. Guarde o recibo privado do primeiro envio. Confira a entrada com `firmaos --json --dry-run ged lote manifesto.jsonl --retomar anterior.json`. A prévia valida os dados locais. A verificação do escritório ocorre na comunicação com o servidor.
- Os recibos antigos da versão 1.4.0 não guardavam o plano com tipo MIME e ID de requisição por item. Se a conferência recusar a entrada, recupere o tipo e os identificadores originais. Use `mime_type` e `request_id` no manifesto ou `--mime` e `--request-id` no envio individual. Confira as reservas existentes antes de iniciar outra tentativa.
- Evite sobrepor lotes de clientes em computadores ou diretórios de recibos diferentes. O bloqueio de concorrência é local, por escritório e operação. A decisão de aprovação continua sob controle do usuário.
- No terminal interativo, use aspas quando houver espaços, por exemplo `--dados @"C:\Meus arquivos\tarefa.json"`. No calendário, o dia inteiro começa e termina à meia-noite de Recife.

## Correções verificáveis

| Item | Comportamento esperado |
|---|---|
| N01 | Conflitos informados pelo MCP encerram a escrita com saída diferente de zero e preservam o recibo. |
| N02 | A sessão nativa sinaliza campos ignorados em cadastros de estrutura conhecida. |
| N03 | A criação de nota exige confirmação 201 e dados válidos antes de anunciar sucesso ou salvar a resposta. |
| N04 | O GED estabiliza o tipo MIME da reserva e permite retomar pelo recibo privado. |
| N05 | Execuções locais concorrentes de lotes da mesma operação de clientes são bloqueadas. |
| N06 | Baixas e estornos, mudança de papel, revogação de acesso ou convite e resumo por IA separam preparação e execução. |
| N07 | A criação na ferramenta agrupada de processos segue as mesmas regras do comando direto. |
| N08 | Criações agrupadas de processos, tarefas, clientes e CRM exigem a chave da operação. |
| N09 | Um estado desconhecido no resultado do lote interrompe a automação. |
| N10 | A conclusão individual do GED confere o identificador da reserva e o estado. |
| N11 | O recibo do lote é conferido antes de usar os IDs de aprovação. |
| N12 | O nome do arquivo e o cliente aplicável são comparados com o pedido de reserva. |
| N13 | Escritas com resultado interno vazio são sinalizadas como inconclusivas. |
| N14 | A sessão aplica as regras de valor de despesa em criação, edição, parcelamento e pagamento. |
| N15 | O CLI rejeita baixa futura, edição de despesa sem alterações e recebimento com valor inválido. |
| N16 | Datas de tarefa e limites de dia inteiro são conferidos antes do envio. |
| N17 | A prévia verifica os limites de telefone, nascimento, conteúdo e vínculo da nota. |
| N18 | A preparação de arquivos verifica o formato do Portal e o nome simples do GED. |
| N19 | O terminal interativo preserva as barras invertidas nos caminhos do Windows. |
