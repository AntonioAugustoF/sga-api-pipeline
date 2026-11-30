-- Every return of a vehicle to the listing after an absence: see
-- macros/reappearances.sql. dim_vehicles moves the start of the version opened
-- by each return back to the start of the absence.
{{ reappearances('vehicles', 'codigo_veiculo') }}
