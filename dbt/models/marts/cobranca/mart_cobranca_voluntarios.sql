-- Every volunteer's name, for controladoria-hub's hub.voluntario (the
-- spreadsheets' "Voluntário" column). No contact data. BigQuery only.
{{ config(materialized = 'table', enabled = target.type == 'bigquery') }}

select
    empresa,
    codigo_voluntario,
    -- Staging lowercases every string; the spreadsheets print the name as the
    -- SGA does, in capitals (2026-12-01: 563 of 578 names matched once upper-cased).
    upper(nome) as nome,
    upper(situacao) as situacao,
    {{ dbt.current_timestamp() }} as criado_em
from {{ ref('dim_volunteers') }}
