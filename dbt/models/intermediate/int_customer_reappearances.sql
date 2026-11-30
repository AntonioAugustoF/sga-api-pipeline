-- Every return of a customer to the listing after an absence: see
-- macros/reappearances.sql. dim_customers moves the start of the version
-- opened by each return back to the start of the absence.
{{ reappearances('customers', 'codigo_associado') }}
