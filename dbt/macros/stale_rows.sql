{#-
  Pre-hooks that remove what a merge cannot: rows the current batch no longer
  backs. A merge only inserts and updates, so an incremental model keyed below
  the grain the source revises keeps rows that stopped being true.

  Each deletes only within the scope the current batch speaks for, and only
  rows the batch contradicts. They run before the merge, so a failure between
  the two leaves no wrong row behind: the rows still in the table are the ones
  the batch would have written anyway, at worst with yesterday's values.

  Keys are compared as concatenated text rather than as tuples: BigQuery
  rejects multi-column IN, and PostgreSQL's concat skips nulls instead of
  propagating them, so the subqueries filter nulls out explicitly.
-#}

{#- bridge_invoices_vehicles: a vehicle taken off an invoice in the current
    batch. Without this the merge re-splits the invoice among the vehicles that
    remain and leaves the removed one with its old share, so the shares add up
    to more than the invoice and assert_rateio_reconstructs_invoice_value stops
    the run. An invoice whose vehicle list became empty loses all its rows. -#}
{% macro delete_stale_bridge_links() %}
    {%- if is_incremental() -%}
    delete from {{ this }}
    where concat(empresa, '|', codigo_boleto) in (
            select concat(empresa, '|', codigo_boleto)
            from {{ ref('int_invoices_latest') }}
            where empresa is not null and codigo_boleto is not null
        )
      and concat(empresa, '|', codigo_boleto, '|', codigo_veiculo) not in (
            select concat(empresa, '|', codigo_boleto, '|', codigo_veiculo)
            from {{ ref('int_invoice_vehicles') }}
        )
    {%- else -%}
    select 1
    {%- endif -%}
{% endmacro %}

{#- fact_delinquency_snapshot: the photograph of a day is the last batch of
    that day. A second run on the same day merges its batch over the first and,
    without this, keeps every invoice paid or cancelled in between as if it
    were still open that day. Only the day the current batch was taken is
    touched, per company; earlier photographs are never revised. -#}
{% macro delete_closed_from_todays_photo() %}
    {%- if is_incremental() -%}
    delete from {{ this }}
    where concat(empresa, '|', cast(dt_referencia as {{ sql_type('text') }})) in (
            select distinct concat(empresa, '|', cast({{ local_date('_extracted_at') }} as {{ sql_type('text') }}))
            from {{ ref('stg_sga__delinquency') }}
        )
      and concat(empresa, '|', codigo_boleto) not in (
            select concat(empresa, '|', codigo_boleto)
            from {{ ref('stg_sga__delinquency') }}
            where empresa is not null and codigo_boleto is not null
        )
    {%- else -%}
    select 1
    {%- endif -%}
{% endmacro %}
