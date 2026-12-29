# Validação do cliente

Instale o wheel em ambiente de teste isolado com Python 3.11 ou posterior e instale pytest e pytest-httpx. Rode `python -m pytest -q tests` usando o executável instalado no PATH. A [integração contínua](https://github.com/bbpropulse/firmaos-saas-cli/actions/workflows/ci.yml) verifica o pacote em Windows, macOS e Linux. O segundo teste de instalação é feito a partir do pacote de fontes.

Os testes usam sessões e dados fictícios. As chamadas de negócio não precisam de uma conta real. A validação dos geradores e a integração com um servidor de teste isolado são feitas separadamente na árvore interna do SaaS. Os testes específicos do armazenamento POSIX são restritos às plataformas compatíveis. Os testes de arquivos privados no Windows usam ACL.
