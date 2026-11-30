-- Flattens the latest raw batch and applies the same normalisation the pandas
-- path applies in transform/transform_regionals.py: strip then lowercase,
-- preserving nulls as nulls and empty strings as empty strings.
--
-- website and situacao_origem are deliberately left untouched. They are absent
-- from STR_COLS in the pandas version, so normalising them here would silently
-- break reconciliation against public.dim_regionals.

with latest_batch as (

    select payload, _extracted_at, empresa
    from {{ sga_raw_latest_batch('regionals') }} as raw_rows

)

select
    empresa,
    -- btrim is given the explicit character set because Python's str.strip()
    -- removes every whitespace character, while btrim defaults to spaces only.
    lower({{ trim_whitespace(json_text('codigo_regional'), include_nbsp=false) }}) as codigo_regional,
    lower({{ trim_whitespace(json_text('nome'), include_nbsp=false) }}) as nome,
    lower({{ trim_whitespace(json_text('nome_fantasia'), include_nbsp=false) }}) as nome_fantasia,
    lower({{ trim_whitespace(json_text('cnpj'), include_nbsp=false) }}) as cnpj,
    lower({{ trim_whitespace(json_text('logradouro'), include_nbsp=false) }}) as logradouro,
    lower({{ trim_whitespace(json_text('numero'), include_nbsp=false) }}) as numero,
    lower({{ trim_whitespace(json_text('complemento'), include_nbsp=false) }}) as complemento,
    lower({{ trim_whitespace(json_text('bairro'), include_nbsp=false) }}) as bairro,
    lower({{ trim_whitespace(json_text('cidade'), include_nbsp=false) }}) as cidade,
    lower({{ trim_whitespace(json_text('estado'), include_nbsp=false) }}) as estado,
    lower({{ trim_whitespace(json_text('cep'), include_nbsp=false) }}) as cep,
    lower({{ trim_whitespace(json_text('email'), include_nbsp=false) }}) as email,
    lower({{ trim_whitespace(json_text('telefone'), include_nbsp=false) }}) as telefone,
    lower({{ trim_whitespace(json_text('situacao'), include_nbsp=false) }}) as situacao,

    {{ json_text('website') }}         as website,
    {{ json_text('situacao_origem') }} as situacao_origem,

    _extracted_at
    from latest_batch