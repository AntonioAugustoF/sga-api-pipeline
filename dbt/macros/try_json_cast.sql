{% macro try_json_cast(key, type, source_column='payload') %}
    {#-
      Mirrors pandas' to_numeric(errors="coerce"): an unparseable value becomes
      null instead of aborting the model. The per-warehouse cast lives in
      try_cast_text (macros/cross_db.sql).
    -#}
    {{ try_cast_text(json_text(key, source_column), type) }}
{% endmacro %}
