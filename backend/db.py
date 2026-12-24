import os
from datetime import datetime, timezone
from sqlalchemy import create_engine, ForeignKey, String, Integer, Boolean, DateTime, Text, Float
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

# user:password@host:port/database  (5433 = the host port you mapped in compose)
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://slp:slp@localhost:5433/slp"
)

# every connection reads and writes times in UTC, whatever the server's own time zone is
# (the Docker database is UTC already; the desktop app's built-in one follows the computer's clock).
# "GMT", not "UTC": it's the same time, but Postgres knows GMT without its timezone files, and the
# Windows build of pgserver ships without them ("invalid value for parameter TimeZone: UTC").
engine = create_engine(DATABASE_URL, echo=False,  # echo=True prints the SQL, great for learning
                       # connect_timeout: a half-dead Postgres would otherwise hang the start with nothing logged
                       connect_args={"options": "-c timezone=GMT", "connect_timeout": 10})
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
    notes: Mapped[str | None] = mapped_column(Text)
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
    notes: Mapped[str | None] = mapped_column(Text)
    stats_v: Mapped[int | None] = mapped_column(Integer)       # parse.STATS_VERSION the stats below came from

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

    # technical stats from the replay (1v1 games only; see parse.py)
    l_cancel_ok: Mapped[int | None] = mapped_column(Integer)
    l_cancel_fail: Mapped[int | None] = mapped_column(Integer)
    openings: Mapped[int | None] = mapped_column(Integer)       # punishes started on the opponent
    neutral_wins: Mapped[int | None] = mapped_column(Integer)
    counter_hits: Mapped[int | None] = mapped_column(Integer)
    kills: Mapped[int | None] = mapped_column(Integer)
    damage: Mapped[float | None] = mapped_column(Float)         # percent dealt across those punishes
    kill_moves: Mapped[str | None] = mapped_column(String(300)) # "Back air,Up smash"

    game: Mapped[Game] = relationship(back_populates="players")


class Share(Base):
    __tablename__ = "shares"

    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(40), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # set when the zip was uploaded to the share server (share-worker/): its public link and how to revoke it
    remote_id: Mapped[str | None] = mapped_column(String(40))
    remote_url: Mapped[str | None] = mapped_column(String(300))
    delete_token: Mapped[str | None] = mapped_column(String(80))


class ShareItem(Base):
    __tablename__ = "share_items"

    share_id: Mapped[int] = mapped_column(ForeignKey("shares.id"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), primary_key=True)   # "set" or "game"
    item_id: Mapped[int] = mapped_column(Integer, primary_key=True)


# ---------------------------------------------------------------- YouTube videos
# A coaching session or a recording (VOD) of sets. Videos link to the sets they cover, and carry
# timestamps; a timestamp can point at a saved game, or stand in for a game that has no .slp
# ("video only"). Deleting a set or game is handled by the database: links go, timestamps stay.

class Video(Base):
    __tablename__ = "videos"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))                  # "coaching" or "vod"
    youtube_id: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    session_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    coach: Mapped[str | None] = mapped_column(String(100))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    sets: Mapped[list["VideoSet"]] = relationship(cascade="all, delete-orphan", passive_deletes=True)
    marks: Mapped[list["VideoMark"]] = relationship(cascade="all, delete-orphan", passive_deletes=True,
                                                    order_by="VideoMark.seconds")


class VideoSet(Base):
    __tablename__ = "video_sets"

    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), primary_key=True)
    set_id: Mapped[int] = mapped_column(ForeignKey("sets.id", ondelete="CASCADE"), primary_key=True)
    set: Mapped[GameSet] = relationship()


class VideoMark(Base):
    __tablename__ = "video_marks"

    id: Mapped[int] = mapped_column(primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"))
    seconds: Mapped[int] = mapped_column(Integer)
    label: Mapped[str | None] = mapped_column(String(200))         # "Game 2", "edgeguards on Fox"
    set_id: Mapped[int | None] = mapped_column(ForeignKey("sets.id", ondelete="SET NULL"))
    game_id: Mapped[int | None] = mapped_column(ForeignKey("games.id", ondelete="SET NULL"))


# ---------------------------------------------------------------- recently deleted
# A deleted set, kept for 30 days so it can be put back: what it was called, its games and the videos
# linked to it (JSON in `data`). Its games were only taken out of the set, never deleted with it.

class DeletedSet(Base):
    __tablename__ = "deleted_sets"

    id: Mapped[int] = mapped_column(primary_key=True)
    set_id: Mapped[int] = mapped_column(Integer)                   # the id it had, given back on restore
    label: Mapped[str] = mapped_column(String(200))
    data: Mapped[str] = mapped_column(Text)
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
