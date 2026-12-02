-- An open invoice of a vehicle still in the collection queue, due before the
-- 180-day window, would sit in the spreadsheets with a frozen state. None
-- existed when the window was chosen (2026-12-01); one appearing means the
-- window must grow.
{{ config(enabled = target.type == 'bigquery', severity = 'warn') }}

with old_open as (
    select distinct empresa, codigo_boleto, nosso_numero
    from {{ ref('stg_sga__delinquency') }}
    where data_vencimento_original < date_sub({{ local_date('_extracted_at') }}, interval 180 day)
)

select o.empresa, o.nosso_numero, v.codigo_veiculo, v.descricao_situacao
from old_open o
join {{ ref('bridge_invoices_vehicles') }} b
    on b.empresa = o.empresa and b.codigo_boleto = o.codigo_boleto
join {{ ref('dim_vehicles') }} v
    on v.empresa = b.empresa and v.codigo_veiculo = b.codigo_veiculo and v.vigente
where upper(v.descricao_situacao) like 'INADIMPLENTE%'
   or upper(v.descricao_situacao) like 'REATIVA%'
   or upper(v.descricao_situacao) = 'ATIVO'
