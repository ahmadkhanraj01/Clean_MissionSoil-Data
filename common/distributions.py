"""One way to add rows to validate.distributions without creating duplicates.

A distribution is a duplicate when the same record already has a row with the same
access_url, name and format. Rerunning the harmonizers (steps 10, 11, 12) used to insert
every link again, and a record harvested from two items got its links twice; by 2026-12-10
half of validate.distributions on mydb was copies.

Use with psycopg2.extras.execute_values; rows are (id, record_id, name, format, access_url):

    execute_values(cur, INSERT_NEW_DISTRIBUTIONS_SQL, rows, page_size=500)

The rows of one call are de-duplicated too (DISTINCT ON). No unique index is needed, so the
schema (Alembic-managed on stage) is not changed.
"""

KEY = ("record_id", "access_url", "name", "format")

INSERT_NEW_DISTRIBUTIONS_SQL = """
    INSERT INTO validate.distributions (id, record_id, name, format, access_url)
    SELECT DISTINCT ON (v.record_id::uuid, v.access_url::text, v.name::text, v.format::text)
           v.id::uuid, v.record_id::uuid, v.name::text, v.format::text, v.access_url::text
    FROM (VALUES %s) AS v(id, record_id, name, format, access_url)
    WHERE NOT EXISTS (
        SELECT 1 FROM validate.distributions d
        WHERE d.record_id = v.record_id::uuid
          AND d.access_url IS NOT DISTINCT FROM v.access_url::text
          AND d.name = v.name::text
          AND d.format IS NOT DISTINCT FROM v.format::text)
"""
