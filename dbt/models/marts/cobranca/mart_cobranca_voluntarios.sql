-- Every volunteer's name, for controladoria-hub's hub.voluntario (the
-- spreadsheets' "Voluntário" column). No contact data. BigQuery only.
{{ config(materialized = 'table', enabled = target.type == 'bigquery') }}

select
    empresa,
    codigo_voluntario,
    nome,
    situacao,
    {{ dbt.current_timestamp() }} as criado_em
from {{ ref('dim_volunteers') }}
