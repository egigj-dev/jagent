# Database connection; DATABASE_URL comes from the environment or the project .env.
import psycopg

from jagent.settings import env_value


def connect():
    database_url = env_value("DATABASE_URL")
    if not database_url:
        raise ValueError("Set DATABASE_URL in the environment or project .env")
    return psycopg.connect(database_url, options="-c timezone=UTC")
