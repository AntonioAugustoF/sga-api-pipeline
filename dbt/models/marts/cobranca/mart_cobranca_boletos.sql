-- The cobrança spreadsheets' input, one row per (empresa, invoice, vehicle):
-- the hub's boleto_foto, built from the warehouse instead of the hub's own
-- 09:30 call to the SGA. Rebuilt from the latest invoice_vehicles batch of each
-- company, so after the morning run it is the 09:30 picture and after the
-- night run the 04:00 one.
--
-- situacao_veiculo is the situation the invoice listing reports for the
-- vehicle, which is what the spreadsheets have always shown and what the
-- comparison against the hub validates. situacao_veiculo_cadastro is the
-- vehicle's own record (dim_vehicles, same run) for checking the two agree.
-- BigQuery only.
{{
    config(
        materialized = 'table',
        enabled = target.type == 'bigquery',
        cluster_by = ['empresa', 'nosso_numero'],
    )
}}

with boletos as (

    select * from {{ ref('stg_sga__invoice_vehicles') }}

), vehicles as (

    select empresa, codigo_veiculo, upper(descricao_situacao) as situacao_veiculo_cadastro,
           codigo_situacao as codigo_situacao_cadastro, data_contrato
    from {{ ref('dim_vehicles') }}
    where vigente

), volunteers as (

    select empresa, codigo_voluntario, upper(nome) as nome_voluntario
    from {{ ref('dim_volunteers') }}

)

select
    b.empresa,
    b.nosso_numero,
    b.codigo_veiculo,
    b.codigo_associado,
    b.placa,
    b.codigo_tipo_boleto,
    b.tipo_boleto,
    b.codigo_situacao_boleto,
    b.situacao_boleto,
    b.situacao_veiculo,
    v.situacao_veiculo_cadastro,
    v.codigo_situacao_cadastro,
    b.codigo_regional,
    b.codigo_voluntario,
    vo.nome_voluntario,
    b.codigo_cooperativa,
    b.valor_boleto,
    b.valor_pagamento,
    b.total_taxas,
    b.valor_veiculo,
    b.data_emissao,
    b.data_vencimento,
    b.data_vencimento_original,
    b.data_pagamento,
    coalesce(b.data_contrato_veiculo, v.data_contrato) as data_contrato_veiculo,
    b.mes_referente,
    b.nome_associado,
    b.celular,
    b._extracted_at as extraido_em,
    {{ local_date('b._extracted_at') }} as data_referencia,
    {{ dbt.current_timestamp() }} as criado_em
from boletos b
left join vehicles v
    on v.empresa = b.empresa
   and v.codigo_veiculo = b.codigo_veiculo
left join volunteers vo
    on vo.empresa = b.empresa
   and vo.codigo_voluntario = b.codigo_voluntario
