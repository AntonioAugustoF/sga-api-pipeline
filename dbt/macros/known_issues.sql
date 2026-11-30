{#-
  Error thresholds for the singular tests that tolerate known source defects.

  Each threshold was calibrated on one company's data: it says how many known
  cases that company has today, so one more fails the build. With several
  companies the test returns rows for all of them, so the limit is the sum of
  the enabled companies' baselines.

  PROVISIONAL: guardian's baselines copy company's until its first real
  extraction; recalibrate them from that run (the test output lists the rows
  per empresa).
-#}
{% macro known_issue_limit(name) %}
    {%- set baselines = {
        'customer_dates':        {'company': 30,   'guardian': 30},
        'inferred_cooperatives': {'company': 2,    'guardian': 2},
        'orphan_vehicles':       {'company': 1,    'guardian': 1},
        'open_invoices':         {'company': 1500, 'guardian': 1500},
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
