{#-
  The SQL that differs between PostgreSQL and BigQuery, in one place.

  Every model reads raw payloads and converts types through these macros, so
  the same project builds on both warehouses while they run in parallel. The
  default__ implementation is PostgreSQL and reproduces exactly what the models
  wrote inline before the migration; bigquery__ is its equivalent.

  Two differences matter for reconciliation and are handled here rather than
  in the models:
    * raw layout. PostgreSQL keeps one table per entity with a jsonb payload
      per row. BigQuery stores each distinct payload once (raw.payloads) plus a
      manifest of the rows of each batch (raw.batches); see
      sql/ddl/bigquery/010_raw_schema.sql. The macros below rebuild the same
      (payload, _extracted_at, empresa) rows from either.
    * the local day. PostgreSQL's session runs in America/Sao_Paulo, so
      current_date is local; BigQuery's is UTC, so it is pinned explicitly.
-#}


{# ---------------------------------------------------------------- raw ---- #}

{#-
  Every raw macro returns (payload, _extracted_at, empresa): the rows of each
  enabled company (sga_empresas, macros/empresas.sql), unioned, with empresa
  as a literal. A company's rows only ever come from its own raw dataset, and
  "latest batch" is the latest batch OF THAT COMPANY: the two extractions run
  at different times, so a max(_extracted_at) taken across companies would
  silently drop whichever company landed first.

  PostgreSQL is the legacy, single-company warehouse: its rows are company's,
  and asking it for any other company is a compiler error rather than an
  empty union.
-#}

{% macro sga_raw_rows(entity) %}
    {{ return(adapter.dispatch('sga_raw_rows')(entity)) }}
{% endmacro %}

{#- Every row ever landed for the entity. Rendered as a parenthesised subquery
    with its own subqueries, never as `source alias`: under dbt build --empty a
    source renders as an already-aliased subquery. -#}
{% macro default__sga_raw_rows(entity) %}
    {%- do sga_assert_postgres_empresas() -%}
    (select payload, _extracted_at, 'company' as empresa from {{ source('sga', entity) }})
{% endmacro %}

{% macro bigquery__sga_raw_rows(entity) %}
    (
    {%- for empresa in sga_empresas() %}
        select p.payload, m._extracted_at, '{{ empresa }}' as empresa
        from (
            select payload_hash, _extracted_at
            from {{ sga_raw_source(empresa, 'batches') }}
            where entity = '{{ entity }}'
        ) m
        join (
            select payload_hash, payload
            from {{ sga_raw_source(empresa, 'payloads') }}
            where entity = '{{ entity }}'
        ) p on p.payload_hash = m.payload_hash
        {% if not loop.last %}union all{% endif %}
    {%- endfor %}
    )
{% endmacro %}


{% macro sga_raw_latest_batch(entity) %}
    {{ return(adapter.dispatch('sga_raw_latest_batch')(entity)) }}
{% endmacro %}

{#- The rows of each company's most recent batch only. -#}
{% macro default__sga_raw_latest_batch(entity) %}
    {%- do sga_assert_postgres_empresas() -%}
    (
        select payload, _extracted_at, 'company' as empresa
        from {{ source('sga', entity) }}
        where _extracted_at = (select max(_extracted_at) from {{ source('sga', entity) }})
    )
{% endmacro %}

{#- The window max runs inside each company's own arm of the union, over that
    company's dataset only: it is that company's latest batch, never the
    latest across companies. -#}
{% macro bigquery__sga_raw_latest_batch(entity) %}
    (
    {%- for empresa in sga_empresas() %}
        select p.payload, m._extracted_at, '{{ empresa }}' as empresa
        from (
            select payload_hash, _extracted_at
            from {{ sga_raw_source(empresa, 'batches') }}
            where entity = '{{ entity }}'
            qualify _extracted_at = max(_extracted_at) over ()
        ) m
        join (
            select payload_hash, payload
            from {{ sga_raw_source(empresa, 'payloads') }}
            where entity = '{{ entity }}'
        ) p on p.payload_hash = m.payload_hash
        {% if not loop.last %}union all{% endif %}
    {%- endfor %}
    )
{% endmacro %}


{% macro sga_raw_max_extracted_at(entity) %}
    {{ return(adapter.dispatch('sga_raw_max_extracted_at')(entity)) }}
{% endmacro %}

{#- One row per enabled company: (empresa, max_extracted_at) of the entity. A
    relation rather than a scalar, so each row is compared against its own
    company's latest batch. A company that never landed the entity has a null
    max_extracted_at, which compares as unknown, i.e. never later. -#}
{% macro default__sga_raw_max_extracted_at(entity) %}
    {%- do sga_assert_postgres_empresas() -%}
    (select 'company' as empresa, max(_extracted_at) as max_extracted_at from {{ source('sga', entity) }})
{% endmacro %}

{% macro bigquery__sga_raw_max_extracted_at(entity) %}
    (
    {%- for empresa in sga_empresas() %}
        select '{{ empresa }}' as empresa, max(_extracted_at) as max_extracted_at
        from {{ sga_raw_source(empresa, 'batches') }}
        where entity = '{{ entity }}'
        {% if not loop.last %}union all{% endif %}
    {%- endfor %}
    )
{% endmacro %}


{# --------------------------------------------------------------- json ---- #}

{% macro json_text(key, column='payload') %}
    {{ return(adapter.dispatch('json_text')(key, column)) }}
{% endmacro %}

{#- The value at `key` as text, like PostgreSQL's ->>: a scalar comes back
    unquoted, an array or object as its JSON text, a JSON null as SQL null. -#}
{% macro default__json_text(key, column) %}
    ({{ column }} ->> '{{ key }}')
{% endmacro %}

{% macro bigquery__json_text(key, column) %}
    (case
        when json_query({{ column }}, '$."{{ key }}"') = 'null' then null
        else coalesce(json_value({{ column }}, '$."{{ key }}"'), json_query({{ column }}, '$."{{ key }}"'))
    end)
{% endmacro %}


{% macro json_array_element(key, index, column='payload') %}
    {{ return(adapter.dispatch('json_array_element')(key, index, column)) }}
{% endmacro %}

{% macro default__json_array_element(key, index, column) %}
    ({{ column }} -> '{{ key }}' ->> {{ index }})
{% endmacro %}

{% macro bigquery__json_array_element(key, index, column) %}
    json_value({{ column }}, '$."{{ key }}"[{{ index }}]')
{% endmacro %}


{% macro json_array_join(key, separator=',', column='payload') %}
    {{ return(adapter.dispatch('json_array_join')(key, separator, column)) }}
{% endmacro %}

{#- A list of scalars joined into one string, in source order. Null when the
    key is absent or not an array. -#}
{% macro default__json_array_join(key, separator, column) %}
    (
        select string_agg(e.value, '{{ separator }}' order by e.ord)
        from jsonb_array_elements_text(
            case when jsonb_typeof({{ column }} -> '{{ key }}') = 'array' then {{ column }} -> '{{ key }}' end
        ) with ordinality as e(value, ord)
    )
{% endmacro %}

{% macro bigquery__json_array_join(key, separator, column) %}
    (
        select string_agg(e, '{{ separator }}' order by o)
        from unnest(json_value_array({{ column }}, '$."{{ key }}"')) as e with offset as o
    )
{% endmacro %}


{% macro json_array_join_field(key, field, separator=',', column='payload') %}
    {{ return(adapter.dispatch('json_array_join_field')(key, field, separator, column)) }}
{% endmacro %}

{#- A list of objects reduced to one field of each, joined, in source order. -#}
{% macro default__json_array_join_field(key, field, separator, column) %}
    (
        select string_agg(c.value ->> '{{ field }}', '{{ separator }}' order by c.ord)
        from jsonb_array_elements(
            case when jsonb_typeof({{ column }} -> '{{ key }}') = 'array' then {{ column }} -> '{{ key }}' end
        ) with ordinality as c(value, ord)
    )
{% endmacro %}

{% macro bigquery__json_array_join_field(key, field, separator, column) %}
    (
        select string_agg(json_value(c, '$."{{ field }}"'), '{{ separator }}' order by o)
        from unnest(json_query_array({{ column }}, '$."{{ key }}"')) as c with offset as o
    )
{% endmacro %}


{% macro json_is_array(key, column='payload') %}
    {{ return(adapter.dispatch('json_is_array')(key, column)) }}
{% endmacro %}

{% macro default__json_is_array(key, column) %}
    (jsonb_typeof({{ column }} -> '{{ key }}') = 'array')
{% endmacro %}

{% macro bigquery__json_is_array(key, column) %}
    (starts_with(ltrim(json_query({{ column }}, '$."{{ key }}"')), '['))
{% endmacro %}


{# -------------------------------------------------------------- types ---- #}

{% macro sql_type(name) %}
    {{ return(adapter.dispatch('sql_type')(name)) }}
{% endmacro %}

{#- Type names as the models spell them (PostgreSQL), translated per adapter. -#}
{% macro default__sql_type(name) %}{{ name }}{% endmacro %}

{% macro bigquery__sql_type(name) %}
    {%- set mapping = {
        'text': 'string',
        'double precision': 'float64',
        'numeric': 'numeric',
        'bigint': 'int64',
        'integer': 'int64',
        'date': 'date',
        'timestamptz': 'timestamp',
        'boolean': 'bool',
    } -%}
    {%- if name not in mapping -%}
        {{ exceptions.raise_compiler_error("sql_type: no BigQuery mapping for '" ~ name ~ "'") }}
    {%- endif -%}
    {{ mapping[name] }}
{%- endmacro %}


{% macro try_cast_text(expression, type) %}
    {{ return(adapter.dispatch('try_cast_text')(expression, type)) }}
{% endmacro %}

{#- Casts text to `type`, or null when it does not parse — pandas'
    to_numeric(errors="coerce"). -#}
{% macro default__try_cast_text(expression, type) %}
    case
        when pg_input_is_valid({{ expression }}, '{{ type }}')
        then ({{ expression }})::{{ type }}
    end
{% endmacro %}

{#- PostgreSQL's date input takes the calendar date of an ISO timestamp and
    ignores its time and offset: '2024-03-01T00:00:00-0300'::date is
    2024-03-01. BigQuery's SAFE_CAST to DATE rejects anything but YYYY-MM-DD,
    and the API sends most vehicle, customer and volunteer dates with a time,
    so a plain cast turned all of them into null. The leading date is taken
    when what follows it is a time, as PostgreSQL does. -#}
{% macro bigquery__try_cast_text(expression, type) %}
    {%- if type == 'date' -%}
    safe_cast(regexp_extract({{ expression }}, r'^(\d{4}-\d{2}-\d{2})(?:[T ].*)?$') as date)
    {%- else -%}
    safe_cast({{ expression }} as {{ sql_type(type) }})
    {%- endif -%}
{% endmacro %}


{% macro typed_null(type) %}
    cast(null as {{ sql_type(type) }})
{% endmacro %}


{% macro trim_whitespace(expression, include_nbsp=true) %}
    {{ return(adapter.dispatch('trim_whitespace')(expression, include_nbsp)) }}
{% endmacro %}

{#- Python's str.strip() set, explicitly, plus U+00A0 when asked: btrim and
    TRIM only remove what they are given. -#}
{% macro default__trim_whitespace(expression, include_nbsp) %}
    btrim({{ expression }}, E' \t\n\r\f\v'{% if include_nbsp %} || U&'\00A0'{% endif %})
{% endmacro %}

{% macro bigquery__trim_whitespace(expression, include_nbsp) %}
    trim({{ expression }}, ' \t\n\r\f\v{% if include_nbsp %} {% endif %}')
{% endmacro %}


{# --------------------------------------------------------------- dates ---- #}

{% macro local_date(timestamp_expression) %}
    {{ return(adapter.dispatch('local_date')(timestamp_expression)) }}
{% endmacro %}

{#- The calendar day in São Paulo of a UTC timestamp. -#}
{% macro default__local_date(timestamp_expression) %}
    (({{ timestamp_expression }}) at time zone 'America/Sao_Paulo')::date
{% endmacro %}

{% macro bigquery__local_date(timestamp_expression) %}
    date({{ timestamp_expression }}, 'America/Sao_Paulo')
{% endmacro %}


{% macro to_date(timestamp_expression) %}
    {{ return(adapter.dispatch('to_date')(timestamp_expression)) }}
{% endmacro %}

{#- The local calendar date of a dbt snapshot validity column.

    On PostgreSQL dbt stamps those columns as timestamp without time zone in
    the session's zone (America/Sao_Paulo), so truncating is already the local
    date. On BigQuery they are TIMESTAMP, an instant in UTC, and a plain date()
    would move every version opened between 21:00 and midnight to the next
    day; the zone has to be named. -#}
{% macro default__to_date(timestamp_expression) %}
    ({{ timestamp_expression }})::date
{% endmacro %}

{% macro bigquery__to_date(timestamp_expression) %}
    date({{ timestamp_expression }}, 'America/Sao_Paulo')
{% endmacro %}


{% macro local_today() %}
    {{ return(adapter.dispatch('local_today')()) }}
{% endmacro %}

{% macro default__local_today() %}current_date{% endmacro %}

{% macro bigquery__local_today() %}current_date('America/Sao_Paulo'){% endmacro %}


{% macro days_between(later, earlier) %}
    {{ return(adapter.dispatch('days_between')(later, earlier)) }}
{% endmacro %}

{#- Whole days from `earlier` to `later`, both dates. -#}
{% macro default__days_between(later, earlier) %}
    ({{ later }} - {{ earlier }})
{% endmacro %}

{% macro bigquery__days_between(later, earlier) %}
    date_diff({{ later }}, {{ earlier }}, day)
{% endmacro %}


{% macro add_years(date_expression, years) %}
    {{ return(adapter.dispatch('add_years')(date_expression, years)) }}
{% endmacro %}

{% macro default__add_years(date_expression, years) %}
    ({{ date_expression }} + interval '{{ years }} years')
{% endmacro %}

{% macro bigquery__add_years(date_expression, years) %}
    date_add({{ date_expression }}, interval {{ years }} year)
{% endmacro %}


{% macro age_in_years(birth_date, as_of) %}
    {{ return(adapter.dispatch('age_in_years')(birth_date, as_of)) }}
{% endmacro %}

{#- Completed years, like PostgreSQL's extract(year from age(...)): a birthday
    later in the year has not happened yet. -#}
{% macro default__age_in_years(birth_date, as_of) %}
    extract(year from age({{ as_of }}, {{ birth_date }}))
{% endmacro %}

{#- A birth date after as_of (a typing error at the source) gives a negative
    age. PostgreSQL's age() truncates it toward zero, so it is computed here as
    the negated age the other way round rather than floored. -#}
{% macro bigquery__age_in_years(birth_date, as_of) %}
    if(
        {{ as_of }} >= {{ birth_date }},
        {{ _bigquery_completed_years(birth_date, as_of) }},
        -{{ _bigquery_completed_years(as_of, birth_date) }}
    )
{% endmacro %}

{% macro _bigquery_completed_years(earlier, later) %}
    (
        extract(year from {{ later }}) - extract(year from {{ earlier }})
        - if(format_date('%m%d', {{ later }}) < format_date('%m%d', {{ earlier }}), 1, 0)
    )
{% endmacro %}
