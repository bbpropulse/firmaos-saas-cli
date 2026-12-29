# FirmaOS SaaS CLI 1.4.0

O instalador traz o cliente, os contratos locais e a skill de operação. O servidor continua responsável pelas permissões e decisões de negócio. Instalar ou usar `--dry-run` não inicia uma importação.

## Cuidados ao atualizar

- Preserve recibos, entradas, justificativas, ordem e chaves dos lotes anteriores. Recibos da 1.3.0 podem não registrar a chave de uma resposta perdida ou a origem da justificativa colocada na ficha. Confira o resultado no escritório antes de mudar dados ou gerar chaves. Guarde o índice local de recibos.
- Ao receber um lote, leia cada item e confira as aprovações pendentes. Código 0 em uma preparação não comprova que o servidor já executou a alteração. Depois de uma falha de comunicação, confira o estado da operação antes de repetir.
- As opções de armazenamento de credenciais e as contas existentes são preservadas. Mantenha os arquivos em pasta pessoal. No Windows use uma unidade NTFS com permissões próprias.

## Lotes, histórico e GED

| Ref. | Comportamento |
|---|---|
| A1 | A associação ao cliente distingue o registro de origem da justificativa comum ou individual. |
| A2 | As chaves do grupo são registradas antes de transmitir, inclusive em uma interrupção sem resposta. |
| A3 | Os conflitos de partes contrárias são verificados antes de dividir a entrada em grupos. |
| A4 | O histórico confere separadores em texto e o indicador UTC minúsculo nas datas. |
| A5 | Ao retomar, o comprovante precisa corresponder às entradas da revisão. |
| A6 | O GED mantém os identificadores e orienta a conferência quando não é possível reconciliar um envio concluído. |

## MCP

| Ref. | Comportamento |
|---|---|
| M01 | A entrada genérica confere os itens da resposta do lote e sinaliza falha quando há recusa. |
| M02 | As operações com revisão ou resumo obrigatório conferem esses dados antes de preparar uma ação. |
| M03 | Categoria, cliente, identificação do processo, encerramento e exceções de importação passaram a ter validações condicionais. |
| M04 | Valores decimais em texto também precisam ser positivos no cadastro de despesas. |
| M05 | O fim do compromisso deve ser posterior ao início. |
| M06 | Use `--preparar` para parcelar despesa, remover compromisso e restaurar processo, tarefa ou documento da lixeira. A execução requer aprovação. |
| M07 | Retornos de escrita incompletos devem ser conferidos antes de repetir a tentativa. |
| M08 | O catálogo informa erro estruturado para descritores inválidos. |

## Interface, terminal e arquivos

| Ref. | Comportamento |
|---|---|
| UI01 | A sessão nativa recusa `--chave` onde a rota ignora esse cabeçalho, incluindo a criação de notas. |
| UI02 | A revisão é obrigatória nas 14 operações afetadas. Confira a posição do campo em `api descrever`. |
| UI03 | A API nativa confere campos e combinações próprias de agenda, processos, tarefas e CRM. |
| UI04 | Reservas e tickets precisam de resposta completa e contrato válido antes da gravação em arquivo. |
| UI05 | A mensagem de cliente duplicado distingue o caso em que a identidade precisa de revisão. |
| UI06 | `api executar` orienta o uso de comandos de arquivo próprios e removeu a opção binária sem rota compatível. |
| T01 | Leitura e gravação de arquivos usam os controles da plataforma, incluindo permissões do Windows. |
| T02 | O logotipo precisa ser um PNG ou JPEG decodificável de quadro único, até 10 MiB e 25 megapixels. |
| T03 | Resposta de saúde incompatível gera erro de protocolo no formato solicitado. |
