-- Every invoice the delinquency listing says is open, due within the
-- cobrança window, must be in mart_cobranca_boletos: the spreadsheets cannot
-- chase an invoice they never received. The two listings are minutes apart,
-- so a handful can differ (an invoice issued or paid in between); more means
-- the invoice-vehicle extraction lost a slice.
--
-- 'migração de sistema' invoices are left out: /listar/boleto-associado/periodo
-- never returns them (14 open in guardian on 2026-12-01), so the hub never had
-- them either.
{{ config(enabled = target.type == 'bigquery', warn_if = '>0', error_if = '>50') }}

select d.empresa, d.nosso_numero, d.data_vencimento_original
from (
    select distinct empresa, nosso_numero, data_vencimento_original, _extracted_at
    from {{ ref('stg_sga__delinquency') }}
    where coalesce(descricao_tipo_boleto, '') <> 'migração de sistema'
) d
left join (select distinct empresa, nosso_numero from {{ ref('mart_cobranca_boletos') }}) m
    on m.empresa = d.empresa
   and m.nosso_numero = d.nosso_numero
where m.nosso_numero is null
  and d.data_vencimento_original between date_sub({{ local_date('d._extracted_at') }}, interval 180 day)
                                     and date_add({{ local_date('d._extracted_at') }}, interval 45 day)
