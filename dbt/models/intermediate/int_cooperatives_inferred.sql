-- Cooperatives referenced by a customer or a vehicle but the absent from the API
-- response. The pandas path has no rule for this: the two rows currently in
-- public.dim_cooperatives were inserted by hand to unblock a foreign key, carry
-- null audit columns and an unnormalised name, and no code reproduces them.
-- Rebuilding the warehouse from the baseline would break the constraint.
--
-- This model turns that manual patch into a derived rule. It reads the raw
-- sources directly beacuse costumers and vehicles only reach staging in phase
-- 3; repoint  these to ref() then.

with from_api as (

    select empresa, {{ json_text('codigo_cooperativa') }} as codigo_cooperativa
    from {{ sga_raw_latest_batch('cooperatives') }} as raw_rows

), referenced as (

    -- Per company: a cooperative referenced in one company is not covered by
    -- a cooperative with the same code in the other.
    select distinct empresa, {{ json_text('codigo_cooperativa') }} as codigo_cooperativa
    from {{ sga_raw_latest_batch('customers') }} as raw_rows

    union distinct

    select distinct empresa, {{ json_text('codigo_cooperativa') }}
    from {{ sga_raw_latest_batch('vehicles') }} as raw_rows

)

select
    referenced.empresa,
    referenced.codigo_cooperativa,

    -- Reproduced verbatim, capital letter included, because the legacy rows were
    -- written outside cast_string_columns and reconciliation compares exact
    -- strings. Normalise this at cutover, not before.
    'Cooperativa excluida da base' as nome,
    'excluido'                     as situacao,
    'inferido'                     as situacao_origem

    from referenced
    left join from_api
        on from_api.empresa = referenced.empresa
       and from_api.codigo_cooperativa = referenced.codigo_cooperativa
    where from_api.codigo_cooperativa is null
      and referenced.codigo_cooperativa is not null