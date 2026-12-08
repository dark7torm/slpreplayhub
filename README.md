# slpreplayhub
## Running locally

### Requirements

- [Git](https://git-scm.com/)
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (on Windows it needs WSL 2)

Python, Postgres, and a virtual environment are not needed. Everything runs in containers.


Make sure `docker-compose.yml` has these entries under the `api` service's `environment` (the read-only password in step 6 must match):

   ```yaml
   DATABASE_URL: postgresql+psycopg://slp:slp@db:5432/slp
   STARTGG_TOKEN: ${STARTGG_TOKEN:-}
   READONLY_DATABASE_URL: postgresql+psycopg://slp_reader:choose-a-password@db:5432/slp
   ```

Build and start everything.

   ```
   docker compose up --build -d
   docker compose ps
   ```

   Both `db` and `api` should show as running.

Create the database tables (first run only).

   ```
   docker compose exec api python create_tables.py
   ```

Create the read-only database user used by the SQL explorer (first run only, and only after step 5).

   ```
   docker compose exec db psql -U slp -d slp -c "CREATE ROLE slp_reader LOGIN PASSWORD 'choose-a-password'; GRANT SELECT ON games, game_players, sets, players, folders, folder_items TO slp_reader;"
   ```

Restart the API so it picks up everything, then open http://localhost:8000.

   ```
   docker compose restart api
   ```

Interactive API docs are at http://localhost:8000/docs.

### Everyday use

| Task | Command |
|---|---|
| Start | `docker compose up -d` |
| Stop (data is kept) | `docker compose down` |
| Watch API logs | `docker compose logs -f api` |
| Rebuild after changing `requirements.txt` or the Dockerfile | `docker compose up --build -d` |
| Open a database shell | `docker compose exec db psql -U slp -d slp` |

Code changes in `backend/` reload automatically.

### Data

- The database lives in a Docker volume (`pgdata`), and uploaded replays are saved in `./data/slp/`. Neither is in git.
- Back up the database: `docker compose exec db pg_dump -U slp slp > slp_backup.sql`
- Restore it on a fresh setup (do steps 1-4, skip 5 and 6, then run this and restart the API):
  `docker compose exec -T db psql -U slp -d slp < slp_backup.sql`
- Start over from scratch (deletes all data): `docker compose down -v`, then `rm -rf data`.

### Troubleshooting

- **Port already in use:** change the left-hand number in the `ports:` lines of `docker-compose.yml` (for example `"8001:8000"`).
- **`relation "..." does not exist`:** the tables are missing. Run step 5.
- **SQL explorer says `READONLY_DATABASE_URL is not set`:** add it to the compose file (step 3), then run `docker compose up -d`.
- **SQL explorer says permission denied:** step 6 was skipped, or the password doesn't match the one in the compose file.
- **start.gg lookup says the token isn't set:** check `.env`, then run `docker compose up -d` again.
- **Page looks out of date:** hard-refresh with Cmd-Shift-R (Ctrl-Shift-R on Windows and Linux).