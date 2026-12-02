{#- A number the SGA sends as text, in either convention: '1009.60' or
    '1.009,60'. A comma means Brazilian notation, so dots are thousands
    separators; without one, the text is already a plain decimal. Unparseable
    text becomes null rather than failing the batch. BigQuery only. -#}
{% macro br_number(text_expression) %}
    safe_cast(
        case
            when strpos({{ text_expression }}, ',') > 0
                then replace(replace({{ text_expression }}, '.', ''), ',', '.')
            else {{ text_expression }}
        end as numeric
    )
{% endmacro %}
