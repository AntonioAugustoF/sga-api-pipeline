# Deploy no Google Cloud (BigQuery + Cloud Run Job + Cloud Scheduler)

O pipeline roda uma vez por noite como um **Cloud Run Job**: o Cloud Scheduler
dispara o job às 04:00 (America/Sao_Paulo), o container executa
`python -m orchestrators.run_pipeline` uma vez e termina com o status da
execução. Não há servidor ligado entre uma noite e outra.

| Peça | O que faz |
|---|---|
| Artifact Registry `sga` | guarda a imagem do job |
| Cloud Run Job `sga-pipeline` | roda extração → dbt build, 1 task, 2 vCPU / 2 GiB, timeout 6h15 |
| Cloud Scheduler `sga-pipeline-daily` | dispara o job às 04:00 |
| BigQuery `raw`, `raw_guardian` e `analytics` | o data warehouse, na região `southamerica-east1`: um raw por empresa, um analytics para todas |
| Secret Manager | credenciais do SGA (de cada empresa), webhook do Discord, URL do healthcheck |
| Conta de serviço `sga-pipeline` | identidade do job (dbt usa ADC/oauth com ela, sem chave em arquivo) |
| Conta de serviço `sga-scheduler` | só pode disparar o job |
| healthchecks.io | dead-man's switch: avisa quando a execução **não acontece** |

Os scripts estão em `deploy/gcp/` e são idempotentes: rodar de novo só cria o
que falta e atualiza o resto.

---

## 1. Instalar e autenticar o gcloud

```powershell
winget install Google.CloudSDK
```

Feche e abra o terminal (o PATH muda) e confira:

```powershell
gcloud --version
bq version
```

Autentique com a sua conta Google:

```powershell
gcloud auth login
```

Para rodar dbt ou scripts localmente contra o BigQuery (opcional):

```powershell
gcloud auth application-default login
```

## 2. Projeto e faturamento

Se o projeto ainda não existe (o id precisa ser único no mundo):

```powershell
gcloud projects create <PROJECT_ID>
gcloud billing accounts list
gcloud billing projects link <PROJECT_ID> --billing-account=<BILLING_ACCOUNT_ID>
```

## 3. Alerta de orçamento de US$ 1

O `setup.ps1` tenta criar o orçamento sozinho (`-BillingAlert 1`, padrão), com
avisos em 50%, 90% e 100%. Se ele avisar que não conseguiu (permissão na conta
de faturamento, ou conta de faturamento em reais), crie pelo console:

1. https://console.cloud.google.com/billing → sua conta → **Orçamentos e alertas** → **Criar orçamento**.
2. Escopo: só o projeto do pipeline.
3. Valor: **US$ 1** (se a conta for em BRL, use o equivalente, ~R$ 6).
4. Limites: 50%, 90%, 100% do gasto real; marque o envio de e-mail aos administradores.

O orçamento **avisa, não bloqueia** gasto. O custo esperado é de centavos por
mês (uma execução diária de job, poucos GB no BigQuery, dentro das cotas
gratuitas na maior parte).

## 4. Dead-man's switch (healthchecks.io)

1. Crie uma conta gratuita em https://healthchecks.io e um check novo.
2. **Schedule:** Cron `0 4 * * *`, timezone `America/Sao_Paulo`.
3. **Grace time:** 7 horas (a execução pode durar até 6h).
4. Configure a integração de notificação (e-mail e/ou Discord).
5. Copie a **ping URL** — ela é um segredo (quem tem a URL pode marcar o check
   como OK). O `setup.ps1` vai pedi-la.

O job manda `/start` ao começar, a URL pura ao terminar bem e `/fail` ao falhar.
Se nada chegar até 10:00, o healthchecks.io avisa — é isso que cobre o
scheduler que não disparou, a credencial expirada e o container morto antes do
Python subir.

## 5. Primeira execução: infraestrutura e imagem

