-- One row per (invoice, vehicle), with the invoice value split evenly across
-- the vehicles it bills, so SUM(valor_rateado) per boleto always reconstructs
-- valor_boleto. Reproduces allocate_invoice_value_by_vehicle.
--
-- Incremental for the same reason as fact_invoices: extraction never returns
-- the full history, so raw covers 7,580 invoices against the 382,755 rows this
-- bridge has accumulated. Seeded by
-- sql/migrations/003_transplant_bridge_invoices_vehicles.sql.
--
-- A merge alone never drops a vehicle taken off an invoice; the pre-hook
-- delete_stale_bridge_links does (macros/stale_rows.sql).
--
-- NEVER run with --full-refresh against the real warehouse.
{{
    config(
        materialized = 'incremental',
        unique_key = ['empresa', 'codigo_boleto', 'codigo_veiculo'],
        incremental_strategy = 'merge',
        merge_exclude_columns = ['criado_em'],
        on_schema_change = 'fail',
        pre_hook = ["{{ assert_empresa_populated() }}", "{{ delete_stale_bridge_links() }}"],
        cluster_by = (['codigo_boleto'] if target.type == 'bigquery' else none),
    )
}}

-- depends_on: {{ ref('int_invoices_latest') }}
with deduped as (

    select * from {{ ref('int_invoice_vehicles') }}

)

select
    empresa,
    codigo_boleto,
    codigo_veiculo,
    -- Per company: the same codigo_boleto in both would otherwise pool their
    -- vehicles and halve each one's share.
    count(*) over (partition by empresa, codigo_boleto) as qtd_veiculos_boleto,
    valor_boleto / count(*) over (partition by empresa, codigo_boleto) as valor_rateado,

    {{ dbt.current_timestamp() }} as criado_em,
    {{ local_date('_extracted_at') }} as data_referencia

from deduped
