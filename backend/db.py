import os
from datetime import datetime, timezone
from sqlalchemy import create_engine, ForeignKey, String, Integer, Boolean, DateTime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

# user:password@host:port/database  (5433 = the host port you mapped in compose)
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://slp:slp@localhost:5433/slp"
)

engine = create_engine(DATABASE_URL, echo=False)  # echo=True prints the SQL, great for learning
Session = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass

class Player(Base):
    __tablename__ = "players"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)  # "Ren", "Mike"
    is_me: Mapped[bool] = mapped_column(Boolean, default=False)
class GameSet(Base):
    __tablename__ = "sets"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(200))          # "Ren vs Mike NGP"
    event: Mapped[str | None] = mapped_column(String(200))
    played_on: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    event_url: Mapped[str | None] = mapped_column(String(500))
    source: Mapped[str | None] = mapped_column(String(20))   # "startgg", "parrygg", "other"
    games: Mapped[list["Game"]] = relationship(back_populates="set")


class Game(Base):
    __tablename__ = "games"
    file_hash: Mapped[str] = mapped_column(String(64), unique=True)
    id: Mapped[int] = mapped_column(primary_key=True)
    set_id: Mapped[int | None] = mapped_column(ForeignKey("sets.id"))
    filename: Mapped[str] = mapped_column(String(300))
    file_path: Mapped[str] = mapped_column(String(500))
    stage: Mapped[str | None] = mapped_column(String(50))
    played_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_frames: Mapped[int | None] = mapped_column(Integer)
    end_method: Mapped[str | None] = mapped_column(String(30))
    video_path: Mapped[str | None] = mapped_column(String(500))  # filled in during the video phase

    set: Mapped[GameSet | None] = relationship(back_populates="games")
    players: Mapped[list["GamePlayer"]] = relationship(back_populates="game", cascade="all, delete-orphan")


class GamePlayer(Base):
    __tablename__ = "game_players"

    id: Mapped[int] = mapped_column(primary_key=True)
    game_id: Mapped[int] = mapped_column(ForeignKey("games.id"))
    port: Mapped[int] = mapped_column(Integer)
    character: Mapped[str | None] = mapped_column(String(50))
    costume: Mapped[int | None] = mapped_column(Integer)
    tag: Mapped[str | None] = mapped_column(String(50))
    connect_code: Mapped[str | None] = mapped_column(String(20))
    stocks_left: Mapped[int | None] = mapped_column(Integer)
    player_id: Mapped[int | None] = mapped_column(ForeignKey("players.id"))
    player: Mapped["Player | None"] = relationship()
    won: Mapped[bool | None] = mapped_column(Boolean)

    game: Mapped[Game] = relationship(back_populates="players")


class Folder(Base):
    __tablename__ = "folders"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("folders.id"))
    filter_qs: Mapped[str | None] = mapped_column(String(500))  # smart folder: "vs_char=sheik&char=falco"


class FolderItem(Base):
    __tablename__ = "folder_items"

    folder_id: Mapped[int] = mapped_column(ForeignKey("folders.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), primary_key=True)   # "set" or "game"
    item_id: Mapped[int] = mapped_column(Integer, primary_key=True)

class Share(Base):
    __tablename__ = "shares"

    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(40), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ShareItem(Base):
    __tablename__ = "share_items"

    share_id: Mapped[int] = mapped_column(ForeignKey("shares.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), primary_key=True)   # "set" or "game"
    item_id: Mapped[int] = mapped_column(Integer, primary_key=True)