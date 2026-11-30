{#-
  Uniqueness of a combination of columns, e.g. (empresa, codigo_veiculo).

  Every natural key in this warehouse is per company: guardian and company
  reuse the same codes for different records, so `unique` on the code alone
  would fail as soon as both are loaded, and dropping it would stop guarding
  against a source that returns a record twice. Written here rather than taken
  from dbt_utils to keep the project free of packages.
-#}
{% test unique_combination(model, combination) %}

select
    {{ combination | join(', ') }},
    count(*) as n_rows
from {{ model }}
group by {{ combination | join(', ') }}
having count(*) > 1

{% endtest %}
