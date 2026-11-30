-- Named after the production table rather than pluralised: at cutover this
-- becomes a schema swap, not a rename.
-- Incremental for the reason spelled out in dim_regionals: the legacy path
-- accumulates and never deletes, so rebuilding from current state would drop
-- whatever the API stops returning.
--
-- One row per (empresa, codigo_situacao): each company has its own status
-- codes. situacao_base, grupo and na_carteira harmonise them for reporting
-- across companies (macros/situacao_base.sql, seeds/situacao_grupos.csv).
--
-- The harmonised columns are a function of the description and of the seed,
-- not of the batch, so every stored row is recomputed on each run rather than
-- only the codes in today's batch: a status the API stopped returning still
-- gets its grupo, and a change to the seed reaches every row. The table holds
-- a few dozen rows, so re-merging all of them costs nothing.
{{
    config(
        materialized = 'incremental',
        unique_key = ['empresa', 'codigo_situacao'],
        incremental_strategy = 'merge',
        merge_exclude_columns = ['criado_em'],
        on_schema_change = 'fail',
        pre_hook = ["{{ assert_empresa_populated() }}"],
    )
}}

with current_batch as (

    select
        empresa,
        codigo_situacao,
        descricao_situacao,
        cor_linha,
        cor_fonte,
        situacao_ativa,
        {{ local_date('_extracted_at') }} as data_referencia
    from {{ ref('stg_sga__statuses') }}

), statuses as (

    select * from current_batch

    {% if is_incremental() %}
    union all

    -- Codes the API no longer returns: kept as stored, re-harmonised below.
    select
        stored.empresa,
        stored.codigo_situacao,
        stored.descricao_situacao,
        stored.cor_linha,
        stored.cor_fonte,
        stored.situacao_ativa,
        stored.data_referencia
    from {{ this }} as stored
    -- An anti-join, not NOT EXISTS: BigQuery rejects correlated subqueries
    -- over other tables once the source is a union of companies.
    left join (select distinct empresa, codigo_situacao from current_batch) as current_codes
        on current_codes.empresa = stored.empresa
       and current_codes.codigo_situacao = stored.codigo_situacao
    where current_codes.codigo_situacao is null
    {% endif %}

), harmonised as (

    select
        *,
        cast({{ situacao_base('descricao_situacao') }} as {{ sql_type('text') }}) as situacao_base,
        {{ situacao_origem_migrada('descricao_situacao') }} as origem_migrada
    from statuses

), grupos as (

    select situacao_base, grupo, na_carteira
    from {{ ref('situacao_grupos') }}

)

select
    s.empresa,
    s.codigo_situacao,
    s.descricao_situacao,

    -- Null when the base is not in the seed, which fails the not_null test on
    -- grupo: an unknown status is never silently counted as 'outros'.
    s.situacao_base,
    cast(g.grupo as {{ sql_type('text') }}) as grupo,
    -- Business rule (defined 2026-11-30): in company, every status carrying a
    -- ' - (migrado...)' suffix is left out of the closings, whatever its base.
    -- Guardian's migrated statuses keep the seed's value.
    cast(
        case
            when s.empresa = 'company' and s.origem_migrada then false
            else g.na_carteira
        end as {{ sql_type('boolean') }}
    ) as na_carteira,
    cast(s.origem_migrada as {{ sql_type('boolean') }}) as origem_migrada,

    s.cor_linha,
    s.cor_fonte,
    s.situacao_ativa,

    {{ dbt.current_timestamp() }} as criado_em,
    s.data_referencia

from harmonised s
left join grupos g
    on g.situacao_base = s.situacao_base
