-- Named after the production table rather than pluralised: at cutover this
-- becomes a schema swap, not a rename.
-- Incremental for the reason spelled out in dim_regionals: the legacy path
-- accumulates and never deletes, so rebuilding from current state would drop
-- whatever the API stops returning.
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

select
    empresa,
    codigo_situacao,
    descricao_situacao,
    cor_linha,
    cor_fonte,
    situacao_ativa,

    {{ dbt.current_timestamp() }} as criado_em,
    {{ local_date('_extracted_at') }} as data_referencia

from {{ ref('stg_sga__statuses') }}
