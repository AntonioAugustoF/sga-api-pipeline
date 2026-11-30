{#-
  The base of a status description, the key of seeds/situacao_grupos.csv.

  Each SGA spells variants of one status: guardian appends ' - COMPANY' to the
  statuses of vehicles run for the company operation, and both append
  ' - (MIGRADO)' or ' - (MIGRADO GUARDIAN CAR)' to records that came from a
  migration. They are the same status for grouping, so the suffixes go:
  lowercase, trim, collapse whitespace, normalise the spacing around separator
  hyphens, then strip the suffixes (in either order, hence the repetition).
  'migração - guardian' is a base of its own and is left alone: only
  ' - company' and ' - (migrado...)' at the end are suffixes.
-#}
{% macro situacao_base(expression) %}
    {#- A namespace, because a plain set inside a for loop does not outlive it. -#}
    {%- set ns = namespace(s="lower(" ~ trim_whitespace(expression) ~ ")") -%}
    {%- set ns.s = regexp_replace_all(ns.s, '\s+', ' ') -%}
    {#- A hyphen with a space on either side is a separator; one inside a
        word is not and is left alone. -#}
    {%- set ns.s = regexp_replace_all(ns.s, '( - | -|- )', ' - ') -%}
    {%- for _ in range(2) -%}
        {%- set ns.s = regexp_replace_all(ns.s, ' - \(migrado[^)]*\)$', '') -%}
        {%- set ns.s = regexp_replace_all(ns.s, ' - company$', '') -%}
    {%- endfor -%}
    {{ ns.s }}
{% endmacro %}


{#- Whether the description carries a migration suffix. -#}
{% macro situacao_origem_migrada(expression) %}
    ({{ dbt.position("'(migrado'", "lower(" ~ expression ~ ")") }} > 0)
{% endmacro %}


{% macro regexp_replace_all(expression, pattern, replacement) %}
    {{ return(adapter.dispatch('regexp_replace_all')(expression, pattern, replacement)) }}
{% endmacro %}

{#- Patterns are written in the subset PostgreSQL's ARE and BigQuery's RE2
    share. -#}
{% macro default__regexp_replace_all(expression, pattern, replacement) -%}
    regexp_replace({{ expression }}, '{{ pattern }}', '{{ replacement }}', 'g')
{%- endmacro %}

{% macro bigquery__regexp_replace_all(expression, pattern, replacement) -%}
    regexp_replace({{ expression }}, r'{{ pattern }}', '{{ replacement }}')
{%- endmacro %}
