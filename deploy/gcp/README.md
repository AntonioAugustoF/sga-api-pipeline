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
| BigQuery `raw` e `analytics` | o data warehouse, na região `southamerica-east1` |
| Secret Manager | credenciais do SGA, webhook do Discord, URL do healthcheck |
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

## Comportamento do runner

- Cada extração roda isolada; uma falha não impede as outras. Cada uma tem
  **1 retry após 10 min** (`EXTRACTION_RETRIES`, `EXTRACTION_RETRY_DELAY_SECONDS`).
- O dbt só roda se todas as extrações independentes chegaram.
- A reconciliação de boletos (`invoice-lookups`) roda depois, sem retry, não
  bloqueia o dbt e falha a execução depois dele.
- Timeout total de 6h (`RUN_TIMEOUT_SECONDS`); o do Cloud Run é 6h15 só como
  rede de segurança, para o runner sempre conseguir alertar antes de ser morto.
- **Max retries do job = 0**: quem repete é o runner, por extração. Um retry
  do job inteiro refaria o que já tinha chegado e mandaria um segundo alerta.
- O Discord recebe **um** alerta, só com o resultado final; uma tentativa que o
  retry recupera não alerta ninguém.
