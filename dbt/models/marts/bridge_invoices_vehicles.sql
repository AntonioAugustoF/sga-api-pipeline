-- One row per (invoice, vehicle), with the invoice value split evenly across
-- the vehicles it bills, so SUM(valor_rateado) per boleto always reconstructs
-- valor_boleto. Reproduces allocate_invoice_value_by_vehicle.
--
-- Incremental for the same reason as fact_invoices: extraction never returns
-- the full history, so raw covers 7,580 invoices against the 382,755 rows this
-- bridge has accumulated. Seeded by
-- sql/migrations/003_transplant_bridge_invoices_vehicles.sql.
--
-- NEVER run with --full-refresh against the real warehouse.
{{
    config(
        materialized = 'incremental',
        unique_key = ['empresa', 'codigo_boleto', 'codigo_veiculo'],
        incremental_strategy = 'merge',
        merge_exclude_columns = ['criado_em'],
        on_schema_change = 'fail',
        pre_hook = ["{{ assert_empresa_populated() }}"],
        cluster_by = (['codigo_boleto'] if target.type == 'bigquery' else none),
    )
}}

with invoices as (

    select empresa, codigo_boleto, valor_boleto, veiculo, _extracted_at
    -- The listing plus the open invoices it did not bring; see int_invoices_latest.
    from {{ ref('int_invoices_latest') }}

), exploded as (

    -- stg_sga__invoices serialises the vehicle list for relational storage;
    -- this is where it is taken apart again. An invoice with no vehicles
    -- contributes no rows, matching the dropna in the pandas version.
    select
        i.empresa,
        i.codigo_boleto,
        {% if target.type == 'bigquery' %}codigo_veiculo{% else %}v.codigo_veiculo{% endif %},
        i.valor_boleto,
        i._extracted_at
    from invoices i
    {% if target.type == 'bigquery' -%}
    cross join unnest(split(i.veiculo, ',')) as codigo_veiculo
    {%- else -%}
    cross join lateral unnest(string_to_array(i.veiculo, ',')) as v(codigo_veiculo)
    {%- endif %}
    where i.veiculo is not null
      and i.veiculo <> ''

), deduped as (

    -- drop_duplicates on (boleto, veiculo): the same vehicle listed twice on one
    -- invoice must not halve everyone's share.
    select distinct empresa, codigo_boleto, codigo_veiculo, valor_boleto, _extracted_at
    from exploded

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
