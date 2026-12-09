from .database import ROOT, connect

if __name__ == "__main__":
    migration = ROOT / "backend" / "migrations" / "001_patients.sql"
    with connect("DATABASE_URL_UNPOOLED") as connection:
        connection.execute(migration.read_text(encoding="utf-8"))
    print("Patients migration applied.")
