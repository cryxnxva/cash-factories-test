import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

# Portable JSON: JSONB on PostgreSQL (prod), generic JSON elsewhere (SQLite tests)
JSON_VARIANT = sa.JSON().with_variant(JSONB(), "postgresql")
