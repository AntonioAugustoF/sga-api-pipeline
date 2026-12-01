{#-
  Error thresholds for the singular tests that tolerate known source defects.

  Each threshold was calibrated on one company's data: it says how many known
  cases that company has today, so one more fails the build. With several
  companies the test returns rows for all of them, so the limit is the sum of
  the enabled companies' baselines.

  guardian's baselines come from its first scheduled run (2026-12-01): 7
  customers with impossible dates, no inferred cooperative, no orphan vehicle,
  no open invoice missing from the delinquency batch. open_invoices keeps a
  margin instead of 0: the count moves with invoices paid or cancelled between
  the two extractions, and the invoice lookups re-read at most 150 a night, so
  a ceiling below that is still caught up within a night or two.
-#}
{% macro known_issue_limit(name) %}
    {%- set baselines = {
        'customer_dates':        {'company': 30,   'guardian': 7},
        'inferred_cooperatives': {'company': 2,    'guardian': 0},
        'orphan_vehicles':       {'company': 1,    'guardian': 0},
        'open_invoices':         {'company': 1500, 'guardian': 100},
    } -%}
    {%- if name not in baselines -%}
        {{ exceptions.raise_compiler_error("known_issue_limit: unknown name '" ~ name ~ "'") }}
    {%- endif -%}
    {%- set ns = namespace(total=0) -%}
    {%- for empresa in sga_empresas() -%}
        {%- set ns.total = ns.total + baselines[name][empresa] -%}
    {%- endfor -%}
    {{- return(ns.total) -}}
{% endmacro %}
