"""
database.py — SQLite-хранилище для «Спор с ИИ».
Включает авто-миграцию: если в существующей базе нет столбца player_name,
он будет добавлен при запуске (без потери данных).
"""
import os
import datetime
from sqlalchemy import create_engine, Column, Integer, String, DateTime, text
from sqlalchemy.orm import declarative_base, sessionmaker

# Убедимся, что папка для базы данных существует (нужно для Railway Volume)
os.makedirs("/app/data", exist_ok=True)

# Путь к базе данных (4 слэша для абсолютного пути)
SQLALCHEMY_DATABASE_URL = "sqlite:////app/data/spar.db"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


class DebateResult(Base):
    __tablename__ = "debate_results"

    id = Column(Integer, primary_key=True, index=True)
    topic = Column(String, index=True)
    user_score = Column(Integer)
    ai_score = Column(Integer)
    player_name = Column(String, nullable=True)  # <-- был пропущен, из-за чего запись падала
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


# Создаем таблицы при запуске
Base.metadata.create_all(bind=engine)


def migrate():
    """Авто-миграция для существующей базы: добавляем player_name, если его нет."""
    try:
        with engine.begin() as conn:
            cols = [row[1] for row in conn.execute(text("PRAGMA table_info(debate_results)"))]
            if "player_name" not in cols:
                conn.execute(text("ALTER TABLE debate_results ADD COLUMN player_name TEXT"))
                print("[db] миграция: добавлен столбец player_name")
    except Exception as e:
        print(f"[db] миграция пропущена: {e}")


migrate()
