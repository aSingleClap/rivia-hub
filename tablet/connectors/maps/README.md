# Maps connector (`tablet/connectors/maps/`)

Read-only travel times, route matrix comparisons, place search, place details, and address geocoding via Google Maps Platform (Routes, Places New, and Geocoding).
No live location and no saved home address: missing start, destination, or travel mode returns an ask reply without calling Google.
All calls go through `rivia_appkit.maps_request` (API key in `X-Goog-Api-Key` header only, strict host allowlist, non-wildcard field masks, daily caps in `maps.db`).
`maps_find_place` and `maps_place_details` declare `"untrusted_output": true` (10-minute taint); `maps_travel_time`, `maps_compare_travel`, and `maps_geocode` do not.
Day-log memory defaults to `"note"` (short summaries without full addresses); results are never cached or stored.
