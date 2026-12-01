-- One row per (invoice, vehicle) in the current batch: each invoice's vehicle
-- list taken apart. Shared by bridge_invoices_vehicles and its pre-hook, which
-- deletes the pairs this no longer contains (macros/stale_rows.sql).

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

select * from deduped
