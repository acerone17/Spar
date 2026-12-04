from sqlalchemy import create_engine, Column, Integer, String, DateTime
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import datetime

# База данных будет храниться в файле spar.db
SQLALCHEMY_DATABASE_URL = "sqlite:////app/data/spar.db"

# connect_args={"check_same_thread": False} нужно только для SQLite
engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

# Таблица для сохранения истории споров
class DebateResult(Base):
    __tablename__ = "debate_results"

    id = Column(Integer, primary_key=True, index=True)
    topic = Column(String, index=True)
    user_score = Column(Integer)
    ai_score = Column(Integer)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

# Создаем таблицы при запуске
Base.metadata.create_all(bind=engine)
