{% snapshot snap_customers %}

{#-
  hard_deletes is declared rather than inherited. 'ignore' leaves a natural key
  absent from the source open, which matches load/scd2.py: extraction can be
  partial, so absence is never a business change.

  It is also what makes `dbt build --empty` safe to run against the production
  warehouse, since --empty feeds the snapshot an empty source. Setting this to
  'invalidate' would close every open version on the next such run.
-#}

{#-
  unique_key is (empresa, codigo): the two companies' codes collide. dbt_scd_id
  hashes the whole key, so a version opened from now on is
  md5(empresa|codigo|valid_from), while versions opened before keep the
  md5(codigo|valid_from) they were stored with. dbt never recomputes a stored
  id: it finds the open version by key and closes it by its stored dbt_scd_id,
  so sk_customer / sk_vehicle stay valid once the migration has set
  empresa = 'company' on the existing rows.

  The pre-hook refuses to run against a table whose rows predate empresa (see
  macros/empresas.sql): dbt would add the column as null, match no existing
  version, and open a duplicate for every key.
-#}

{{
    config(
        target_schema = target.schema,
        pre_hook = ["{{ assert_empresa_populated() }}"],
        unique_key = ['empresa', 'codigo_associado'],
        hard_deletes = 'ignore',
        strategy = 'check',
        check_cols = [
            'codigo_situacao',
            'codigo_voluntario',
            'codigo_classificacao',
            'codigo_regional',
            'codigo_cooperativa',
        ],
    )
}}

select
    empresa,
    codigo_associado,
    codigo_situacao,
    codigo_voluntario,
    codigo_classificacao,
    codigo_regional,
    codigo_cooperativa
from {{ ref('stg_sga__customers') }}

{% endsnapshot %}
