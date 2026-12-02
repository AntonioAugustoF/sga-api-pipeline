-- The current record of every vehicle, for controladoria-hub's hub.veiculo:
-- the situation, contract date and plate its cobrança spreadsheets read, from
-- the same run as mart_cobranca_boletos. Only the columns the hub needs and no
-- personal data, so the hub's account can be given this table and nothing
-- else. BigQuery only.
{{ config(materialized = 'table', enabled = target.type == 'bigquery', cluster_by = ['empresa']) }}

select
    v.empresa,
    v.codigo_veiculo,
    upper(v.placa) as placa,  -- staging lowercases; the hub and the SGA use capitals
    v.codigo_associado,
    v.codigo_voluntario,
    v.codigo_regional,
    v.codigo_cooperativa,
    v.codigo_situacao,
    upper(v.descricao_situacao) as descricao_situacao,
    v.data_contrato,
    v.data_cadastro,
    v.data_reativacao,
    {{ dbt.current_timestamp() }} as criado_em
from {{ ref('dim_vehicles') }} v
where v.vigente
