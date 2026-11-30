-- Every version of a Type 2 dimension ends where the next begins and never
-- before it starts. Guards the backdating of versions opened by a key's return
-- to the listing (macros/reappearances.sql): a start moved back past the
-- previous version's would make one invoice resolve to two versions.
{% for dim, key in [('dim_vehicles', 'codigo_veiculo'), ('dim_customers', 'codigo_associado')] %}
select '{{ dim }}' as dimensao, empresa, {{ key }} as chave, valido_de, valido_ate
from {{ ref(dim) }}
where valido_ate < valido_de
   or (vigente and valido_ate is not null)
   or (not vigente and valido_ate is null)
{% if not loop.last %}union all{% endif %}
{% endfor %}
