# ontolith.store

The `StorageBackend` port, its optional capabilities (`BulkEntityBackend`,
`FingerprintedVectorBackend`, `VectorDeleteBackend`, `RedactionBackend`), plus the two
shipped adapters.

::: ontolith.store
    options:
      filters:
        - "!^_"

::: ontolith.store.sqlite
    options:
      filters:
        - "!^_"

::: ontolith.store.duckdb
    options:
      filters:
        - "!^_"

::: ontolith.store.migrations
    options:
      filters:
        - "!^_"