Na raiz do repositório:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\deploy\gcp\setup.ps1 -ProjectId <PROJECT_ID> -InfraOnly
```

O script pede, um por vez e sem eco na tela, os valores dos segredos:
`API_BASE_URL`, `API_KEY`, `SYSTEM_USER`, `SYSTEM_PASSWORD`,
`DISCORD_WEBHOOK_URL`, `HEALTHCHECK_URL` e (opcional) `DISCORD_ALERT_USER_ID`.
Eles vão direto para o Secret Manager pela entrada padrão do gcloud — nunca
ficam em linha de comando, arquivo ou histórico do terminal.

Com `-InfraOnly` ele para depois de publicar a imagem: ainda **não** cria o job
do pipeline nem o agendamento.

Ele também cria os datasets `raw`, `raw_guardian` e `analytics` e, em cada
dataset raw, as tabelas `payloads` e `batches` (DDL versionada em
`sql/ddl/bigquery/010_raw_schema.sql`, `CREATE ... IF NOT EXISTS`: no `raw`
que já existe é um no-op). O `raw_guardian` é criado mesmo com a Guardian
desligada, para que ligá-la depois seja só trocar `-Empresas`.

> Na primeira chamada o `bq` pode pedir para inicializar o `.bigqueryrc`;
> responda e rode o script de novo.

## 6. O SGA aceita o IP do Google?

Antes de migrar qualquer coisa, confirme que a Hinova aceita requisições vindas
do Cloud Run:

```powershell
.\deploy\gcp\test_sga_login.ps1 -ProjectId <PROJECT_ID>
```

Ele cria um job separado (`sga-login-check`) com a mesma imagem e só os
segredos do SGA, e roda `python -m scripts.check_sga_login`: **uma** requisição
de autenticação, sem retry, nada extraído ou gravado. O log mostra o IP de
saída e o resultado.

Para testar as credenciais da Guardian (os segredos dela precisam existir,
veja a seção 10):

```powershell
.\deploy\gcp\test_sga_login.ps1 -ProjectId <PROJECT_ID> -Empresa guardian
```

- **Aceitou:** siga para o passo 7.
- **HTTP 401/403 de allow-list:** o IP de saída do Cloud Run **não é fixo**.
  Para ter um IP fixo é preciso sair por uma VPC com Cloud NAT e IP reservado
  (tem custo mensal); só então pedir à Hinova a liberação desse IP.

## 7. Job e agendamento

```powershell
.\deploy\gcp\setup.ps1 -ProjectId <PROJECT_ID>
```

Isso refaz a imagem, cria/atualiza o Cloud Run Job e o Cloud Scheduler.
Repita o mesmo comando sempre que o código mudar: cada execução publica uma
imagem nova (tag `data-commit`) e aponta o job para ela.

Para trocar um segredo (senha nova, webhook novo):

```powershell
.\deploy\gcp\setup.ps1 -ProjectId <PROJECT_ID> -UpdateSecrets
```

## 8. Rodar manualmente

```powershell
gcloud run jobs execute sga-pipeline --region=southamerica-east1 --project=<PROJECT_ID> --wait
```

`--wait` segura o terminal até o fim e devolve erro se a execução falhar.
Também dá para disparar o agendamento como se fosse 04:00:

```powershell
gcloud scheduler jobs run sga-pipeline-daily --location=southamerica-east1 --project=<PROJECT_ID>
```

## 9. Ler os logs

O stdout do container é o log (no container `LOG_TO_FILE=false` e
`LOG_FORMAT=json`, então cada linha tem severidade própria no Cloud Logging).

Últimas execuções:

```powershell
gcloud run jobs executions list --job=sga-pipeline --region=southamerica-east1 --project=<PROJECT_ID>
```

Logs da última hora:

```powershell
gcloud logging read "resource.type=cloud_run_job AND resource.labels.job_name=sga-pipeline" --project=<PROJECT_ID> --freshness=1h --order=asc --format="value(timestamp,severity,jsonPayload.message)"
```

Só erros: acrescente `AND severity>=ERROR` ao filtro. No console:
**Cloud Run → Jobs → sga-pipeline → Logs**. Ao final de cada execução há um
resumo por etapa (`Run summary`: etapa, status, tentativas, duração).

## 10. Segunda empresa (Guardian)

O pipeline extrai mais de um SGA da Hinova na mesma execução. Cada empresa
tem credenciais próprias e o seu próprio dataset raw, com o mesmo layout; os
códigos de uma não têm relação com os da outra (o `codigo_veiculo` 1234 da
Guardian não é o 1234 da Company). No `analytics` as tabelas trazem a coluna
`empresa` (`company` ou `guardian`).

Multiempresa é **só BigQuery**: com `guardian` em `EMPRESAS`, o pipeline recusa
`RAW_TARGETS` com `postgres` e `DBT_TARGET` diferente de `bq` logo na
validação da configuração.

### Variáveis de ambiente

| Variável | Onde | Padrão | Uso |
|---|---|---|---|
| `EMPRESAS` | env do job (`-Empresas`) | `company` | lista, na ordem de execução: `company`, `guardian`. Nome desconhecido, repetido ou lista vazia derruba a execução |
| `BQ_RAW_DATASET` | env do job | `raw` | raw da Company (o de produção, inalterado) |
| `BQ_RAW_DATASET_GUARDIAN` | env do job | `raw_guardian` | raw da Guardian; não pode ser igual ao da Company |
| `GUARDIAN_API_KEY` | segredo `sga-guardian-api-key` | — | obrigatória com a Guardian ligada |
| `GUARDIAN_SYSTEM_USER` | segredo `sga-guardian-system-user` | — | obrigatória com a Guardian ligada |
| `GUARDIAN_SYSTEM_PASSWORD` | segredo `sga-guardian-system-password` | — | obrigatória com a Guardian ligada |
| `GUARDIAN_API_BASE_URL` | segredo `sga-guardian-api-base-url` | `API_BASE_URL` | opcional; só se o host da Guardian for outro |

`API_BASE_URL` é compartilhada. As credenciais da Guardian **nunca** caem para
as da Company: faltando uma, a execução falha dizendo qual. Para rodar
localmente, acrescente as mesmas variáveis ao seu `.env`.

### Ligar a Guardian

```powershell
.\deploy\gcp\setup.ps1 -ProjectId <PROJECT_ID> -Empresas company,guardian
```

O script pede os três segredos da Guardian (e, opcional, a URL própria), dá à
conta de serviço acesso a cada um, e publica o job com
`EMPRESAS=company,guardian`. Sem `-Empresas` (padrão `company`) os segredos da
Guardian não são pedidos nem entregues ao job, e a execução é a de antes.

Ordem recomendada: modelos do dbt com a coluna `empresa` já publicados (a
reconciliação de boletos filtra `fact_invoices_base` por `empresa`), depois
`test_sga_login.ps1 -Empresa guardian`, depois o `setup.ps1` acima, depois uma
execução manual (passo 8).

## Comportamento do runner

- As empresas rodam em sequência, na ordem de `EMPRESAS`: todas as extrações
  da primeira, depois todas da segunda — nunca em paralelo, porque a API do
  SGA bloqueia o token numa rajada. Cada empresa autentica com as próprias
  credenciais e grava no próprio raw.
- As etapas levam o nome da empresa (`company:extract-vehicles`,
  `guardian:extract-invoice-lookups`); o resumo, o alerta do Discord e o
  corpo do healthcheck dizem em qual empresa a falha aconteceu.
- Cada extração roda isolada; uma falha não impede as outras. Cada uma tem
  **1 retry após 10 min** (`EXTRACTION_RETRIES`, `EXTRACTION_RETRY_DELAY_SECONDS`).
- O dbt roda **uma vez**, para todas as empresas, e só se todas as extrações
  independentes de todas as empresas chegaram.
- A reconciliação de boletos (`invoice-lookups`) roda depois, uma por
  empresa, sem retry, não bloqueia o dbt e falha a execução depois dele.
- Timeout total de 6h (`RUN_TIMEOUT_SECONDS`); o do Cloud Run é 6h15 só como
  rede de segurança, para o runner sempre conseguir alertar antes de ser morto.
- **Max retries do job = 0**: quem repete é o runner, por extração. Um retry
  do job inteiro refaria o que já tinha chegado e mandaria um segundo alerta.
- O Discord recebe **um** alerta, só com o resultado final; uma tentativa que o
  retry recupera não alerta ninguém.
