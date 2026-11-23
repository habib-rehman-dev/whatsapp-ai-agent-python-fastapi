from alembic import context

from whatsapp_clinic_agent.storage import Base, database_path, sqlite_engine


engine = sqlite_engine(database_path())
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
