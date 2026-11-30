{#-
  The relationships test, matched within the same company.

  dbt's built-in relationships compares the code alone, so a guardian vehicle
  whose codigo_situacao exists only in company's status list would pass: the
  code is there, it just belongs to someone else. This one requires the parent
  row of the same empresa.

  The relations are imported as CTEs rather than aliased inline: under
  dbt build --empty a ref renders as a subquery that already carries an alias.
-#}
{% test relationships_within_empresa(model, column_name, to, field, empresa_column='empresa') %}

with child as (

    select {{ empresa_column }} as empresa, {{ column_name }} as codigo
    from {{ model }}
    where {{ column_name }} is not null

), parent as (

    select {{ empresa_column }} as empresa, {{ field }} as codigo
    from {{ to }}

)

select child.empresa, child.codigo
from child
-- An anti-join, not NOT EXISTS: BigQuery rejects correlated subqueries over
-- other tables once the source is a union of companies.
left join (select distinct empresa, codigo from parent) as matched
    on matched.empresa = child.empresa
   and matched.codigo = child.codigo
where matched.codigo is null

{% endtest %}
