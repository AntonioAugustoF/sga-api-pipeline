-- Materialized as a table, overriding the project default of view: dimensions
-- are consumed by Power BI, and a view would re-run the whole staging chain on
-- every visual refresh.
-- Incremental for the reason spelled out in dim_regionals: the legacy path
-- accumulates and never deletes, so rebuilding from current state would drop
-- whatever the API stops returning.
{{
    config(
        materialized = 'incremental',
        unique_key = ['empresa', 'codigo_cooperativa'],
        incremental_strategy = 'merge',
        merge_exclude_columns = ['criado_em'],
        on_schema_change = 'fail',
        pre_hook = ["{{ assert_empresa_populated() }}"],
    )
}}

with from_source as (

    select
        empresa, codigo_cooperativa, nome, valor_pagamento, logradouro, numero,
        complemento, bairro, cidade, estado, cep, email, cpf, contato,
        telefone, valor_pagamento_residual, telefone_comercial,
        formato_pagamento_residual, formato_pagamento, situacao,
        situacao_origem, _extracted_at
    from {{ ref('stg_sga__cooperatives') }}

), inferred_cooperatives as (

    select * from {{ ref('int_cooperatives_inferred') }}

), latest_batch_by_empresa as (

    select empresa, max(_extracted_at) as _extracted_at
    from from_source
    group by empresa

), inferred as (

    select
        i.empresa, i.codigo_cooperativa, i.nome,
        {{ typed_null('double precision') }} as valor_pagamento,
        {{ typed_null('text') }} as logradouro, {{ typed_null('text') }} as numero, {{ typed_null('text') }} as complemento,
        {{ typed_null('text') }} as bairro, {{ typed_null('text') }} as cidade, {{ typed_null('text') }} as estado,
        {{ typed_null('text') }} as cep, {{ typed_null('text') }} as email, {{ typed_null('text') }} as cpf,
        {{ typed_null('text') }} as contato, {{ typed_null('text') }} as telefone,
        {{ typed_null('double precision') }} as valor_pagamento_residual,
        {{ typed_null('text') }} as telefone_comercial,
        {{ typed_null('text') }} as formato_pagamento_residual, {{ typed_null('text') }} as formato_pagamento,
        i.situacao, i.situacao_origem,
        -- The company's own latest cooperative batch.
        b._extracted_at
    from inferred_cooperatives i
    left join latest_batch_by_empresa b
        on b.empresa = i.empresa

), combined as (
    select * from from_source
    union all
    select * from inferred

)

select
    empresa,
    codigo_cooperativa,
    nome,
    valor_pagamento,
    logradouro,
    numero,
    complemento,
    bairro,
    cidade,
    estado,
    cep,
    email,
    cpf,
    contato,
    telefone,
    valor_pagamento_residual,
    telefone_comercial,
    formato_pagamento_residual,
    formato_pagamento,
    situacao,
    situacao_origem,

    -- Every final table carries audit columns. Only criado_em is
    -- emitted here: the table is fully rebuilt on every run, so there is no
    -- created-versus-updated distinction to record. That distinction becomes
    -- real in phase 3, where snapshots track it per version.
    {{  dbt.current_timestamp() }} as criado_em,

    -- Derived from the data rather than from the run date, which is  the debt
    -- the legacy data_referencia carries. The zone is explicit because
    -- _extracted_at is stored in UTC and a bare ::date would resolve against
    -- the session TimeZone, so the same batch could land on two different
    -- dates depending on who queries it.
    {{ local_date('_extracted_at') }} as data_referencia

from combined