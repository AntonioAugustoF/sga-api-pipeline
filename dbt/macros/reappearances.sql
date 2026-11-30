{#-
  One row per time a key came back to the listing after missing from at least
  one extraction batch of its company.

  Why it matters: the SGA listings only return records whose status the API
  user is allowed to see. A vehicle or customer moved into a status outside
  those permissions silently drops out of the extraction, and the snapshot,
  which ignores absent keys, keeps its last visible values. When the status
  becomes visible again (a permission fix, or a later move), the key comes back
  and the snapshot opens the new version on the day it reappeared: weeks or
  months after the real change. 2026-11-11: 2,187 Company vehicles whose move
  to 'inativo - (migrado)' happened between 2026-10-02 and 2026-11-10.

  A key absent from a batch of its company was not in any visible status at
  that moment, so whatever changed happened after the last batch that still
  returned it. The dimensions use primeira_ausencia_em, the first batch that
  missed it, as the estimated start of the version that opened on return: the
  first moment with evidence the old values no longer held.

  Days without any extraction are not absences: batches are counted, not days.

  Columns:
    empresa, <key>
    ultima_presenca_em    last batch that returned the key before the gap
    primeira_ausencia_em  first batch of the company that did not return it
    reaparecido_em        batch that returned it again
    proximo_lote_em       the company's batch after reaparecido_em (null if
                          none yet): a snapshot version opened in
                          [reaparecido_em, proximo_lote_em) was opened by the
                          return, not by a later change.
-#}
{% macro reappearances(entity, key) %}

with raw_rows as (

    select empresa, _extracted_at, {{ json_text(key) }} as chave
    from {{ sga_raw_rows(entity) }} as raw_rows

), batches as (

    select
        empresa,
        _extracted_at,
        row_number() over (partition by empresa order by _extracted_at) as lote,
        lead(_extracted_at) over (partition by empresa order by _extracted_at) as proximo_lote_em
    from (select distinct empresa, _extracted_at from raw_rows) as distinct_batches

), presences as (

    select distinct r.empresa, r.chave, b.lote, b._extracted_at, b.proximo_lote_em
    from raw_rows r
    join batches b
        on b.empresa = r.empresa
       and b._extracted_at = r._extracted_at
    where r.chave is not null

), with_previous as (

    select
        *,
        lag(lote) over (partition by empresa, chave order by lote) as lote_anterior,
        lag(_extracted_at) over (partition by empresa, chave order by lote) as presenca_anterior_em
    from presences

)

select
    p.empresa,
    p.chave as {{ key }},
    p.presenca_anterior_em as ultima_presenca_em,
    gap_start._extracted_at as primeira_ausencia_em,
    p._extracted_at as reaparecido_em,
    p.proximo_lote_em
from with_previous p
join batches gap_start
    on gap_start.empresa = p.empresa
   and gap_start.lote = p.lote_anterior + 1
where p.lote - p.lote_anterior > 1

{% endmacro %}
