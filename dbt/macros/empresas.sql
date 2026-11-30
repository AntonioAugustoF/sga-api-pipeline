{#-
  The companies this build covers. One warehouse holds every company, with an
  `empresa` column on every model: the SGA systems of company and guardian
  have the same API shape but their own codes, so a codigo_veiculo,
  codigo_boleto or codigo_situacao means different things in each and only
  (empresa, codigo) identifies a record.

  Enabled companies come from the EMPRESAS environment variable (comma
  separated, default 'company'), read here and in the guardian source's
  `enabled` (models/staging/_sga__sources.yml) and nowhere else. It is not a
  dbt var on purpose: a source's enabled flag does not see project vars, and
  two settings that could disagree would let a model reference a disabled
  source. A company that is not enabled is never referenced: guardian's raw
  dataset may not exist at all on a deployment that only runs company.
-#}

{% macro sga_known_empresas() %}
    {{ return(['company', 'guardian']) }}
{% endmacro %}


{% macro sga_empresas() %}
    {%- set configured = env_var('EMPRESAS', 'company').split(',') -%}
    {%- set empresas = [] -%}
    {%- for item in configured -%}
        {%- set empresa = (item | string | trim | lower) -%}
        {%- if empresa and empresa not in empresas -%}
            {%- do empresas.append(empresa) -%}
        {%- endif -%}
    {%- endfor -%}
    {%- if not empresas -%}
        {{ exceptions.raise_compiler_error("EMPRESAS is empty: at least one company must be enabled.") }}
    {%- endif -%}
    {%- for empresa in empresas -%}
        {%- if empresa not in sga_known_empresas() -%}
            {{ exceptions.raise_compiler_error(
                "Unknown company '" ~ empresa ~ "' in EMPRESAS. Known: " ~ (sga_known_empresas() | join(', ')) ~ "."
            ) }}
        {%- endif -%}
    {%- endfor -%}
    {{ return(empresas) }}
{% endmacro %}


{#- The raw source of one company. Each company has its own dataset with the
    same layout (payloads, batches), declared as its own dbt source. -#}
{% macro sga_raw_source(empresa, table) %}
    {%- if empresa == 'company' -%}
        {{ return(source('sga', table)) }}
    {%- elif empresa == 'guardian' -%}
        {{ return(source('sga_guardian', table)) }}
    {%- else -%}
        {{ exceptions.raise_compiler_error("No raw source for company '" ~ empresa ~ "'.") }}
    {%- endif -%}
{% endmacro %}


{#- The PostgreSQL warehouse is the legacy one and only ever held company. -#}
{% macro sga_assert_postgres_empresas() %}
    {%- if sga_empresas() != ['company'] -%}
        {{ exceptions.raise_compiler_error(
            "The PostgreSQL target only holds company; EMPRESAS=" ~ (sga_empresas() | join(',')) ~ " is BigQuery-only."
        ) }}
    {%- endif -%}
{% endmacro %}


{#-
  Fails the node before it touches a relation built before `empresa` existed.

  Used as a pre-hook on every snapshot and incremental model. Without it a
  snapshot would add the column itself (dbt adds missing columns to a
  snapshot), leave it null on every existing version, match none of them
  under the (empresa, codigo) key, and open a second version for every key in
  the source: silently, with every test that does not count open versions
  still green. scripts/migrate_analytics_add_empresa.py fills the column; this
  refuses to run until it has. Renders no SQL, so the hook itself is a no-op.
-#}
{% macro assert_empresa_populated() %}
    {%- if execute -%}
        {%- set relation = adapter.get_relation(database=this.database, schema=this.schema, identifier=this.identifier) -%}
        {%- if relation is not none -%}
            {%- set columns = adapter.get_columns_in_relation(relation) | map(attribute='name') | map('lower') | list -%}
            {%- if 'empresa' not in columns -%}
                {{ exceptions.raise_compiler_error(
                    relation ~ " has no empresa column. Run scripts/migrate_analytics_add_empresa.py against this dataset first."
                ) }}
            {%- endif -%}
            {%- set nulls = run_query("select count(*) from " ~ relation ~ " where empresa is null").columns[0].values()[0] -%}
            {%- if nulls > 0 -%}
                {{ exceptions.raise_compiler_error(
                    relation ~ " has " ~ nulls ~ " rows with a null empresa. Run scripts/migrate_analytics_add_empresa.py first."
                ) }}
            {%- endif -%}
        {%- endif -%}
    {%- endif -%}
{% endmacro %}
