"""
db/neon.py — Conexión asíncrona a Neon (PostgreSQL) con SQLModel
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlmodel import SQLModel
import structlog

from app.config import settings

logger = structlog.get_logger(__name__)

# Singleton — se inicializa en init_neon(), NO al importar
_engine = None
_session_factory = None


def init_neon() -> None:
    """Inicializa el engine. Llamar UNA sola vez en el lifespan de FastAPI."""
    global _engine, _session_factory

    try:
        _engine = create_async_engine(
            settings.database_url,
            pool_size=5,
            max_overflow=5,
            pool_pre_ping=True,
            echo=settings.debug,
            connect_args={"ssl": True},
        )

        _session_factory = async_sessionmaker(
            bind=_engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

        logger.info(
            "Engine Neon (PostgreSQL) inicializado correctamente",
            host=settings.database_url.split("@")[-1].split("/")[0],
        )

    except Exception as e:
        logger.error("Error al inicializar Neon/PostgreSQL", error=str(e))
        raise


async def close_neon() -> None:
    """Cierra el pool de conexiones al detener la app."""
    global _engine
    if _engine is not None:
        await _engine.dispose()
        logger.info("Conexión Neon cerrada correctamente.")


async def create_db_tables() -> None:
    """Crea tablas nuevas y verifica columnas agregadas a tablas existentes."""
    global _engine
    if _engine is None:
        raise RuntimeError("Neon no inicializado. Llama a init_neon() primero.")

    async with _engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
        await conn.execute(text("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS responder_id varchar DEFAULT NULL"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_support_tickets_responder_id ON support_tickets (responder_id)"))
        # Mejora #1 — columnas del cierre mensual de MRR
        await conn.execute(text("ALTER TABLE mrr_snapshots ADD COLUMN IF NOT EXISTS source varchar DEFAULT NULL"))
        await conn.execute(text("ALTER TABLE mrr_snapshots ADD COLUMN IF NOT EXISTS closed_by_email varchar DEFAULT NULL"))
        await conn.execute(text("ALTER TABLE mrr_snapshots ADD COLUMN IF NOT EXISTS notes text DEFAULT NULL"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_mrr_snapshots_source ON mrr_snapshots (source)"))
        # Mejora #2 — catálogo de cada plan
        await conn.execute(text("ALTER TABLE plans ADD COLUMN IF NOT EXISTS catalog_id varchar DEFAULT NULL"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_plans_catalog_id ON plans (catalog_id)"))
        # Mejora #12 — asignación automática por categoría
        await conn.execute(text("ALTER TABLE ticket_categories ADD COLUMN IF NOT EXISTS auto_assign boolean NOT NULL DEFAULT false"))
        # Mejora #18 — doble factor (TOTP) y bloqueo por intentos fallidos
        await conn.execute(text("ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS totp_secret text DEFAULT NULL"))
        await conn.execute(text("ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS totp_enabled boolean NOT NULL DEFAULT false"))
        await conn.execute(text("ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS totp_backup_hashes text DEFAULT NULL"))
        await conn.execute(text("ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS totp_last_counter integer DEFAULT NULL"))
        await conn.execute(text("ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS totp_fail_count integer NOT NULL DEFAULT 0"))
        await conn.execute(text("ALTER TABLE admin_users ADD COLUMN IF NOT EXISTS totp_locked_until timestamp DEFAULT NULL"))
        # Recomendación #7 (completada) — alcance por clínica y avance de cada ejecución
        await conn.execute(text("ALTER TABLE sync_runs ADD COLUMN IF NOT EXISTS clinic_id varchar DEFAULT NULL"))
        await conn.execute(text("ALTER TABLE sync_runs ADD COLUMN IF NOT EXISTS current_step varchar DEFAULT NULL"))
        await conn.execute(text("ALTER TABLE sync_runs ADD COLUMN IF NOT EXISTS progress_done integer NOT NULL DEFAULT 0"))
        await conn.execute(text("ALTER TABLE sync_runs ADD COLUMN IF NOT EXISTS progress_total integer NOT NULL DEFAULT 0"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_sync_runs_clinic_id ON sync_runs (clinic_id)"))
        # Mejora #19 (completada) — seguimiento de comunicados en notifications
        await conn.execute(text("ALTER TABLE notifications ADD COLUMN IF NOT EXISTS campaign_id varchar DEFAULT NULL"))
        await conn.execute(text("ALTER TABLE notifications ADD COLUMN IF NOT EXISTS recipient_email varchar DEFAULT NULL"))
        await conn.execute(text("ALTER TABLE notifications ADD COLUMN IF NOT EXISTS detail text DEFAULT NULL"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_notifications_campaign_id ON notifications (campaign_id)"))
        await conn.execute(text("""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_name = 'responders'
                      AND column_name = 'group'
                )
                AND NOT EXISTS (
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_name = 'responders'
                      AND column_name = 'team'
                ) THEN
                    ALTER TABLE responders RENAME COLUMN "group" TO team;
                END IF;

                IF EXISTS (
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_name = 'responders'
                      AND column_name = 'user'
                )
                AND NOT EXISTS (
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_name = 'responders'
                      AND column_name = 'username'
                ) THEN
                    ALTER TABLE responders RENAME COLUMN "user" TO username;
                END IF;
            END $$;
        """))
        logger.info("Tablas de Neon verificadas/creadas correctamente.")


def get_session_factory():
    if _session_factory is None:
        raise RuntimeError("Neon no inicializado.")
    return _session_factory


async def get_db():
    """Dependencia FastAPI — entrega una sesión de BD por request."""
    if _session_factory is None:
        raise RuntimeError("Neon no inicializado. Llama a init_neon() primero.")

    async with _session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
