-- One row per (invoice, vehicle) of each company's latest
-- /listar/boleto-associado/periodo batch (extract/extract_invoice_vehicles.py):
-- the invoice as the SGA's own invoice report shows it, with the per-vehicle
-- values /listar/boleto does not carry.
--
-- An invoice without vehicles keeps one row with codigo_veiculo '0', as the
-- hub's boleto_foto does, so it is never silently dropped from the queue.
--
-- Values: valor_boleto and valor_pagamento arrive as '1009.60', the
-- per-vehicle totals as '1009,60'; br_number reads both.
-- BigQuery only: this entity came after the cutover and has no PostgreSQL raw.
{{ config(enabled = target.type == 'bigquery') }}

with batch as (

    select payload, _extracted_at, empresa
    from {{ sga_raw_latest_batch('invoice_vehicles') }} as raw_rows

), exploded as (

    select
        b.empresa,
        b._extracted_at,
        b.payload,
        v as veiculo,
        o as posicao
    from batch b
    left join unnest(json_query_array(b.payload, '$.veiculos')) as v with offset as o

), typed as (

    select
        empresa,
        nullif(trim(json_value(payload, '$.nosso_numero')), '')              as nosso_numero,
        coalesce(nullif(trim(json_value(veiculo, '$.codigo_veiculo')), ''), '0') as codigo_veiculo,
        nullif(trim(json_value(payload, '$.codigo_associado')), '')          as codigo_associado,
        nullif(trim(json_value(veiculo, '$.placa')), '')                     as placa,
        nullif(trim(json_value(payload, '$.codigo_tipo_boleto')), '')        as codigo_tipo_boleto,
        nullif(trim(json_value(payload, '$.tipo_boleto')), '')               as tipo_boleto,
        nullif(trim(json_value(payload, '$.codigo_situacao_boleto')), '')    as codigo_situacao_boleto,
        nullif(trim(json_value(payload, '$.situacao_boleto')), '')           as situacao_boleto,
        nullif(trim(json_value(veiculo, '$.situacao_veiculo')), '')          as situacao_veiculo,
        nullif(trim(json_value(veiculo, '$.codigo_regional')), '')           as codigo_regional,
        nullif(trim(json_value(veiculo, '$.codigo_voluntario')), '')         as codigo_voluntario,
        nullif(trim(json_value(veiculo, '$.codigo_cooperativa')), '')        as codigo_cooperativa,
        {{ br_number("json_value(payload, '$.valor_boleto')") }}             as valor_boleto,
        {{ br_number("json_value(payload, '$.valor_pagamento')") }}          as valor_pagamento,
        {{ br_number("json_value(veiculo, '$.total_taxas')") }}              as total_taxas,
        -- The SGA invoice report's "Valor por Veículo": fees plus products.
        {{ br_number("json_value(veiculo, '$.total_taxas_produtos')") }}     as valor_veiculo,
        safe_cast(json_value(payload, '$.data_emissao') as date)             as data_emissao,
        safe_cast(json_value(payload, '$.data_vencimento') as date)          as data_vencimento,
        safe_cast(json_value(payload, '$.data_vencimento_original') as date) as data_vencimento_original,
        safe_cast(json_value(payload, '$.data_pagamento') as date)           as data_pagamento,
        safe_cast(json_value(veiculo, '$.data_inicio_contrato_veiculo') as date) as data_contrato_veiculo,
        nullif(trim(json_value(payload, '$.mes_referente')), '')             as mes_referente,
        nullif(trim(json_value(payload, '$.nome_associado')), '')            as nome_associado,
        nullif(trim(json_value(payload, '$.celular')), '')                   as celular,
        _extracted_at,
        posicao
    from exploded

)

-- A vehicle listed twice on one invoice keeps its first listing.
select * except (posicao)
from typed
qualify row_number() over (
    partition by empresa, nosso_numero, codigo_veiculo order by posicao
) = 1
