-- dim_customers as a Type 2 dimension over the snapshot, replacing the table
-- load/scd2.py maintains in public.
--
-- A mixed dimension on purpose. The 5 monitored columns come from the snapshot
-- and are versioned: a change opens a new row and past facts keep resolving to
-- the responsible party of the time. Every descriptive attribute is joined from
-- current state instead, which makes it Type 1 — the same value on every version
-- of a key. Versioning an address was never the intent, and doing so would
-- multiply the dimension for changes nobody attributes revenue by.
--
-- A consequence worth stating: on a closed version the descriptive columns show
-- today's values, not the values as of the day it closed. public.dim_customers
-- froze them instead. Reconciliation therefore compares descriptive columns on
-- current versions only; the timeline and the monitored columns are compared in
-- full by the snapshot tests.
{#-
  Rebuilt in full every run, so its indexes are recreated with it. Every
  point-in-time join probes (empresa, codigo_associado, valido_de); with no index at all the
  facts and marts sequentially scanned this table on every lookup.

  Unnamed on purpose: while the post-hook runs, the previous build still
  exists as the __dbt_backup relation and holds any fixed index name, so a
  named `if not exists` would silently skip the new table.
-#}
{{
    config(
        materialized = 'table',
        post_hook = ([
            "create unique index on {{ this }} (sk_customer)",
            "create index on {{ this }} (empresa, codigo_associado, valido_de)",
        ] if target.type == 'postgres' else []),
        cluster_by = (['empresa', 'codigo_associado', 'valido_de'] if target.type == 'bigquery' else none),
    )
}}

with snapshot_versions as (

    select
        *,
        row_number() over (partition by empresa, codigo_associado order by dbt_valid_from) as numero_versao
    from {{ ref('snap_customers') }}

), reappearances as (

    select * from {{ ref('int_customer_reappearances') }}

), dated as (

    -- The first version of a key reaches back to the epoch so that facts
    -- predating its discovery still resolve to it. dbt stamps dbt_valid_from at
    -- the moment it first saw the key, so without this a key first seen today
    -- would cover no invoice issued before today, and the revenue would vanish
    -- from point-in-time attribution.
    --
    -- inicio_ausencia is set on a version opened by the key's return to the
    -- listing after an absence (macros/reappearances.sql): the change it
    -- records happened while the key was invisible, not on the day it came
    -- back. The window match keeps a change made after the return out.
    select
        v.*,
        case
            when v.numero_versao = 1 then date '1900-01-01'
            else {{ to_date('v.dbt_valid_from') }}
        end as valido_de_registrado,
        {{ local_date('r.primeira_ausencia_em') }} as inicio_ausencia
    from snapshot_versions v
    left join reappearances r
        on r.empresa = v.empresa
       and r.codigo_associado = v.codigo_associado
       and v.numero_versao > 1
       and v.dbt_valid_from >= r.reaparecido_em
       and (r.proximo_lote_em is null or v.dbt_valid_from < r.proximo_lote_em)

), backdated as (

    -- Only moved back while it stays after the previous version's start, so
    -- the timeline can never fold over itself.
    select
        *,
        coalesce(
            inicio_ausencia > lag(valido_de_registrado) over (
                partition by empresa, codigo_associado order by dbt_valid_from
            )
            and inicio_ausencia < valido_de_registrado,
            false
        ) as valido_de_estimado
    from dated

), versions as (

    select
        *,
        case when valido_de_estimado then inicio_ausencia else valido_de_registrado end as valido_de
    from backdated

), current_attributes as (

    -- A key present in the snapshot but absent from the latest extraction gets
    -- null descriptive attributes. There are none today, and the snapshot is
    -- configured with hard_deletes = 'ignore', so such a key would be one the
    -- source stopped returning entirely.
    select * from {{ ref('stg_sga__customers') }}

)

select
    v.empresa,
    v.codigo_associado,
    v.codigo_situacao,
    a.nome,
    a.sexo,
    a.tipo_pessoa,
    a.data_nascimento,
    a.rg_associado,
    a.cnh,
    a.categoria_cnh,
    a.data_vencimento_habilitacao,
    a.dia_vencimento,
    a.cpf,
    a.ddd,
    a.telefone,
    a.filhos,
    a.codigo_profissao,
    v.codigo_classificacao,
    a.ddd_celular,
    a.telefone_celular,
    a.email,
    a.cep,
    a.logradouro,
    a.numero,
    a.complemento,
    a.bairro,
    a.cidade,
    a.estado,
    a.data_cadastro_associado,
    a.data_contrato_associado,
    v.codigo_regional,
    v.codigo_cooperativa,
    v.codigo_voluntario,
    a.descricao_situacao,
    a.idade,

    -- The snapshot's own id is the surrogate key: a deterministic hash of the
    -- natural key and the version's start, already unique and already the
    -- primary key of the snapshot table. This replaces the SERIAL sk_customer,
    -- which could not survive a rebuild — and it is the one change in this
    -- migration visible outside the repository, since Power BI has to rebuild
    -- the relationship once.
    v.dbt_scd_id as sk_customer,

    v.valido_de,

    -- The next version's start rather than dbt_valid_to, so a backdated start
    -- closes the version before it on the same day. The snapshot is contiguous
    -- (each dbt_valid_to equals the next dbt_valid_from), so for every other
    -- version the two are the same date.
    lead(v.valido_de) over (partition by v.empresa, v.codigo_associado order by v.dbt_valid_from) as valido_ate,
    v.dbt_valid_to is null     as vigente,

    -- True when valido_de is the start of the absence that hid this change
    -- from the extraction, not the day the snapshot saw it: an estimate, exact
    -- to the batch, of when the change happened.
    v.valido_de_estimado,

    {{ dbt.current_timestamp() }} as criado_em

from versions v
left join current_attributes a
    on a.empresa = v.empresa
   and a.codigo_associado = v.codigo_associado
